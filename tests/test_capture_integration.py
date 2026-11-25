"""Exercise the pinned mitmweb server, including a hidden flow and authentication."""

import asyncio
import contextlib
import io
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import httpx
from websockets.asyncio.client import connect

from mitmproxy import connection, http
from mitmproxy.io import FlowWriter, FlowReader
from browser_workbench.mitmclient import MitmwebClient, MitmctlError
from browser_workbench import flows
from http_fingerprint_fixture import ZSTD_BODY, ZSTD_FRAMES


class CaptureIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.temp.name)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        cls.url = f"http://127.0.0.1:{port}"
        cls.token = secrets.token_urlsafe(24)
        cls.log = (cls.root / "server.log").open("w+")
        addon = Path(__file__).resolve().parents[1] / "runtime/capture_api.py"
        cls.process = subprocess.Popen(
            [
                str(Path(__import__("sys").executable).with_name("mitmweb")),
                "--listen-host",
                "127.0.0.1",
                "--listen-port",
                "0",
                "--web-host",
                "127.0.0.1",
                "--web-port",
                str(port),
                "--set",
                "confdir=" + str(cls.root / "ca"),
                "--set",
                "web_password=" + cls.token,
                "--no-web-open-browser",
                "-s",
                str(addon),
            ],
            stdout=cls.log,
            stderr=cls.log,
        )
        cls.environment = patch.dict(os.environ, {"MITMPROXY_WEB_PASSWORD": cls.token})
        cls.environment.start()
        cls.client = MitmwebClient(cls.url, timeout=1)
        for _ in range(100):
            try:
                cls.client.state()
                break
            except MitmctlError:
                time.sleep(0.1)
        else:
            cls.process.terminate()
            cls.process.wait()
            cls.log.seek(0)
            raise RuntimeError(cls.log.read())

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        cls.environment.stop()
        cls.process.terminate()
        cls.process.wait(timeout=10)
        cls.log.close()
        cls.temp.cleanup()

    def setUp(self):
        self.client.set_options({"view_filter": None})
        data = io.BytesIO()
        writer = FlowWriter(data)
        for host in ["visible.example", "hidden.example"]:
            flow = http.HTTPFlow(
                connection.Client(peername=("127.0.0.1", 1234), sockname=("127.0.0.1", 8080)),
                connection.Server(address=(host, 443)),
            )
            flow.request = http.Request.make(
                "GET", "https://" + host + "/api", headers={"accept": "application/json"}
            )
            flow.response = http.Response.make(
                200, b'{"success":true}', {"content-type": "application/json"}
            )
            writer.add(flow)
        self.client.request("POST", "/flows/dump", files={"file": ("sample.mitm", data.getvalue())})
        self.client.set_options({"view_filter": "~d visible.example"})

    def test_query_and_export_include_hidden_flow_without_changing_ui(self):
        result = flows.get_live_flows(self.client, "~d hidden.example")
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["request"]["host"], "hidden.example")
        output = self.root / "hidden.mitm"
        args = flows.build_parser().parse_args(["save", "~d hidden.example", str(output)])
        with contextlib.redirect_stdout(io.StringIO()):
            flows.cmd_save(self.client, args)
        with output.open("rb") as stream:
            saved = list(FlowReader(stream).stream())
        self.assertEqual([f.request.host for f in saved], ["hidden.example"])
        self.assertEqual(self.client.options()["view_filter"]["value"], "~d visible.example")
        self.assertEqual(self.client.resolve(saved[0].id)["request"]["host"], "hidden.example")

    def test_search_does_not_change_ui(self):
        args = flows.build_parser().parse_args(["search", "success", "~d hidden.example", "--json"])
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            flows.cmd_search(self.client, args)
        self.assertIn("hidden.example", output.getvalue())
        self.assertEqual(self.client.options()["view_filter"]["value"], "~d visible.example")

    def test_unauthenticated_api_fails(self):
        with patch.dict(os.environ, {"MITMPROXY_WEB_PASSWORD": ""}):
            with MitmwebClient(self.url) as client:
                with self.assertRaises(MitmctlError):
                    client.state()

    def test_authenticated_websocket_receives_flow_update_and_closes_normally(self):
        flow = self.client.parsed_flows("~d visible.example")[0]

        async def receive_update():
            async with connect(
                flows.websocket_url(self.url),
                additional_headers=self.client.headers,
                proxy=None,
                open_timeout=5,
            ) as ws:
                self.assertEqual(ws.response.status_code, 101)
                self.client.update_flow(flow.id, {"comment": "websockets-update-fixture"})
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    message = json.loads(await asyncio.wait_for(ws.recv(), 5))
                    if message.get("type") == "flows/update":
                        data = message["payload"]["flow"]
                        if data.get("id") == flow.id:
                            self.assertEqual(data["comment"], "websockets-update-fixture")
                            break
                else:
                    self.fail("mitmweb WebSocket did not deliver the flow update")
                await asyncio.wait_for(await ws.ping(b"workbench-mitmweb"), 5)
            self.assertEqual(ws.close_code, 1000)

        asyncio.run(receive_update())

    def test_token_link_establishes_browser_cookie(self):
        with httpx.Client(base_url=self.url, trust_env=False) as browser:
            self.assertEqual(browser.get("/?token=incorrect").status_code, 403)
            self.assertEqual(browser.get("/flows").status_code, 403)
            self.assertEqual(browser.get("/", params={"token": self.token}).status_code, 200)
            self.assertTrue(browser.cookies)
            # Subsequent UI requests carry only the cookie, not the query token.
            self.assertEqual(browser.get("/flows").status_code, 200)

    def test_wait_sees_ui_hidden_response(self):
        args = flows.build_parser().parse_args(
            ["wait", "~d hidden.example", "--timeout", "1", "--jsonl"]
        )
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(flows.cmd_wait(self.client, args), 0)
        self.assertIn("hidden.example", output.getvalue())
        self.assertEqual(self.client.options()["view_filter"]["value"], "~d visible.example")

    def test_delete_filter_removes_only_matching_flow(self):
        args = flows.build_parser().parse_args(["delete", "--filter", "~d hidden.example"])
        with contextlib.redirect_stdout(io.StringIO()):
            flows.cmd_delete(self.client, args)
        self.assertEqual(
            [f["request"]["host"] for f in self.client.metadata()], ["visible.example"]
        )
        self.assertEqual(self.client.options()["view_filter"]["value"], "~d visible.example")

    def test_zstd_content_view_download_and_response_reason_edit(self):
        flow = self.client.parsed_flows("~d hidden.example")[0]
        flow.response.headers["content-encoding"] = "zstd"
        flow.response.raw_content = ZSTD_FRAMES
        flow.response.headers["content-length"] = str(len(ZSTD_FRAMES))
        data = io.BytesIO()
        FlowWriter(data).add(flow)
        self.client.request("POST", "/flows/dump", files={"file": ("zstd.mitm", data.getvalue())})
        self.assertEqual(self.client.content(flow.id, "response", raw=True), ZSTD_BODY)
        view = self.client.content(flow.id, "response")
        self.assertIn("workbench-zstd-fixture", view["text"])
        self.client.update_flow(flow.id, {"response": {"reason": "Fixture reason"}})
        updated = self.client.parsed_flows()[0]
        self.assertEqual(updated.response.reason, "Fixture reason")
        self.assertEqual(updated.response.content, ZSTD_BODY)


if __name__ == "__main__":
    unittest.main()
