"""Exercise websockets on real loopback peers, including the fragment limit."""

import asyncio
import json
import ssl
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from websockets.exceptions import ConnectionClosed, ConnectionClosedError
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from curl_websocket_fixture import WebSocketServer, exchange_websockets
from http_proxy_fixture import HTTPConnectProxy


class WebsocketsCompatibilityTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="bw-websockets-unit-")
        cls.server = WebSocketServer(Path(cls.temp.name))

    @classmethod
    def tearDownClass(cls):
        cls.server.close()
        cls.temp.cleanup()

    def test_verified_wss_reassembles_utf8_and_binary_with_ping_and_close(self):
        observed = exchange_websockets(self.server.url + "/websockets-direct", self.server.cert)
        self.assertEqual(observed["alpn"], "http/1.1")
        self.assertTrue(observed["negotiated_tls"].startswith("TLS"))

    def test_http_connect_proxy_preserves_tls_and_websocket_exchange(self):
        direct = exchange_websockets(self.server.url + "/proxy-direct", self.server.cert)
        with HTTPConnectProxy() as proxy:
            tunneled = exchange_websockets(
                self.server.url + "/proxy-tunneled", self.server.cert, proxy.url
            )
            self.assertEqual(len(proxy.requests), 1)
            self.assertEqual(proxy.requests[0]["method"], "CONNECT")
            self.assertTrue(proxy.requests[0]["connected"])
        self.assertEqual(direct["ja3n"], tunneled["ja3n"])
        self.assertEqual(direct["alpn"], tunneled["alpn"])

    def test_default_verification_rejects_untrusted_wss_certificate(self):
        async def untrusted():
            async with connect(self.server.url + "/untrusted", proxy=None, open_timeout=5):
                self.fail("Untrusted WSS connection succeeded")

        with self.assertRaises(ssl.SSLCertVerificationError):
            asyncio.run(untrusted())

    def test_recv_accepts_4096_frames_and_rejects_4097_even_with_small_payload(self):
        async def check_boundary(fragments):
            async def send_fragments(connection):
                try:
                    # send(iterable) adds a final empty continuation frame.
                    await connection.send(["x"] * fragments)
                    await connection.wait_closed()
                except ConnectionClosed:
                    pass

            async with serve(
                send_fragments, "127.0.0.1", 0, compression=None, close_timeout=2
            ) as server:
                async with connect(
                    f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}",
                    proxy=None,
                    compression=None,
                    close_timeout=2,
                ) as ws:
                    if fragments == 4095:
                        self.assertEqual(await asyncio.wait_for(ws.recv(), 5), "x" * fragments)
                    else:
                        with self.assertRaises(ConnectionClosedError) as caught:
                            await asyncio.wait_for(ws.recv(), 5)
                        self.assertEqual(caught.exception.sent.code, 1009)
                        self.assertIn("fragment", caught.exception.sent.reason)

        for fragments in (4095, 4096):
            with self.subTest(wire_frames=fragments + 1):
                asyncio.run(check_boundary(fragments))

    def stalled_tls(self, phase):
        # Run the real worker in a subprocess: a sync-client regression would
        # otherwise hang the test runner during context-manager cleanup.
        script = """import json,sys
sys.path.insert(0, sys.argv[1])
from curl_websocket_fixture import exchange_websockets
try:
    exchange_websockets(sys.argv[2], sys.argv[3], timeout=.25)
except TimeoutError:
    print(json.dumps({'timeout_handled': True}))
else:
    raise AssertionError('Incomplete TLS record did not cause a timeout')
"""
        path = "/stall-tls-" + phase + "-upgrade"
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                script,
                str(Path(__file__).resolve().parent),
                self.server.url + path,
                str(self.server.cert),
            ],
            capture_output=True,
            text=True,
            timeout=4,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(json.loads(result.stdout)["timeout_handled"])
        self.assertTrue(any(item["path"] == path for item in self.server.observations))

    def test_open_timeout_cleans_up_when_peer_stalls_mid_tls_record(self):
        self.stalled_tls("before")

    def test_recv_timeout_cleans_up_when_peer_stalls_mid_tls_record(self):
        self.stalled_tls("after")

    def test_doctor_reports_stalled_tls_without_hanging_during_cleanup(self):
        script = """import argparse,contextlib,io,json,os,sys,tempfile
from pathlib import Path
from unittest.mock import Mock,patch
from browser_workbench import flows
os.environ['SSL_CERT_FILE'] = sys.argv[2]
with tempfile.TemporaryDirectory() as directory:
    archive = Path(directory) / 'empty.mitm'
    archive.touch()
    client = Mock(base_url='https://localhost', timeout=.25, headers={})
    client.state.return_value = {'version': 'fixture'}
    client.metadata.return_value = []
    client.xsrf_headers.return_value = {'X-XSRFToken': 'fixture'}
    client.options.return_value = {'save_stream_file': {'value': str(archive)}}
    output = io.StringIO()
    with patch.object(flows, 'websocket_url', return_value=sys.argv[1]):
        with contextlib.redirect_stdout(output):
            status = flows.cmd_doctor(client, argparse.Namespace(json=True))
    result = json.loads(output.getvalue())
    assert status == 2, result
    assert next(item for item in result if item['name'] == 'WebSocket')['ok'] is False
    print(json.dumps({'timeout_handled': True}))
"""
        for phase in ("before", "after"):
            with self.subTest(phase=phase):
                path = "/stall-tls-" + phase + "-upgrade"
                baseline = sum(item["path"] == path for item in self.server.observations)
                result = subprocess.run(
                    [sys.executable, "-c", script, self.server.url + path, str(self.server.cert)],
                    capture_output=True,
                    text=True,
                    timeout=6,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertTrue(json.loads(result.stdout)["timeout_handled"])
                self.assertGreater(
                    sum(item["path"] == path for item in self.server.observations), baseline
                )


if __name__ == "__main__":
    unittest.main()
