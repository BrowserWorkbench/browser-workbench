"""Exercise curl_cffi 0.17's public synchronous WSS interface on loopback."""

import json
from pathlib import Path
import socket
import ssl
import struct
import tempfile
import time
import unittest

from curl_cffi import CurlError, CurlWsFlag, Session, WebSocketClosed

from curl_websocket_fixture import (
    BINARY_MESSAGE,
    CLOSE_REASON,
    TEXT_MESSAGE,
    WebSocketServer,
    exchange,
)
from http_proxy_fixture import HTTPConnectProxy
from http_fingerprint_fixture import FingerprintServer


class CurlWebSocketTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bw-websocket-unit-")
        cls.root = Path(cls.temp.name)
        cls.http = FingerprintServer(cls.root / "http")
        cls.server = WebSocketServer(cls.root / "tls")
        cls.bundle = cls.root / "fixture-cas.pem"
        cls.bundle.write_bytes(cls.http.cert.read_bytes() + cls.server.cert.read_bytes())

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.http.close()
        cls.temp.cleanup()

    def observation(self, path):
        for _ in range(100):
            matches = [record for record in self.server.observations if record["path"] == path]
            if matches and "close_code" in matches[-1]:
                return matches[-1]
            time.sleep(0.01)
        self.fail("WSS fixture did not observe the close handshake")

    def test_verified_wss_echo_reassembles_text_and_preserves_binary_and_close(self):
        # mitmproxy uses OpenSSL too: both fixture issuers must remain selectable
        # in one CA store, rather than colliding on an identical issuer subject.
        context = ssl.create_default_context(cafile=str(self.bundle))
        with socket.create_connection(("127.0.0.1", self.server.port), timeout=5) as raw:
            with context.wrap_socket(raw, server_hostname="localhost"):
                pass
        path = "/direct-echo"
        hello = exchange(self.server.url + path, self.bundle)
        self.assertEqual(hello["alpn"], "http/1.1")
        self.assertTrue(hello["negotiated_tls"].startswith("TLS"))
        self.assertTrue(hello["ja3n"])
        observed = self.observation(path)
        self.assertEqual(
            observed["messages"][:2],
            [
                {"opcode": 1, "hex": TEXT_MESSAGE.encode().hex()},
                {"opcode": 2, "hex": BINARY_MESSAGE.hex()},
            ],
        )
        self.assertEqual(observed["close_code"], 1000)
        self.assertEqual(observed["close_reason"], CLOSE_REASON.decode())

    def test_default_verification_rejects_untrusted_wss_certificate(self):
        with Session(trust_env=False) as session:
            with self.assertRaises(CurlError) as caught:
                session.ws_connect(self.server.url + "/untrusted", timeout=5)
        self.assertEqual(caught.exception.code, 60)
        self.assertFalse(any(record["path"] == "/untrusted" for record in self.server.observations))

    def test_explicit_connect_proxy_preserves_origin_tls_and_upgrade(self):
        direct = exchange(self.server.url + "/proxy-direct", self.server.cert)
        with HTTPConnectProxy() as proxy:
            tunneled = exchange(self.server.url + "/proxy-tunneled", self.server.cert, proxy.url)
            self.assertEqual(len(proxy.requests), 1)
            self.assertEqual(proxy.requests[0]["method"], "CONNECT")
            self.assertEqual(proxy.requests[0]["authority"], f"localhost:{self.server.port}")
            self.assertTrue(proxy.requests[0]["connected"])
            # Keep the proxy running until the peer receives the close frame.
            self.assertEqual(self.observation("/proxy-tunneled")["close_code"], 1000)
        self.assertEqual(direct["ja3n"], tunneled["ja3n"])
        self.assertEqual(direct["alpn"], tunneled["alpn"])
        for hello in (direct, tunneled):
            hello["headers"] = [
                header for header in hello["headers"] if header[0] != "sec-websocket-key"
            ]
        self.assertEqual(direct["headers"], tunneled["headers"])

    def test_session_exit_closes_live_websocket_with_going_away(self):
        path = "/session-close"
        with Session(trust_env=False, impersonate="chrome") as session:
            ws = session.ws_connect(self.server.url + path, verify=str(self.server.cert), timeout=5)
            self.assertEqual(json.loads(ws.recv_str(timeout=5))["path"], path)
        self.assertTrue(ws.closed)
        self.assertEqual(self.observation(path)["close_code"], 1001)
        with self.assertRaises(WebSocketClosed):
            ws.send_str("after-session-close", timeout=1)

    def test_server_close_frame_is_received_and_connection_closes(self):
        with Session(trust_env=False, impersonate="chrome") as session:
            with session.ws_connect(
                self.server.url + "/server-close", verify=str(self.server.cert), timeout=5
            ) as ws:
                ws.recv_str(timeout=5)
                payload, flags = ws.recv(timeout=5)
                self.assertTrue(flags & CurlWsFlag.CLOSE)
                self.assertEqual(struct.unpack("!H", payload[:2])[0], 1000)
                self.assertEqual(payload[2:], b"server-finished")
                self.assertTrue(ws.closed)
                self.assertEqual(ws.close_code, 1000)
                self.assertEqual(ws.close_reason, "server-finished")
                with self.assertRaises(WebSocketClosed):
                    ws.recv(timeout=1)
        self.assertEqual(self.observation("/server-close")["close_code"], 1000)


if __name__ == "__main__":
    unittest.main()
