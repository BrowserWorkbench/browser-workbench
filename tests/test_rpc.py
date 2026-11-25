import io
import json
from pathlib import Path
import os
import runpy
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from browser_workbench import cli, rpc, rpc_client
from browser_workbench.config import WorkbenchError


class RpcControlTests(unittest.TestCase):
    def test_ssh_rpc_links_follow_the_shared_or_selected_local_gateway_port(self):
        for selected in (None, 42117):
            with self.subTest(selected=selected):
                session = {"target": {"transport": "ssh"}}
                if selected is not None:
                    session["tunnel_port"] = selected
                ex = Mock()
                with (
                    patch.object(rpc, "control", return_value={"ok": True, "token": "synthetic"}),
                    patch("browser_workbench.rpc.sessions.bound", return_value=(session, ex)),
                    patch("browser_workbench.rpc.sessions.owned_container"),
                    patch(
                        "browser_workbench.rpc.sessions.endpoints", return_value={"gateway": 32882}
                    ),
                ):
                    link = rpc.ui(Mock(), "s-test")
                    endpoint = rpc.endpoint(Mock(), "s-test", "client", "function")
                self.assertEqual(urlsplit(link["url"]).port, selected or 32882)
                self.assertEqual(urlsplit(endpoint["url"]).port, selected or 32882)
                self.assertTrue(link["requires_tunnel"])

    def test_installer_pin_changes_propagate_to_stopped_status(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(rpc_client, "JSRPC", Path(directory)),
            patch.object(rpc_client, "ROOT", Path(directory) / "data"),
            patch.object(rpc_client, "request", side_effect=OSError),
        ):
            (Path(directory) / "jsrpc").touch()
            for version in ("2.001", "2.002"):
                (Path(directory) / "install.py").write_text(f'VERSION = "{version}"\n')
                self.assertEqual(rpc_client.jsrpc_version(), version)
                self.assertEqual(rpc_client.control("status", {})["version"], version)

    def test_unreadable_or_invalid_installer_pin_is_unknown(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(rpc_client, "JSRPC", Path(directory)),
        ):
            pin = Path(directory) / "install.py"
            self.assertIsNone(rpc_client.jsrpc_version())
            for source in ("invalid python!", "", "VERSION = None", 'VERSION = ""'):
                pin.write_text(source)
                self.assertIsNone(rpc_client.jsrpc_version())

    def test_bridge_launcher_passes_pin_and_clears_unknown_version(self):
        launcher = Path(__file__).resolve().parents[1] / "runtime/jsrpc/launch.py"
        for version in ("2.003", None):
            with (
                self.subTest(version=version),
                patch.object(rpc_client, "jsrpc_version", return_value=version),
                patch("sys.argv", [str(launcher), "bridge"]),
                patch("pathlib.Path.is_file", return_value=True),
                patch("pathlib.Path.mkdir"),
                patch("os.umask"),
                patch("os.open", return_value=123),
                patch("os.dup2"),
                patch("os.close"),
                patch("os.execv") as execute,
                patch.dict(os.environ, {"WORKBENCH_JSRPC_VERSION": "stale"}),
            ):
                runpy.run_path(str(launcher))
                self.assertEqual(os.environ["WORKBENCH_JSRPC_VERSION"], version or "")
                self.assertEqual(execute.call_args.args[0], "/usr/local/bin/node")

    def test_control_uses_bound_target_and_stdin_without_changing_browser(self):
        ex = Mock()
        ex.docker.return_value = subprocess.CompletedProcess([], 0, b'{"ok":true,"result":42}', b"")
        session = {"id": "s-test", "container": "owned", "host": {"hostname": "server"}}
        with (
            patch("browser_workbench.rpc.sessions.bound", return_value=(session, ex)),
            patch(
                "browser_workbench.rpc.sessions.owned_container",
                return_value={"State": {"Running": True}},
            ),
        ):
            value = rpc.control(
                Mock(),
                "s-test",
                "call",
                client_id="rpc-one",
                name="value",
                params={"text": "$(test)"},
            )
        self.assertEqual(value["result"], 42)
        self.assertEqual(ex.docker.call_count, 1)
        self.assertEqual(ex.docker.call_args.args[:3], ("exec", "-i", "owned"))
        request = json.loads(ex.docker.call_args.kwargs["input"])
        self.assertEqual(request["params"]["text"], "$(test)")
        self.assertNotIn("$(test)", ex.docker.call_args.args)

    def test_caller_export_is_exclusive_and_contains_no_token(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "caller.py"
            status = {
                "ok": True,
                "clients": [{"client_id": "rpc-one", "state": "ready", "actions": ["value"]}],
            }
            with patch.object(rpc, "control", return_value=status):
                result = rpc.export_caller(Mock(), "s-test", "rpc-one", "value", output)
                self.assertTrue(result["ok"])
                compile(output.read_text(), str(output), "exec")
                self.assertIn('os.environ["BROWSER_WORKBENCH_RPC_TOKEN"]', output.read_text())
                with self.assertRaises(FileExistsError):
                    rpc.export_caller(Mock(), "s-test", "rpc-one", "value", output)
                with self.assertRaises(WorkbenchError):
                    rpc.export_caller(
                        Mock(), "s-test", "rpc-one", "unregistered", Path(directory) / "bad.py"
                    )

    def test_failed_function_returns_nonzero_cli_status(self):
        with (
            patch.object(
                rpc, "control", return_value={"ok": False, "error": {"code": "ActionError"}}
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
        ):
            self.assertEqual(
                cli.main(["rpc", "call", "s-test", "--client", "rpc-one", "--action", "value"]), 2
            )
        self.assertFalse(json.loads(output.getvalue())["ok"])
