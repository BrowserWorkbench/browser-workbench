import copy
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/js-analysis/scripts"
sys.path.insert(0, str(SCRIPTS))
from diagnose_environment import compare
from request_ledger import build, annotate, render
from replay_case import build_package, verify_package


def entry(url, body, mime="application/json", method="GET"):
    return {
        "request": {"method": method, "url": url, "headers": [], "queryString": [], "cookies": []},
        "response": {
            "status": 200,
            "headers": [{"name": "Content-Type", "value": mime}],
            "cookies": [],
            "content": {"mimeType": mime, "text": body},
        },
    }


class EnvironmentTests(unittest.TestCase):
    def probe(self):
        return {
            "schema": 1,
            "facts": {"navigator": {"webdriver": False, "language": "zh-CN"}},
            "descriptors": {},
            "errors": [],
        }

    def test_capture_metadata_is_not_environment_drift(self):
        a = self.probe()
        b = self.probe()
        a["collectedAt"] = "one"
        b["collectedAt"] = "two"
        b["url"] = "another-page"
        self.assertEqual(compare(a, b)["status"], "match")

    def test_boolean_number_and_missing_fields_are_distinguished(self):
        a = self.probe()
        b = self.probe()
        b["facts"]["navigator"] = {"webdriver": 0}
        report = compare(a, b)
        self.assertEqual(report["status"], "diverge")
        self.assertEqual(
            [d["kind"] for d in report["differences"]], ["type", "missing-or-unavailable"]
        )

    def test_failed_baseline_probe_is_not_success(self):
        a = self.probe()
        a["facts"]["webgl"] = {"unavailable": "error"}
        self.assertEqual(compare(a, copy.deepcopy(a))["status"], "unproven")

    def test_empty_probe_is_rejected(self):
        with self.assertRaises(ValueError):
            compare({"schema": 1, "facts": {}, "descriptors": {}}, self.probe())


class ArtifactTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def har(self, entries):
        p = self.root / "sample.har"
        p.write_text(json.dumps({"log": {"entries": entries}}))
        return p

    def replay_entries(self):
        return [
            entry(
                "https://example.test/page",
                '<html><script src="/app.js"></script></html>',
                "text/html",
            ),
            entry("https://example.test/app.js", "window.result=42;", "application/javascript"),
        ]

    def test_ledger_duplicates_and_candidate_never_become_proof(self):
        a = entry("https://example.test/init", '{"token":"same-token-123"}')
        b = entry("https://example.test/data", "{}")
        b["request"]["headers"] = [{"name": "X-Token", "value": "same-token-123"}]
        b["request"]["queryString"] = [{"name": "x", "value": "1"}, {"name": "x", "value": "2"}]
        ledger = build(self.har([a, b]))
        self.assertEqual(len(ledger["candidateLinks"]), 1)
        self.assertEqual(ledger["links"], [])
        self.assertEqual(len({f["id"] for f in ledger["fields"]}), len(ledger["fields"]))
        self.assertTrue(all("value" not in f for f in ledger["fields"]))
        link = ledger["candidateLinks"][0]
        with self.assertRaises(ValueError):
            annotate(ledger, {"links": [{**link, "status": "confirmed"}]})
        annotate(
            ledger,
            {
                "links": [
                    {
                        **link,
                        "status": "confirmed",
                        "evidence": "browser trace run-1 writer at app.js:10",
                    }
                ]
            },
        )
        self.assertEqual(
            next(f for f in ledger["fields"] if f["id"] == link["to"])["sourceStatus"], "confirmed"
        )
        self.assertIn("browser trace run-1", render(ledger))

    def test_cookie_scope_metadata_is_preserved(self):
        a = entry("https://example.test/page", "{}")
        a["response"]["cookies"] = [
            {"name": "sid", "value": "a", "domain": "example.test", "path": "/", "httpOnly": True},
            {"name": "sid", "value": "b", "domain": "example.test", "path": "/app"},
        ]
        cookies = [f for f in build(self.har([a]))["fields"] if f["kind"] == "cookie"]
        self.assertEqual([f["metadata"]["path"] for f in cookies], ["/", "/app"])
        self.assertTrue(cookies[0]["metadata"]["httpOnly"])

    def test_annotation_unknown_field_is_rejected(self):
        ledger = build(self.har([entry("https://example.test", "{}")]))
        with self.assertRaises(ValueError):
            annotate(
                ledger, {"fields": [{"id": "invented", "tags": ["fixed"], "evidence": "guess"}]}
            )

    def test_pack_verify_and_tamper(self):
        folder = self.root / "pack"
        build_package(self.har(self.replay_entries()), 0, folder)
        verify_package(folder)
        (folder / "snapshot.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            verify_package(folder)

    def test_duplicate_url_requires_selection(self):
        entries = self.replay_entries() + [
            entry("https://example.test/app.js", "window.result=99;", "application/javascript")
        ]
        har = self.har(entries)
        with self.assertRaisesRegex(ValueError, "Ambiguous URL"):
            build_package(har, 0, self.root / "bad")
        self.assertFalse((self.root / "bad").exists())
        choice = self.root / "selection.json"
        choice.write_text(json.dumps({"https://example.test/app.js": 2}))
        build_package(har, 0, self.root / "ok", selection=choice)
        data = json.loads((self.root / "ok/snapshot.json").read_text())
        self.assertEqual(
            data["resources"]["https://example.test/app.js"]["body"], "window.result=99;"
        )

    def test_state_requires_phase_and_matching_origin(self):
        har = self.har(self.replay_entries())
        state = self.root / "state.json"
        state.write_text(json.dumps({"origin": "https://example.test", "cookies": []}))
        with self.assertRaisesRegex(ValueError, "state-phase"):
            build_package(har, 0, self.root / "bad", state=state)
        state.write_text(json.dumps({"origin": "https://other.test", "cookies": []}))
        with self.assertRaisesRegex(ValueError, "origin"):
            build_package(har, 0, self.root / "bad", state=state, state_phase="before-load")

    def test_binary_body_is_preserved_and_exclusion_reported(self):
        entries = self.replay_entries()
        binary = entry("https://example.test/module.wasm", "AGFzbQEAAAA=", "application/wasm")
        binary["response"]["content"]["encoding"] = "base64"
        entries.append(binary)
        folder = self.root / "pack"
        build_package(self.har(entries), 0, folder)
        self.assertEqual((folder / "responses/0002.bin").read_bytes(), b"\x00asm\x01\x00\x00\x00")
        self.assertIn(
            "binary", json.loads((folder / "report.json").read_text())["excluded"][0]["reason"]
        )

    def test_non_get_resource_is_not_silently_mocked_by_url(self):
        entries = self.replay_entries() + [
            entry("https://example.test/api", '{"ok":true}', method="POST")
        ]
        folder = self.root / "pack"
        build_package(self.har(entries), 0, folder)
        snapshot = json.loads((folder / "snapshot.json").read_text())
        self.assertNotIn("https://example.test/api", snapshot["resources"])
        self.assertIn(
            "method-sensitive",
            json.loads((folder / "report.json").read_text())["excluded"][0]["reason"],
        )

    def test_missing_response_body_is_not_empty_response(self):
        entries = self.replay_entries()
        del entries[0]["response"]["content"]["text"]
        with self.assertRaisesRegex(ValueError, "not captured"):
            build_package(self.har(entries), 0, self.root / "pack")

    def test_manifest_traversal_is_rejected(self):
        folder = self.root / "pack"
        build_package(self.har(self.replay_entries()), 0, folder)
        manifest = json.loads((folder / "manifest.json").read_text())
        manifest["files"]["../escape"] = "x"
        (folder / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            verify_package(folder)


if __name__ == "__main__":
    unittest.main()
