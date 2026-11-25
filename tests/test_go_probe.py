import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from unittest.mock import Mock
import subprocess
import uuid
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace

from browser_workbench import cli, go_probe, http_client, http_probe
from browser_workbench.config import WorkbenchError
from http_fingerprint_fixture import FingerprintServer


class GoProbeVersionTests(unittest.TestCase):
    def test_metadata_http_go_pin_controls_reports_and_library_compatibility(self):
        config = SimpleNamespace(TLSConfig=type("TLSConfig", (), {}))
        for version in ("2.001b1", "2.002b1"):
            with (
                self.subTest(version=version),
                patch.object(
                    go_probe.importlib.metadata,
                    "requires",
                    return_value=[
                        "requests-go==9.9; extra == 'capture'",
                        f'requests-go=={version}; extra == "http-go"',
                    ],
                ),
                patch.object(go_probe.importlib.metadata, "version", return_value=version),
                patch.dict(
                    "sys.modules",
                    {"requests_go.tls_config": SimpleNamespace(config=config)},
                ),
            ):
                self.assertEqual(go_probe.expected_version(), version)
                self.assertEqual(go_probe.load_library()[0], config)
                self.assertEqual(go_probe.catalog({}, {})["requests_go_version"], version)

    def test_installed_requests_go_cannot_supply_its_own_compatibility_target(self):
        for requirements in (["requests-go==2.001; extra == 'http-go'"], []):
            with (
                self.subTest(requirements=requirements),
                patch.object(go_probe.importlib.metadata, "requires", return_value=requirements),
                patch.object(go_probe.importlib.metadata, "version", return_value="9.999"),
                self.assertRaisesRegex(http_probe.ProbeError, "version mismatch"),
            ):
                go_probe.load_library()

    def test_source_checkout_uses_pyproject_and_missing_pin_stays_unknown(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(
                go_probe.importlib.metadata,
                "requires",
                side_effect=go_probe.importlib.metadata.PackageNotFoundError,
            ),
            patch.object(
                go_probe, "__file__", str(Path(directory) / "src/browser_workbench/go_probe.py")
            ),
        ):
            self.assertIsNone(go_probe.expected_version())
            project = Path(directory) / "pyproject.toml"
            for version in ("3.001b1", "3.002b1"):
                project.write_text(
                    f'[project.optional-dependencies]\nhttp-go = ["requests-go=={version}"]\n'
                )
                self.assertEqual(go_probe.expected_version(), version)


class GoProbeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bw-go-unit-")
        cls.root = Path(cls.temp.name)
        cls.server = FingerprintServer(cls.root / "tls")

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.temp.cleanup()

    def probe(self, extra=None):
        out = self.root / uuid.uuid4().hex
        result = http_probe.request(
            {
                "backend": "requests-go",
                "url": self.server.url,
                "verify": str(self.server.cert),
                **(extra or {}),
            },
            out,
        )
        body = (out / "body.bin").read_bytes() if result.get("ok") else b""
        return result, body

    def http_server(self, handler):
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def close():
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

        self.addCleanup(close)
        return f"http://127.0.0.1:{server.server_port}"

    def test_offline_profiles_are_builtin_and_keep_curl_default(self):
        catalog = http_probe.profiles("requests-go")
        self.assertTrue(catalog["ok"], catalog)
        self.assertEqual(catalog["requests_go_version"], "1.0.10b1")
        self.assertEqual(catalog["aliases"]["chrome"], "TLS_CHROME_LATEST")
        self.assertFalse(catalog["automatic_updates"])
        self.assertFalse(catalog["browser_headers_included"])
        self.assertEqual(catalog["native"]["source"], "upstream-release-package")
        self.assertFalse(catalog["native"]["protocol_reporting"])
        curl_catalog = http_probe.profiles()
        self.assertEqual(curl_catalog["backend"], "curl_cffi")
        self.assertEqual(curl_catalog["curl_cffi_version"], "0.17.0")
        self.assertEqual(curl_catalog["aliases"]["chrome"], "chrome152")

    def test_chrome_and_firefox_use_go_tls_and_http2(self):
        a, ab = self.probe({"impersonate": "chrome"})
        b, bb = self.probe({"impersonate": "firefox"})
        self.assertTrue(a["ok"], a)
        self.assertTrue(b["ok"], b)
        ar, br = json.loads(ab), json.loads(bb)
        self.assertEqual(ar["alpn"], "h2")
        self.assertEqual(br["alpn"], "h2")
        self.assertNotEqual(ar["ja3n"], br["ja3n"])
        self.assertNotEqual(ar["http2_settings"], br["http2_settings"])
        self.assertFalse(a["fingerprint_verified"])
        # Upstream Python synthesizes HTTP/1.1 status lines even for HTTP/2.
        # Keep the package's missing protocol metadata unknown even when the
        # independent fixture proves that HTTP/2 was negotiated.
        self.assertIsNone(a["actual_http_version"])
        self.assertFalse(a["protocol_reported"])

    def test_headers_json_and_binary_are_not_silently_rewritten(self):
        result, body = self.probe(
            {
                "method": "POST",
                "json": {"value": 42},
                "headers": [["X-Test", "first"], ["Authorization", "synthetic-private"]],
            }
        )
        self.assertTrue(result["ok"], result)
        observed = json.loads(body)
        self.assertEqual(json.loads(observed["body"]), {"value": 42})
        self.assertEqual(dict(observed["headers"])["authorization"], "synthetic-private")
        self.assertNotIn("synthetic-private", json.dumps(result))
        result, body = self.probe({"method": "POST", "data_base64": "YQBi"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(json.loads(body)["body"], "a\x00b")

    def test_direct_ignores_ambient_proxy_and_ca(self):
        env = {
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
        env.update(
            SSL_CERT_FILE="/missing/ambient-ca",
            SSL_CERT_DIR="/missing/ambient-dir",
            REQUESTGO_DEPPATH="/missing/unrelated-native.so",
        )
        with patch.dict(os.environ, env):
            result, _ = self.probe()
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["tls_verification"])

    def test_ca_selection_is_not_cached_across_requests(self):
        success, _ = self.probe()
        failure, _ = self.probe({"verify": True})
        again, _ = self.probe()
        self.assertTrue(success["ok"], success)
        self.assertFalse(failure["ok"])
        self.assertTrue(failure["tls_verification"])
        self.assertTrue(again["ok"], again)

    def test_no_retries_or_redirects_by_default(self):
        before = len(self.server.observations)
        result, _ = self.probe({"url": self.server.url + "/deny", "http_version": "v1.1"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["status_code"], 403)
        self.assertFalse(result["http_success"])
        self.assertEqual(len(self.server.observations) - before, 1)
        result, _ = self.probe({"url": self.server.url + "/redirect", "http_version": "v1.1"})
        self.assertEqual(result["status_code"], 302)
        self.assertEqual(result["redirect_count"], 0)
        result, _ = self.probe(
            {"url": self.server.url + "/redirect", "http_version": "v1.1", "allow_redirects": True}
        )
        self.assertEqual(result["status_code"], 200)
        self.assertEqual(result["redirect_count"], 1)

    def test_body_cap_and_private_artifacts(self):
        result, body = self.probe(
            {"url": self.server.url + "/large", "http_version": "v1.1", "max_body_bytes": 55}
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(len(body), 55)
        self.assertTrue(result["body_truncated"])
        out = Path(result["output_dir"])
        self.assertEqual(out.stat().st_mode & 0o777, 0o700)
        for file in out.iterdir():
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            http_probe.request({"backend": "requests-go", "url": self.server.url}, out)

    def test_redirect_strips_credentials_and_applies_tls_on_the_new_origin(self):
        target = self.server.url
        seen = []

        class Redirect(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(dict(self.headers))
                self.send_response(302)
                self.send_header("Location", target)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *args):
                pass

        url = self.http_server(Redirect)
        baseline, base_body = self.probe()
        result, body = self.probe(
            {
                "url": url,
                "allow_redirects": True,
                "headers": {"Authorization": "synthetic-private", "Cookie": "private=1"},
            }
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["redirect_count"], 1)
        observed = json.loads(body)
        self.assertEqual(observed["ja3n"], json.loads(base_body)["ja3n"])
        self.assertNotIn("authorization", dict(observed["headers"]))
        self.assertNotIn("cookie", dict(observed["headers"]))
        self.assertEqual(seen[0]["Authorization"], "synthetic-private")

    def test_decoding_limit_and_timeout_remain_single_shot(self):
        import gzip

        seen = []

        class Response(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.path)
                if self.path == "/slow":
                    time.sleep(2)
                body = gzip.compress(b"x" * 65536)
                try:
                    self.send_response(200)
                    self.send_header("Content-Encoding", "gzip")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):
                pass

        url = self.http_server(Response)
        result, body = self.probe({"url": url + "/gzip", "max_body_bytes": 111})
        self.assertTrue(result["ok"], result)
        self.assertEqual(body, b"x" * 111)
        self.assertTrue(result["body_truncated"])
        start = time.monotonic()
        failure, _ = self.probe({"url": url + "/slow", "timeout": 1})
        self.assertFalse(failure["ok"])
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(seen.count("/slow"), 1)

    def test_custom_http2_settings_are_observed(self):
        result, body = self.probe(
            {
                "tls_config": {
                    "http2_settings": {
                        "settings": {
                            "HEADER_TABLE_SIZE": 65536,
                            "INITIAL_WINDOW_SIZE": 131072,
                            "MAX_FRAME_SIZE": 16384,
                        },
                        "settings_order": [
                            "HEADER_TABLE_SIZE",
                            "INITIAL_WINDOW_SIZE",
                            "MAX_FRAME_SIZE",
                        ],
                        "connection_flow": 12517377,
                    },
                    "pseudo_header_order": [":method", ":path", ":authority", ":scheme"],
                }
            }
        )
        self.assertTrue(result["ok"], result)
        observed = json.loads(body)
        self.assertEqual(observed["http2_settings"], [[1, 65536], [4, 131072], [5, 16384]])
        self.assertEqual(observed["window_update"], 12517377)
        self.assertEqual(
            [k for k, _ in observed["headers"] if k.startswith(":")],
            [":method", ":path", ":authority", ":scheme"],
        )

    def test_clienthello_hex_is_observed_without_executing_a_browser(self):
        import http_fingerprint_fixture as fixture

        packets = []
        original = fixture.client_hello

        def capture(data):
            packets.append(data.hex())
            return original(data)

        with patch.object(fixture, "client_hello", side_effect=capture):
            baseline, body = self.probe()
        self.assertTrue(baseline["ok"], baseline)
        result, replay = self.probe(
            {"tls_config": {"tls_extensions": {"client_hello_hex_stream": packets[0]}}}
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(json.loads(body)["ja3n"], json.loads(replay)["ja3n"])

    def test_snapshot_import_preserves_fingerprint_without_importing_credentials(self):
        ja3 = "771,4865-4866-4867-49195-49199,0-10-11-13-16-23-35-43-45-51,29-23,0"
        snapshot = {
            "http_version": "h2",
            "user_agent": "synthetic-snapshot-agent",
            "tls": {
                "ja3": ja3,
                "extensions": [
                    {
                        "name": "signature_algorithms (13)",
                        "signature_algorithms": [
                            "ecdsa_secp256r1_sha256",
                            "rsa_pss_rsae_sha256",
                            "rsa_pkcs1_sha256",
                        ],
                    },
                    {"name": "supported_versions (43)", "versions": ["TLS 1.3", "TLS 1.2"]},
                    {
                        "name": "psk_key_exchange_modes (45)",
                        "PSK_Key_Exchange_Mode": "psk_dhe_ke (1)",
                    },
                    {"name": "key_share (51)", "shared_keys": [{"X25519 (29)": "synthetic"}]},
                ],
            },
            "http2": {
                "sent_frames": [
                    {
                        "frame_type": "SETTINGS",
                        "settings": ["HEADER_TABLE_SIZE = 65536", "INITIAL_WINDOW_SIZE = 131072"],
                    },
                    {"frame_type": "WINDOW_UPDATE", "increment": 12517377},
                    {
                        "frame_type": "HEADERS",
                        "stream_id": 1,
                        "headers": [
                            ":method: GET",
                            ":path: /",
                            ":authority: localhost",
                            ":scheme: https",
                            "cookie: must-not-import",
                            "authorization: must-not-import",
                        ],
                    },
                ]
            },
        }
        result, body = self.probe({"fingerprint_snapshot": snapshot})
        self.assertTrue(result["ok"], result)
        observed = json.loads(body)
        self.assertEqual(observed["ja3"], ja3)
        self.assertEqual(observed["http2_settings"], [[1, 65536], [4, 131072]])
        self.assertNotIn("cookie", dict(observed["headers"]))
        self.assertNotIn("authorization", dict(observed["headers"]))

    def test_rejects_unsupported_and_ambiguous_inputs_before_network(self):
        before = len(self.server.observations)
        cases = [
            {"http_version": "v3"},
            {"ja4": "hash"},
            {"impersonate": "private_999"},
            {"tls_config": {"id": "shared-native-session"}},
            {"timeout": 0},
            {"headers": [["X-Test", "a"], ["x-test", "b"]]},
            {"headers": {"Header-Order:": "bad"}},
            {"tls_config": {"tls_extensions": {"unknown": "x"}}},
            {"tls_config": {"ja3": "hash"}},
            {"fingerprint_snapshot": "file.json"},
            {"fingerprint_snapshot": {}},
            {"proxy": "http://127.0.0.1:1"},
            {"url": "https://user:password@localhost/"},
        ]
        for spec in cases:
            with self.subTest(spec=spec), self.assertRaises(http_probe.ProbeError):
                self.probe(spec)
        self.assertEqual(len(self.server.observations), before)

    def test_cli_explicit_backend_is_forwarded_and_conflicts_rejected(self):
        with (
            patch.object(http_client, "control", return_value={"ok": True}) as control,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(
                cli.main(["http", "profiles", "s-test", "--backend", "requests-go"]), 0
            )
            self.assertEqual(control.call_args.kwargs["backend"], "requests-go")
        with self.assertRaises(http_probe.ProbeError):
            http_probe.execute(
                {"action": "request", "backend": "curl_cffi", "spec": {"backend": "requests-go"}}
            )
        with (
            patch.object(go_probe.sys, "platform", "darwin"),
            self.assertRaises(http_probe.ProbeError),
        ):
            go_probe.prepare({"url": "https://example.com"})

    def test_old_image_cannot_silently_return_curl_for_a_go_selection(self):
        ex = Mock()
        ex.docker.return_value = subprocess.CompletedProcess(
            [], 0, b'{"ok":true,"curl_cffi_version":"0.16.3"}', b""
        )
        with (
            patch.object(
                http_client.sessions, "bound", return_value=({"container": "owned", "host": {}}, ex)
            ),
            patch.object(
                http_client.sessions, "owned_container", return_value={"State": {"Running": True}}
            ),
        ):
            self.assertTrue(http_client.control(Mock(), "session", "profiles")["ok"])
            with self.assertRaises(WorkbenchError):
                http_client.control(Mock(), "session", "profiles", backend="requests-go")


if __name__ == "__main__":
    unittest.main()
