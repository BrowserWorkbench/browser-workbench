import json
import io
from pathlib import Path
import shlex
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from browser_workbench.config import Store, WorkbenchError, validate_target
from browser_workbench.executor import executor
from browser_workbench.images import load
from browser_workbench.cli import ui, connection_links
from browser_workbench import cli


class ControlTests(unittest.TestCase):
    def test_capture_websocket_preserves_mitmweb_prefix(self):
        from browser_workbench.flows import websocket_url

        self.assertEqual(
            websocket_url("https://localhost:7070/mitmweb/?token=secret"),
            "wss://localhost:7070/mitmweb/updates",
        )
        self.assertEqual(websocket_url("http://127.0.0.1:8081"), "ws://127.0.0.1:8081/updates")

    def test_gateway_requires_exactly_one_loopback_binding(self):
        from browser_workbench.sessions import endpoints

        binding = {"HostIp": "127.0.0.1", "HostPort": "32001"}
        self.assertEqual(
            endpoints({"NetworkSettings": {"Ports": {"7070/tcp": [binding]}}}), {"gateway": 32001}
        )
        for ports in [
            {},
            {"7070/tcp": [binding, binding]},
            {"7070/tcp": [binding], "8081/tcp": [binding]},
            {"7070/tcp": [{"HostIp": "0.0.0.0", "HostPort": "32001"}]},
        ]:
            with self.assertRaises(WorkbenchError):
                endpoints({"NetworkSettings": {"Ports": ports}})

    def test_ssh_cdp_discovery_url_matches_forwarded_port(self):
        session = {
            "container": "bw-test",
            "target": {"transport": "ssh", "ssh_alias": "root@192.168.1.1"},
        }
        ex = Mock()
        ex.ssh_args.return_value = ["ssh"]
        ex.docker.return_value.stdout = b'{"vnc":"12345678","mitm":"test-token"}'
        with patch("browser_workbench.cli.sessions.bound", return_value=(session, ex)):
            result = ui(Mock(), "s-test", ports={"gateway": 32001})
        self.assertEqual(result["after_tunnel"]["cdp"], "http://127.0.0.1:32001")
        self.assertIn("127.0.0.1:32001:127.0.0.1:32001", result["run_tunnel_on_user_computer"])
        self.assertEqual(result["run_tunnel_on_user_computer"][-2:], ["--", "root@192.168.1.1"])

    def test_target_switch_does_not_move_existing_session(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory))
            store.add_target("laptop", {"transport": "local"})
            store.add_target("server", {"transport": "ssh", "ssh_alias": "my-server"})
            name, target = store.target(None)
            store.save_session({"id": "s-test", "target_name": name, "target": target})
            config = store.config()
            config["default_target"] = "server"
            from browser_workbench.config import write_json

            write_json(store.root / "config.json", config)
            self.assertEqual(store.target(None)[0], "server")
            self.assertEqual(store.session("s-test")["target"]["transport"], "local")

    def test_remote_arguments_are_one_quoted_command(self):
        args = [
            "docker",
            "exec",
            "test",
            "printf",
            "%s",
            "https://example.com/$(touch /tmp/bad); a b",
        ]
        command = executor({"transport": "ssh", "ssh_alias": "host"}).command(args)
        self.assertEqual(shlex.split(command[-1]), args)
        self.assertEqual(command[-2], "host")

    def test_target_rejects_ssh_options_and_session_traversal(self):
        for alias in ["-oProxyCommand=bad", "host;touch bad", "host\ncommand"]:
            with self.assertRaises(WorkbenchError):
                validate_target({"transport": "ssh", "ssh_alias": alias})
        with self.assertRaises(WorkbenchError):
            Store().session("../../bad")

    def test_docker_path_with_spaces_is_preserved_on_ssh(self):
        ex = executor(
            {
                "transport": "ssh",
                "ssh_alias": "mac",
                "docker_bin": "/Applications/Docker App/bin/docker",
            }
        )
        command = ex.command(ex.docker_args("info"))
        self.assertEqual(
            shlex.split(command[-1]),
            ["/Applications/Docker App/bin/docker", "--context", "default", "info"],
        )

    def test_host_os_is_read_from_the_selected_target(self):
        ex = executor({"transport": "ssh", "ssh_alias": "test-host"})
        replies = [
            b'[{"Endpoints":{"docker":{"Host":"unix:///test.sock"}}}]',
            b'{"OSType":"linux","Architecture":"aarch64"}',
            b"Darwin test-host\n",
        ]
        with patch(
            "browser_workbench.executor.subprocess.run",
            side_effect=[Mock(returncode=0, stdout=reply) for reply in replies],
        ) as run:
            host = ex.inspect_host()
        self.assertEqual((host["os"], host["hostname"]), ("Darwin", "test-host"))
        self.assertEqual(run.call_args.args[0], ex.command(["uname", "-sn"]))

    def test_target_add_preserves_font_policy_and_requires_absolute_paths(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            for name, options in (
                ("default-fonts", []),
                ("custom-fonts", ["--macos-font-dir", "/Shared Fonts"]),
                ("disabled-fonts", ["--no-macos-fonts"]),
            ):
                args = [
                    "--home",
                    directory,
                    "target",
                    "add",
                    name,
                    "--transport",
                    "local",
                    *options,
                ]
                self.assertEqual(cli.main(args), 0)
            targets = Store(Path(directory)).config()["targets"]
            self.assertNotIn("macos_font_dir", targets["default-fonts"])
            self.assertEqual(targets["custom-fonts"]["macos_font_dir"], "/Shared Fonts")
            self.assertIsNone(targets["disabled-fonts"]["macos_font_dir"])
        with self.assertRaises(WorkbenchError):
            validate_target({"transport": "local", "macos_font_dir": "relative/fonts"})

    def test_corrupt_image_never_reaches_docker(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "image.tar"
            archive.write_bytes(b"corrupt")
            Path(str(archive) + ".json").write_text(json.dumps({"sha256": "0" * 64}))
            with patch("browser_workbench.images.executor") as factory:
                with self.assertRaisesRegex(WorkbenchError, "SHA-256"):
                    load({"transport": "local"}, archive)
                factory.assert_not_called()

    def test_one_click_links_encode_credentials_and_use_client_ports(self):
        ex = Mock()
        credentials = {"vnc": "a +&#?%", "mitm": "token+with &?#/%"}
        ex.docker.return_value.stdout = json.dumps(credentials).encode()
        links = connection_links(ex, {"container": "bw-test"}, {"gateway": 34567})
        vnc, mitm = urlsplit(links["novnc"]), urlsplit(links["mitmweb"])
        self.assertEqual((vnc.port, mitm.port), (34567, 34567))
        self.assertEqual(
            parse_qs(vnc.query),
            {"autoconnect": ["1"], "resize": ["scale"], "path": ["/novnc/websockify"]},
        )
        self.assertEqual(parse_qs(vnc.fragment), {"password": [credentials["vnc"]]})
        self.assertNotIn("+", vnc.fragment)  # noVNC decodes fragments with decodeURIComponent.
        self.assertEqual(parse_qs(mitm.query), {"token": [credentials["mitm"]]})
        self.assertEqual(mitm.path, "/mitmweb/")
        home = urlsplit(links["home"])
        self.assertEqual((home.port, home.path, home.query), (34567, "/", ""))
        self.assertEqual(
            parse_qs(home.fragment), {"vnc": [credentials["vnc"]], "mitm": [credentials["mitm"]]}
        )
        ex.docker.assert_called_once_with("exec", "bw-test", "cat", "/data/secrets.json")

    def test_ssh_links_match_local_forward_ports(self):
        session = {
            "id": "s-test",
            "container": "bw-test",
            "target": {"transport": "ssh", "ssh_alias": "root@192.168.1.1"},
        }
        ex = Mock()
        ex.ssh_args.return_value = ["ssh"]
        ex.docker.return_value.stdout = b'{"vnc":"12345678","mitm":"example-token"}'
        with (
            patch("browser_workbench.cli.sessions.bound", return_value=(session, ex)),
            patch("browser_workbench.cli.sessions.owned_container"),
            patch("browser_workbench.cli.sessions.endpoints", return_value={"gateway": 32772}),
        ):
            result = ui(Mock(), "s-test")
        self.assertEqual(urlsplit(result["after_tunnel"]["novnc"]).port, 32772)
        self.assertEqual(urlsplit(result["after_tunnel"]["mitmweb"]).port, 32772)
        self.assertIn("127.0.0.1:32772:127.0.0.1:32772", result["run_tunnel_on_user_computer"])
        self.assertEqual(result["run_tunnel_on_user_computer"].count("-L"), 1)

    def test_tunnel_conflict_changes_all_links_together_and_forwards_once(self):
        session = {
            "id": "s-test",
            "container": "bw-test",
            "target": {"transport": "ssh", "ssh_alias": "host"},
        }
        ex = Mock()
        ex.ssh_args.return_value = ["ssh"]
        ex.docker.return_value.stdout = b'{"vnc":"12345678","mitm":"token"}'
        with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            busy = listener.getsockname()[1]
            with (
                patch("browser_workbench.cli.sessions.bound", return_value=(session, ex)),
                patch("browser_workbench.cli.sessions.owned_container"),
                patch("browser_workbench.cli.sessions.endpoints", return_value={"gateway": 32001}),
                patch("browser_workbench.cli.subprocess.call", return_value=0) as ssh,
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                self.assertEqual(
                    cli.main(
                        ["--home", directory, "session", "tunnel", "s-test", "--port", str(busy)]
                    ),
                    0,
                )
            links = json.loads(output.getvalue())
            ports = {urlsplit(links[key]).port for key in ["home", "novnc", "mitmweb", "cdp"]}
            self.assertEqual(len(ports), 1)
            self.assertNotIn(busy, ports)
            command = ssh.call_args.args[0]
            self.assertEqual(command.count("-L"), 1)
            selected = ports.pop()
            self.assertIn(f"127.0.0.1:{selected}:127.0.0.1:32001", command)
            self.assertEqual(links["local_port"], selected)
            self.assertEqual(links["remote_port"], 32001)
            saved = Store(Path(directory)).session("s-test")
            self.assertEqual(saved["tunnel_port"], selected)
            self.assertNotIn("token", json.dumps(saved))
            with patch("browser_workbench.cli.sessions.bound", return_value=(saved, ex)):
                refreshed = ui(Mock(), "s-test", ports={"gateway": 32001})
            self.assertEqual(urlsplit(refreshed["after_tunnel"]["home"]).port, selected)
            self.assertIn(
                f"127.0.0.1:{selected}:127.0.0.1:32001", refreshed["run_tunnel_on_user_computer"]
            )

    def test_tunnel_prefers_server_port_even_after_an_earlier_local_override(self):
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        session = {
            "id": "s-test",
            "container": "bw-test",
            "tunnel_port": 7070,
            "target": {"transport": "ssh", "ssh_alias": "host"},
        }
        ex = Mock()
        ex.ssh_args.return_value = ["ssh"]
        ex.docker.return_value.stdout = b'{"vnc":"12345678","mitm":"synthetic-token"}'
        with tempfile.TemporaryDirectory() as directory:
            with (
                patch("browser_workbench.cli.sessions.bound", return_value=(session, ex)),
                patch("browser_workbench.cli.sessions.owned_container"),
                patch("browser_workbench.cli.sessions.endpoints", return_value={"gateway": port}),
                patch("browser_workbench.cli.subprocess.call", return_value=0) as ssh,
                patch("sys.stdout", new_callable=io.StringIO) as output,
            ):
                self.assertEqual(cli.main(["--home", directory, "session", "tunnel", "s-test"]), 0)
            links = json.loads(output.getvalue())
            self.assertEqual(links["local_port"], links["remote_port"])
            self.assertEqual(links["local_port"], port)
            self.assertIn(f"127.0.0.1:{port}:127.0.0.1:{port}", ssh.call_args.args[0])
            self.assertEqual(Store(Path(directory)).session("s-test")["tunnel_port"], port)


if __name__ == "__main__":
    unittest.main()
