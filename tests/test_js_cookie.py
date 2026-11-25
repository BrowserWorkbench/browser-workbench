from pathlib import Path
import copy, json, sys, tempfile, unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/js-analysis/scripts"))
from cookie_round import analyze, requests, pack, verify, parse_set_cookie
from har_utils import sha


def fixture(root):
    events = []
    bodies = []

    def event(method, data):
        events.append({"index": len(events), "method": method, "data": data})

    def request(rid, url, kind, at, body, sent=None):
        event(
            "Network.requestWillBeSent",
            {
                "requestId": rid,
                "request": {"url": url, "method": "GET", "headers": {}},
                "wallTime": at,
                "timestamp": at - 900,
                "frameId": "tab",
                "loaderId": "load",
                "documentURL": "https://example.test/challenge",
                "type": kind,
            },
        )
        cookie = {
            "name": "token",
            "value": "abc",
            "domain": "example.test",
            "path": "/",
            "httpOnly": False,
            "secure": False,
        }
        event(
            "Network.requestWillBeSentExtraInfo",
            {
                "requestId": rid,
                "headers": {"Cookie": sent} if sent else {},
                "associatedCookies": [{"cookie": cookie, "blockedReasons": []}] if sent else [],
            },
        )
        event(
            "Network.responseReceived",
            {
                "requestId": rid,
                "response": {"url": url, "status": 200},
                "hasExtraInfo": True,
                "timestamp": at - 900 + 0.01,
            },
        )
        event(
            "Network.responseReceivedExtraInfo",
            {"requestId": rid, "headers": {}, "statusCode": 200, "blockedCookies": []},
        )
        data = body.encode()
        file = rid + ".bin"
        (root / file).write_bytes(data)
        bodies.append({"requestId": rid, "hop": 0, "file": file, "sha256": sha(data)})

    request("nav", "https://example.test/challenge", "Document", 1000, '<meta seed="nonce1">')
    request("script", "https://example.test/app.js", "Script", 1000.1, "window.run=()=>1;")
    writer = len(events)
    event(
        "Workbench.hook",
        {
            "kind": "call",
            "name": "document.cookie",
            "realm": "realm",
            "callId": 1,
            "at": 1000200,
            "args": ["token=abc; Path=/"],
            "documentURL": "https://example.test/challenge",
            "stack": "at run (app.js:1)",
        },
    )
    event(
        "Workbench.hook",
        {"kind": "return", "name": "document.cookie", "realm": "realm", "callId": 1, "at": 1000200},
    )
    request(
        "business",
        "https://example.test/api",
        "Fetch",
        1000.3,
        '{"ok":true,"value":19}',
        "token=abc",
    )
    c = {
        "kind": "workbench-hook-capture",
        "runId": "round",
        "target": "tab",
        "ok": True,
        "lossDetected": False,
        "cleanup": {"ok": True},
        "events": events,
        "networkEvidence": {"bodies": bodies, "errors": []},
    }
    ref = lambda rid: {"requestId": rid, "hop": 0}
    spec = {
        "schema": 1,
        "runId": "round",
        "target": "tab",
        "navigation": ref("nav"),
        "resources": [ref("script")],
        "seeds": [
            {
                "name": "nonce",
                "source": ref("nav"),
                "kind": "between",
                "prefix": 'seed="',
                "suffix": '"',
            }
        ],
        "cookie": {"name": "token", "writer": {"kind": "js", "eventIndex": writer}},
        "consumption": ref("business"),
        "business": {
            "source": ref("business"),
            "status": 200,
            "checks": [{"pointer": "/ok", "equals": True}, {"pointer": "/value", "equals": 19}],
        },
    }
    return c, spec


class CookieRoundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.c, self.s = fixture(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def run_case(self):
        return analyze(self.c, self.root, self.s)

    def test_full_chain_keeps_seeds_scoped_send_and_business_separate(self):
        r = self.run_case()
        self.assertEqual(r["status"], "chain-observed")
        self.assertEqual(r["seeds"], {"nonce": "nonce1"})
        self.assertIn("unproven", r["generationDependency"])
        self.assertEqual(r["baseline"]["checkpoints"][0]["value"], "abc")

    def test_wrong_round_and_resource_loader_are_unproven(self):
        self.s["runId"] = "old"
        self.assertEqual(self.run_case()["status"], "unproven")
        self.s["runId"] = "round"
        self.c["events"][4]["data"]["loaderId"] = "other"
        self.assertEqual(self.run_case()["firstIssue"]["stage"], "round")

    def test_status_200_does_not_override_business_rejection(self):
        self.s["business"]["checks"][1]["equals"] = 99
        r = self.run_case()
        self.assertEqual(r["status"], "rejected")
        self.assertEqual(r["firstIssue"]["stage"], "business")

    def test_no_business_content_checks_is_unproven(self):
        self.s["business"]["checks"] = []
        self.assertEqual(self.run_case()["status"], "unproven")

    def test_duplicate_same_name_cookie_does_not_guess_server_precedence(self):
        extra = next(
            e["data"]
            for e in self.c["events"]
            if e["method"] == "Network.requestWillBeSentExtraInfo"
            and e["data"]["requestId"] == "business"
        )
        extra["headers"]["Cookie"] = "token=abc; token=other"
        self.assertEqual(self.run_case()["status"], "unproven")

    def test_scope_mismatch_and_absent_actual_cookie_are_rejections(self):
        self.c["events"][self.s["cookie"]["writer"]["eventIndex"]]["data"]["args"] = [
            "token=abc; Path=/else"
        ]
        extra = next(
            e["data"]
            for e in self.c["events"]
            if e["method"] == "Network.requestWillBeSentExtraInfo"
            and e["data"]["requestId"] == "business"
        )
        extra["headers"] = {}
        extra["associatedCookies"] = []
        r = self.run_case()
        self.assertEqual(r["status"], "rejected")
        self.assertEqual(r["firstIssue"]["stage"], "scope")

    def test_missing_extra_info_cannot_use_request_headers_as_sent_evidence(self):
        self.c["events"] = [
            e
            for e in self.c["events"]
            if not (
                e["method"] == "Network.requestWillBeSentExtraInfo"
                and e["data"]["requestId"] == "business"
            )
        ]
        self.assertEqual(self.run_case()["status"], "unproven")

    def test_truncated_and_thrown_setters_do_not_prove_a_write(self):
        index = self.s["cookie"]["writer"]["eventIndex"]
        self.c["events"][index]["data"]["args"] = [{"type": "string", "truncated": True}]
        self.assertEqual(self.run_case()["firstIssue"]["stage"], "write")

    def test_body_tamper_and_capture_loss_do_not_pass(self):
        (self.root / "nav.bin").write_text("bad")
        self.assertEqual(self.run_case()["status"], "unproven")
        self.c["lossDetected"] = True
        self.assertEqual(self.run_case()["firstIssue"]["stage"], "round")

    def test_delete_and_expiry_are_rejected(self):
        self.c["events"][self.s["cookie"]["writer"]["eventIndex"]]["data"]["args"] = [
            "token=abc; Path=/; Max-Age=0"
        ]
        self.assertEqual(self.run_case()["status"], "rejected")

    def test_later_identical_write_is_a_competing_cause(self):
        row = copy.deepcopy(self.c["events"][self.s["cookie"]["writer"]["eventIndex"]])
        row["data"]["at"] += 10
        row["index"] = 99
        self.c["events"].append(row)
        self.assertEqual(self.run_case()["status"], "unproven")

    def test_redirect_extra_info_is_paired_by_hop_not_last_request(self):
        c = {"events": []}
        n = 0

        def emit(m, d):
            c["events"].append({"index": len(c["events"]), "method": m, "data": d})

        emit(
            "Network.requestWillBeSent",
            {"requestId": "x", "request": {"url": "https://a/"}, "timestamp": 1, "wallTime": 100},
        )
        emit(
            "Network.requestWillBeSentExtraInfo",
            {"requestId": "x", "headers": {"Cookie": "a=first"}},
        )
        emit(
            "Network.responseReceivedExtraInfo",
            {"requestId": "x", "headers": {}, "statusCode": 302},
        )
        emit(
            "Network.requestWillBeSent",
            {
                "requestId": "x",
                "request": {"url": "https://a/b"},
                "timestamp": 2,
                "wallTime": 101,
                "redirectResponse": {"status": 302},
                "redirectHasExtraInfo": True,
            },
        )
        emit(
            "Network.responseReceived",
            {"requestId": "x", "response": {"status": 200}, "timestamp": 3, "hasExtraInfo": True},
        )
        emit(
            "Network.requestWillBeSentExtraInfo",
            {"requestId": "x", "headers": {"Cookie": "a=second"}},
        )
        emit(
            "Network.responseReceivedExtraInfo",
            {"requestId": "x", "headers": {}, "statusCode": 200},
        )
        rows = requests(c)
        self.assertEqual(rows[("x", 0)]["requestExtra"]["headers"]["Cookie"], "a=first")
        self.assertEqual(rows[("x", 1)]["requestExtra"]["headers"]["Cookie"], "a=second")

    def test_response_httponly_writer_uses_actual_response_header(self):
        self.s["cookie"]["writer"] = {
            "kind": "response",
            "source": {"requestId": "nav", "hop": 0},
            "occurrence": 0,
        }
        self.c["events"][3]["data"]["headers"] = {"Set-Cookie": "token=abc; Path=/; HttpOnly"}
        self.c["events"] = [e for e in self.c["events"] if e["method"] != "Workbench.hook"]
        extra = next(
            e["data"]
            for e in self.c["events"]
            if e["method"] == "Network.requestWillBeSentExtraInfo"
            and e["data"]["requestId"] == "business"
        )
        extra["associatedCookies"][0]["cookie"]["httpOnly"] = True
        self.assertEqual(self.run_case()["status"], "chain-observed")

    def test_existing_httponly_value_cannot_be_attributed_to_identical_js_write(self):
        extra = next(
            e["data"]
            for e in self.c["events"]
            if e["method"] == "Network.requestWillBeSentExtraInfo"
            and e["data"]["requestId"] == "business"
        )
        extra["associatedCookies"][0]["cookie"]["httpOnly"] = True
        self.assertEqual(self.run_case()["status"], "rejected")

    def test_consumption_from_another_navigation_is_unproven(self):
        next(
            e["data"]
            for e in self.c["events"]
            if e["method"] == "Network.requestWillBeSent" and e["data"]["requestId"] == "business"
        )["loaderId"] = "next-load"
        self.assertEqual(self.run_case()["firstIssue"]["stage"], "round")

    def test_package_hashes_and_recomputed_report_detect_tampering(self):
        cp = self.root / "capture.json"
        sp = self.root / "spec.json"
        cp.write_text(json.dumps(self.c))
        sp.write_text(json.dumps(self.s))
        out = self.root / "package"
        pack(cp, sp, out)
        self.assertEqual(verify(out)["status"], "chain-observed")
        (out / "browser.json").write_text("{}")
        self.assertRaises(ValueError, verify, out)


if __name__ == "__main__":
    unittest.main()
