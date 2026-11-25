"""Real decoder and streaming regressions for the official mitmproxy upgrade."""

import io
import tempfile
import unittest
import uuid
from pathlib import Path

from mitmproxy import connection, http
from mitmproxy.addons.savehar import SaveHar
from mitmproxy.io import FlowReader, FlowWriter
from mitmproxy.net import encoding
from browser_workbench import http_probe
from http_fingerprint_fixture import FingerprintServer, ZSTD_BODY, ZSTD_FRAMES, ZSTD_LARGE_FRAMES


class ZstdCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bw-zstd-unit-")
        cls.root = Path(cls.temp.name)
        cls.server = FingerprintServer(cls.root / "tls")

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.temp.cleanup()

    def test_mitmproxy_reads_legacy_multiframe_and_empty_payloads(self):
        self.assertEqual(encoding.decode(ZSTD_FRAMES, "zstd"), ZSTD_BODY)
        self.assertEqual(encoding.decode(ZSTD_LARGE_FRAMES, "zstd"), b"x" * 131072)
        self.assertEqual(encoding.decode(b"", "zstd"), b"")
        self.assertEqual(encoding.decode(encoding.encode(ZSTD_BODY, "zstd"), "zstd"), ZSTD_BODY)

    def test_flow_file_preserves_compressed_wire_bytes_and_decoded_body(self):
        flow = http.HTTPFlow(
            connection.Client(peername=("127.0.0.1", 1234), sockname=("127.0.0.1", 8080)),
            connection.Server(address=("example.invalid", 443)),
        )
        flow.request = http.Request.make("GET", "https://example.invalid/zstd")
        flow.response = http.Response.make(
            200, b"", {"content-encoding": "zstd", "content-type": "application/json"}
        )
        flow.response.raw_content = ZSTD_FRAMES
        flow.response.headers["content-length"] = str(len(ZSTD_FRAMES))
        data = io.BytesIO()
        FlowWriter(data).add(flow)
        data.seek(0)
        restored = list(FlowReader(data).stream())[0]
        self.assertEqual(restored.response.raw_content, ZSTD_FRAMES)
        self.assertEqual(restored.response.content, ZSTD_BODY)
        har = SaveHar().make_har([restored])
        self.assertEqual(
            har["log"]["entries"][0]["response"]["content"]["text"], ZSTD_BODY.decode()
        )

    def probe(self, backend, protocol, path, **extra):
        output = self.root / uuid.uuid4().hex
        result = http_probe.request(
            {
                "backend": backend,
                "url": self.server.url + path,
                "verify": str(self.server.cert),
                "http_version": protocol,
                **extra,
            },
            output,
        )
        return result, output

    def test_both_backends_decode_multiframe_over_http1_and_http2(self):
        for backend in http_probe.BACKENDS:
            for protocol in ("v1.1", "v2"):
                with self.subTest(backend=backend, protocol=protocol):
                    result, output = self.probe(backend, protocol, "/zstd")
                    self.assertTrue(result["ok"], result)
                    self.assertEqual((output / "body.bin").read_bytes(), ZSTD_BODY)
                    self.assertEqual(result["body_bytes"], len(ZSTD_BODY))
                    self.assertFalse(result["body_truncated"])

    def test_both_backends_limit_decoded_bytes_over_http1_and_http2(self):
        for backend in http_probe.BACKENDS:
            for protocol in ("v1.1", "v2"):
                with self.subTest(backend=backend, protocol=protocol):
                    result, output = self.probe(
                        backend, protocol, "/zstd-large", max_body_bytes=111
                    )
                    self.assertTrue(result["ok"], result)
                    self.assertEqual((output / "body.bin").read_bytes(), b"x" * 111)
                    self.assertTrue(result["body_truncated"])
                    self.assertEqual(result["body_bytes"], 111)

    def test_corrupt_zstd_is_rejected_without_a_completed_response_file(self):
        with self.assertRaises(ValueError):
            encoding.decode(b"not a zstd frame", "zstd")
        for backend in http_probe.BACKENDS:
            with self.subTest(backend=backend):
                result, output = self.probe(backend, "v1.1", "/zstd-invalid")
                self.assertFalse(result["ok"], result)
                self.assertFalse((output / "body.bin").exists())
                self.assertTrue((output / "error.json").is_file())


if __name__ == "__main__":
    unittest.main()
