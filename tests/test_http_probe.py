import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from browser_workbench import cli, http_client, http_probe
from http_fingerprint_fixture import COMPRESSED_BODY, FingerprintServer
from http_proxy_fixture import HTTPConnectProxy


# The native community targets shipped by curl_cffi 0.17.0, without downloaded
# fingerprints or deprecated aliases. Source: upstream v0.17.0 fingerprints.py.
CURL_017_TARGETS = {
    "chrome99",
    "chrome100",
    "chrome101",
    "chrome104",
    "chrome107",
    "chrome110",
    "chrome116",
    "chrome119",
    "chrome120",
    "chrome123",
    "chrome124",
    "chrome131",
    "chrome133a",
    "chrome136",
    "chrome142",
    "chrome145",
    "chrome146",
    "chrome150",
    "chrome151",
    "chrome151_macos",
    "chrome152",
    "chrome152_macos",
    "chrome99_android",
    "chrome131_android",
    "edge99",
    "edge101",
    "safari153",
    "safari155",
    "safari170",
    "safari172_ios",
    "safari180",
    "safari180_ios",
    "safari184",
    "safari184_ios",
    "safari260",
    "safari2601",
    "safari260_ios",
    "safari270",
    "safari270_ios",
    "firefox133",
    "firefox135",
    "firefox144",
    "firefox147",
    "firefox153",
    "firefox154",
    "firefox155",
    "tor145",
}


class HttpProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bw-http-unit-")
        cls.root = Path(cls.temp.name)
        cls.server = FingerprintServer(cls.root / "tls")

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.temp.cleanup()

    def run_probe(self, options=None):
        import uuid

        output = self.root / uuid.uuid4().hex
        result = http_probe.request(
            {"url": self.server.url, "verify": str(self.server.cert), **(options or {})}, output
        )
        body = (output / "body.bin").read_bytes() if result["ok"] else b""
        return result, body

    def test_profiles_are_offline_and_do_not_read_commercial_cache(self):
        from curl_cffi.fingerprints import FingerprintManager

        with (
            patch.object(
                FingerprintManager,
                "load_fingerprints",
                side_effect=AssertionError("cache accessed"),
            ),
            patch.object(
                FingerprintManager,
                "update_fingerprints",
                side_effect=AssertionError("network update"),
            ),
        ):
            catalog = http_probe.profiles()
            result, _ = self.run_probe()
        targets = {profile["target_name"]: profile for profile in catalog["profiles"]}
        self.assertEqual(set(targets), CURL_017_TARGETS)
        self.assertEqual(len(catalog["profiles"]), len(targets))
        self.assertEqual(catalog["curl_cffi_version"], "0.17.0")
        self.assertEqual(
            catalog["aliases"],
            {
                "chrome": "chrome152",
                "edge": "edge101",
                "safari": "safari270",
                "safari_ios": "safari270_ios",
                "safari_beta": "safari270",
                "safari_ios_beta": "safari270_ios",
                "chrome_android": "chrome131_android",
                "firefox": "firefox155",
                "tor": "tor145",
            },
        )
        self.assertEqual(targets["chrome152"]["os"], "Windows")
        self.assertEqual(targets["chrome152_macos"]["os"], "macOS")
        self.assertEqual(
            {name for name, profile in targets.items() if profile["h3_fingerprints"]},
            {
                "chrome145",
                "chrome146",
                "chrome150",
                "chrome151",
                "chrome151_macos",
                "chrome152",
                "chrome152_macos",
                "safari270",
                "safari270_ios",
                "firefox147",
            },
        )
        self.assertEqual(catalog["source"], "bundled-native-profiles")
        self.assertFalse(catalog["automatic_updates"])
        self.assertTrue(result["ok"])
        self.assertFalse(result["fingerprint_verified"])

    def test_fixture_preserves_http2_connection_and_isolates_streams(self):
        import socket
        import ssl
        import h2.connection
        import h2.events

        context = ssl.create_default_context(cafile=str(self.server.cert))
        context.set_alpn_protocols(["h2"])
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as raw:
            with context.wrap_socket(raw, server_hostname="localhost") as connection:
                protocol = h2.connection.H2Connection()
                protocol.initiate_connection()
                for stream_id, body in [(1, b"first"), (3, b"second")]:
                    protocol.send_headers(
                        stream_id,
                        [
                            (":method", "POST"),
                            (":scheme", "https"),
                            (":authority", "localhost"),
                            (":path", f"/stream-{stream_id}"),
                        ],
                    )
                    protocol.send_data(stream_id, body, end_stream=True)
                connection.sendall(protocol.data_to_send())
                bodies, ended = {1: bytearray(), 3: bytearray()}, set()
                while len(ended) < 2:
                    data = connection.recv(65536)
                    self.assertTrue(data, "fixture closed before both streams completed")
                    for event in protocol.receive_data(data):
                        if isinstance(event, h2.events.DataReceived):
                            bodies[event.stream_id].extend(event.data)
                            protocol.acknowledge_received_data(
                                event.flow_controlled_length, event.stream_id
                            )
                        elif isinstance(event, h2.events.StreamEnded):
                            ended.add(event.stream_id)
                    connection.sendall(protocol.data_to_send())
                for stream_id, body in [(1, "first"), (3, "second")]:
                    observed = json.loads(bodies[stream_id])
                    self.assertEqual(observed["body"], body)
                    self.assertEqual(dict(observed["headers"])[":path"], f"/stream-{stream_id}")

    def test_actual_tls_and_http2_differ_between_native_browser_profiles(self):
        chrome, chrome_body = self.run_probe({"impersonate": "chrome"})
        firefox, firefox_body = self.run_probe({"impersonate": "firefox"})
        c, f = json.loads(chrome_body), json.loads(firefox_body)
        self.assertEqual(chrome["actual_http_version"], "V2_0")
        self.assertEqual(firefox["actual_http_version"], "V2_0")
        self.assertNotEqual(c["ja3n"], f["ja3n"])
        self.assertNotEqual(c["http2_settings"], f["http2_settings"])
        self.assertEqual(c["alpn"], "h2")
        self.assertIn("Chrome/152", dict(c["headers"])["user-agent"])
        self.assertIn("Firefox/155", dict(f["headers"])["user-agent"])
        _, second = self.run_probe({"impersonate": "chrome152"})
        self.assertEqual(c["ja3n"], json.loads(second)["ja3n"])

    def test_new_native_targets_send_tls_http2_and_browser_headers(self):
        cases = {
            "chrome151": ("Chrome/151", "Windows"),
            "chrome151_macos": ("Chrome/151", "Macintosh"),
            "chrome152": ("Chrome/152", "Windows"),
            "chrome152_macos": ("Chrome/152", "Macintosh"),
            "safari270": ("Version/27.0", "Macintosh"),
            "safari270_ios": ("Version/27.0", "iPhone"),
            "firefox153": ("Firefox/153", "Windows"),
            "firefox154": ("Firefox/154", "Windows"),
            "firefox155": ("Firefox/155", "Windows"),
        }
        for target, expected in cases.items():
            with self.subTest(target=target):
                result, body = self.run_probe({"impersonate": target})
                self.assertTrue(result["ok"], result)
                observed = json.loads(body)
                self.assertEqual(result["profile_resolved"], target)
                self.assertEqual(result["actual_http_version"], "V2_0")
                self.assertEqual(observed["alpn"], "h2")
                self.assertEqual(observed["negotiated_tls"], "TLSv1.3")
                self.assertTrue(observed["ja3n"])
                self.assertTrue(observed["http2_settings"])
                for value in expected:
                    self.assertIn(value, dict(observed["headers"])["user-agent"])

    def test_custom_akamai_fields_are_observed_by_the_server(self):
        result, body = self.run_probe(
            {"impersonate": None, "akamai": "1:65536;4:131072;5:16384|12517377|0|m,p,a,s"}
        )
        self.assertTrue(result["ok"], result)
        observed = json.loads(body)
        self.assertEqual(observed["http2_settings"], [[1, 65536], [4, 131072], [5, 16384]])
        self.assertEqual(observed["window_update"], 12517377)
        self.assertEqual(
            [h[0] for h in observed["headers"] if h[0].startswith(":")],
            [":method", ":path", ":authority", ":scheme"],
        )

    def test_custom_ja3_is_observed_in_the_actual_clienthello(self):
        ja3 = "771,4865-4866-4867-49195-49199,0-10-11-13-16-23-35-43-45-51,29-23,0"
        result, body = self.run_probe(
            {"ja3": ja3, "extra_fp": {"tls_grease": False, "tls_permute_extensions": False}}
        )
        self.assertTrue(result["ok"], result)
        self.assertIsNone(result["profile_resolved"])
        self.assertEqual(json.loads(body)["ja3"], ja3)

    def test_ordered_headers_and_extra_fingerprint_order_reach_the_server(self):
        headers = [["X-Second", "second"], ["X-First", "first"]]
        for version in ("v1.1", "v2"):
            for reorder in (False, True):
                with self.subTest(version=version, reorder=reorder):
                    result, body = self.run_probe(
                        {
                            "http_version": version,
                            "default_headers": False,
                            "headers": headers,
                            **(
                                {"extra_fp": {"header_order": "x-first,x-second"}}
                                if reorder
                                else {}
                            ),
                        }
                    )
                    self.assertTrue(result["ok"], result)
                    observed = json.loads(body)
                    expected = [["x-second", "second"], ["x-first", "first"]]
                    self.assertEqual(
                        [pair for pair in observed["headers"] if pair[0].startswith("x-")],
                        expected[::-1] if reorder else expected,
                    )
                    self.assertNotIn("user-agent", dict(observed["headers"]))

    def test_compressed_responses_are_decoded_before_body_limit(self):
        for version in ("v1.1", "v2"):
            for encoding in ("gzip", "deflate", "br"):
                with self.subTest(version=version, encoding=encoding):
                    result, body = self.run_probe(
                        {"url": self.server.url + "/" + encoding, "http_version": version}
                    )
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(body, COMPRESSED_BODY)
                    self.assertEqual(result["body_bytes"], len(COMPRESSED_BODY))
                    self.assertFalse(result["body_truncated"])
                    limited, body = self.run_probe(
                        {
                            "url": self.server.url + "/" + encoding,
                            "http_version": version,
                            "max_body_bytes": 20,
                        }
                    )
                    self.assertTrue(limited["ok"], limited)
                    self.assertEqual(body, COMPRESSED_BODY[:20])
                    self.assertTrue(limited["body_truncated"])

    def test_explicit_connect_proxy_preserves_observed_tls_and_http2(self):
        direct, body = self.run_probe()
        self.assertTrue(direct["ok"], direct)
        baseline = json.loads(body)
        with HTTPConnectProxy() as proxy, patch.dict(os.environ, {"NO_PROXY": "*"}):
            result, body = self.run_probe({"route": "proxy", "proxy": proxy.url})
            self.assertTrue(result["ok"], result)
            observed = json.loads(body)
            self.assertEqual(len(proxy.requests), 1)
            self.assertEqual(proxy.requests[0]["method"], "CONNECT")
            self.assertEqual(proxy.requests[0]["authority"], f"localhost:{self.server.port}")
            self.assertTrue(proxy.requests[0]["connected"])
        self.assertEqual(observed["ja3n"], baseline["ja3n"])
        self.assertEqual(observed["http2_settings"], baseline["http2_settings"])
        self.assertEqual(observed["headers"], baseline["headers"])
        self.assertEqual(result["actual_http_version"], "V2_0")
        # This synthetic proxy is a transparent tunnel. Real proxy interception
        # can replace the origin-side fingerprint; the public report stays cautious.
        self.assertEqual(result["origin_tls_fingerprint"], "depends-on-proxy-interception")
        self.assertFalse(result["fingerprint_verified"])

    def test_direct_ignores_ambient_proxies_and_saves_private_results(self):
        values = {
            name: "http://127.0.0.1:1"
            for name in (
                "HTTP_PROXY",
                "HTTPS_PROXY",
                "ALL_PROXY",
                "http_proxy",
                "https_proxy",
                "all_proxy",
            )
        }
        values["NO_PROXY"] = "*"
        with patch.dict(os.environ, values):
            result, body = self.run_probe(
                {"headers": {"Authorization": "Bearer synthetic-private"}}
            )
        self.assertTrue(result["ok"], result)
        self.assertNotIn("synthetic-private", json.dumps(result))
        self.assertIn(b"synthetic-private", body)
        directory = Path(result["output_dir"])
        self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
        for path in directory.iterdir():
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_requests_are_single_shot_and_do_not_follow_by_default(self):
        before = len(self.server.observations)
        result, _ = self.run_probe({"url": self.server.url + "/redirect", "http_version": "v1.1"})
        self.assertEqual(result["status_code"], 302)
        self.assertEqual(len(self.server.observations) - before, 1)
        before = len(self.server.observations)
        result, body = self.run_probe(
            {"http_version": "v1.1", "method": "POST", "json": {"value": 42}}
        )
        self.assertEqual(json.loads(json.loads(body)["body"]), {"value": 42})
        self.assertEqual(len(self.server.observations) - before, 1)
        denied, _ = self.run_probe({"url": self.server.url + "/deny", "http_version": "v1.1"})
        self.assertTrue(denied["ok"])
        self.assertFalse(denied["http_success"])

    def test_body_limit_is_explicit_and_tls_verification_stays_enabled(self):
        result, body = self.run_probe(
            {"url": self.server.url + "/large", "http_version": "v1.1", "max_body_bytes": 50}
        )
        self.assertEqual(len(body), 50)
        self.assertTrue(result["body_truncated"])
        failed, _ = self.run_probe({"verify": True})
        self.assertFalse(failed["ok"])
        self.assertTrue(failed["tls_verification"])

    def test_http3_fallback_reports_actual_negotiated_http2(self):
        result, _ = self.run_probe({"http_version": "v3"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["requested_http_version"], "v3")
        self.assertEqual(result["actual_http_version"], "V2_0")

    def test_invalid_profiles_fingerprints_and_routes_fail_before_request(self):
        cases = [
            {"impersonate": "commercial_999"},
            {"ja4": "t13-example"},
            {"ja3": "a" * 32},
            {"akamai": "hash"},
            {"extra_fp": {"made_up_option": 1}},
            {"route": "capture", "http_version": "v3"},
            {"impersonate": "chrome99", "http_version": "v3only"},
            {"impersonate": "firefox153", "http_version": "v3"},
            {"impersonate": "firefox154", "http_version": "v3only"},
            {"impersonate": "firefox", "http_version": "v3"},
            {"proxy": "http://localhost:8080"},
            {"url": "file:///etc/passwd"},
            {"url": "https://user:password@example.com"},
            {"data": "x", "json": {}},
            {"timeout": float("nan")},
            {"headers": {"X-Test": "bad\r\nheader"}},
        ]
        before = len(self.server.observations)
        for case in cases:
            with self.subTest(case=case), self.assertRaises(http_probe.ProbeError):
                self.run_probe(case)
        self.assertEqual(len(self.server.observations), before)

    def test_existing_output_is_not_overwritten(self):
        output = self.root / "existing"
        output.mkdir(exist_ok=True)
        sentinel = output / "keep.txt"
        sentinel.write_text("keep")
        with self.assertRaises(FileExistsError):
            http_probe.request({"url": self.server.url, "verify": str(self.server.cert)}, output)
        self.assertEqual(sentinel.read_text(), "keep")

    def test_controller_uses_bound_target_and_stdin_without_browser_changes(self):
        ex = Mock()
        ex.docker.return_value = subprocess.CompletedProcess([], 0, b'{"ok":true}', b"")
        spec = self.root / "private-request.json"
        spec.write_text(
            json.dumps(
                {"url": "https://example.com", "headers": {"Authorization": "synthetic-private"}}
            )
        )
        session = {"container": "owned", "host": {"hostname": "selected-server"}}
        with (
            patch.object(http_client.sessions, "bound", return_value=(session, ex)),
            patch.object(
                http_client.sessions, "owned_container", return_value={"State": {"Running": True}}
            ),
        ):
            result = http_client.control(Mock(), "test-session", "request", spec)
        self.assertEqual(result["hostname"], "selected-server")
        self.assertEqual(ex.docker.call_count, 1)
        self.assertNotIn("synthetic-private", str(ex.docker.call_args.args))
        self.assertIn(b"synthetic-private", ex.docker.call_args.kwargs["input"])

    def test_cli_http_error_is_a_failure_status(self):
        with (
            patch.object(http_client, "control", return_value={"ok": True, "http_success": False}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(cli.main(["http", "request", "s-test", "--spec", "fixture.json"]), 1)


if __name__ == "__main__":
    unittest.main()
