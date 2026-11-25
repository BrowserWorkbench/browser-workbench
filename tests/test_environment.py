"""Environment reports must not confuse runtime readiness with client access."""

import copy
import io
import json
from pathlib import Path
import subprocess
import tempfile
from types import ModuleType
import unittest
from unittest.mock import Mock, patch
from urllib.parse import urlsplit

from browser_workbench import cli, environment, environment_probe, rpc_client, sessions
from browser_workbench.config import Store, WorkbenchError


class EnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        self.session = {
            "id": "s-card",
            "container": "workbench_260914_1530_32882",
            "container_id": "container-id",
            "target_name": "server",
            "target": {"transport": "local"},
            "host": {
                "hostname": "execution-server",
                "docker_id": "daemon",
                "architecture": "aarch64",
            },
            "image": "browser-workbench:0.3.0",
            "volume": "bw-s-card-data",
            "created_at": 1789371000,
            "status": "running",
            "ports": {"gateway": 1},
        }
        self.store.save_session(self.session)
        self.data = {
            "Id": "container-id",
            "Name": "/" + self.session["container"],
            "Image": "sha256:immutable",
            "Config": {"Labels": {sessions.LABEL: "s-card"}},
            "Created": "2026-09-14T07:30:00Z",
            "State": {"Running": True, "Status": "running"},
            "Mounts": [
                {"Type": "volume", "Name": "bw-s-card-data", "Destination": "/data", "RW": True}
            ],
            "NetworkSettings": {
                "Ports": {
                    key: [{"HostIp": "127.0.0.1", "HostPort": str(port)}]
                    for key, port in [("7070/tcp", 32882)]
                }
            },
        }
        self.probe = {
            "services": {"novnc": "ready", "mitmweb": "ready", "cdp": "waiting"},
            "browser": {
                "engine": None,
                "status": "not_started",
                "available": ["chromium", "cloakbrowser"],
            },
        }
        self.ex = Mock()
        self.ex.ssh_args.return_value = ["ssh", "-F", "/a path/config"]
        self.ex.docker.side_effect = self.docker
        self.probe_error = False

    def docker(self, *args, **kwargs):
        if args[0] == "inspect":
            value = [self.data]
        elif args[:2] == ("image", "inspect"):
            self.assertEqual(args[2], "sha256:immutable")
            value = [{"Os": "linux", "Architecture": "amd64"}]
        elif args[:2] == ("exec", "-i"):
            if self.probe_error:
                raise WorkbenchError("probe unavailable")
            self.assertIn(b"def probe()", kwargs["input"])
            value = self.probe
        else:
            self.assertEqual(args, ("exec", self.session["container"], "cat", "/data/secrets.json"))
            value = {"vnc": "a &+#%", "mitm": "test-token"}
        return subprocess.CompletedProcess(args, 0, json.dumps(value).encode(), b"")

    def collect(self, event="info"):
        with patch(
            "browser_workbench.environment.sessions.bound",
            return_value=(copy.deepcopy(self.session), self.ex),
        ):
            return environment.collect(self.store, "s-card", event)

    def test_actual_mapping_and_image_are_used_not_saved_ports_or_host_architecture(self):
        result = self.collect("start")
        report = result["environment"]
        self.assertEqual(report["image"]["platform"], "linux/amd64")
        self.assertEqual(report["access"]["ports"]["gateway"], 32882)
        self.assertEqual(result["ports"]["gateway"], 32882)
        self.assertEqual(urlsplit(result["ui"]["novnc"]).port, 32882)
        self.assertIn(result["ui"]["novnc"], result["markdown"])
        self.assertIn(result["ui"]["home"], result["markdown"])
        self.assertNotIn("`http://127.0.0.1:32882`", result["markdown"])
        self.assertEqual(report["browser"]["status"], "not_started")
        self.assertEqual(report["access"]["status"], "host_local")
        self.assertNotIn("运行位置：你的电脑", result["markdown"])
        self.assertTrue(report["storage"]["mount_verified"])
        saved = (self.store.root / "sessions/s-card.json").read_text()
        self.assertNotIn("test-token", saved)
        self.assertNotIn('"markdown"', saved)

    def test_http_client_inventory_and_storage_are_in_the_environment_card(self):
        self.probe["http_client"] = {"status": "installed", "version": "0.17.0"}
        self.probe["http_go_client"] = {"status": "installed", "version": "1.0.10b1"}
        result = self.collect()
        self.assertEqual(result["environment"]["http_client"]["version"], "0.17.0")
        self.assertIn("curl_cffi", result["markdown"])
        self.assertIn("requests-go", result["markdown"])
        self.assertEqual(result["environment"]["http_go_client"]["version"], "1.0.10b1")
        self.assertIn("/data/http", result["markdown"])
        self.data["State"].update(Running=False, Status="exited")
        self.assertEqual(self.collect()["environment"]["http_client"]["status"], "unknown")
        self.assertEqual(self.collect()["environment"]["http_go_client"]["status"], "unknown")

    def test_ssh_urls_are_conditional_and_match_the_manual_tunnel(self):
        self.session["target"] = {"transport": "ssh", "ssh_alias": "my-server"}
        result = self.collect()
        report = result["environment"]
        self.assertEqual(report["access"]["status"], "tunnel_unconfirmed")
        self.assertEqual(urlsplit(report["access"]["links"]["novnc"]).port, 32882)
        self.assertEqual(report["access"]["local_port"], 32882)
        self.assertIn("127.0.0.1:32882:127.0.0.1:32882", report["access"]["tunnel_command"])
        self.assertIn("'/a path/config'", result["markdown"])
        self.assertIn(result["ui"]["after_tunnel"]["novnc"], result["markdown"])
        self.assertIn(result["ui"]["after_tunnel"]["home"], result["markdown"])

    def test_ssh_card_keeps_the_last_local_tunnel_port_and_actual_server_mapping(self):
        self.session["target"] = {"transport": "ssh", "ssh_alias": "my-server"}
        self.session["tunnel_port"] = 42117
        result = self.collect()
        report = result["environment"]
        self.assertEqual(report["access"]["local_port"], 42117)
        self.assertEqual(report["access"]["ports"]["gateway"], 32882)
        for key in ("home", "novnc", "mitmweb", "cdp"):
            self.assertEqual(urlsplit(report["access"]["links"][key]).port, 42117)
        self.assertIn("127.0.0.1:42117:127.0.0.1:32882", report["access"]["tunnel_command"])
        self.assertIn("本机 42117 → 服务器 127.0.0.1:32882 → 容器 7070", result["markdown"])
        self.assertEqual(report["access"]["status"], "tunnel_unconfirmed")

    def test_cdp_requires_both_readiness_and_published_port(self):
        self.probe["browser"].update(status="ready", engine="cloakbrowser")
        self.probe["services"]["cdp"] = "ready"
        result = self.collect()
        self.assertIn("`http://127.0.0.1:32882`", result["markdown"])
        del self.data["NetworkSettings"]["Ports"]["7070/tcp"]
        result = self.collect()
        self.assertEqual(result["environment"]["access"]["status"], "unconfirmed")
        self.assertEqual(result["environment"]["browser"]["status"], "ready")
        self.assertNotIn("`http://127.0.0.1:32882`", result["markdown"])

    def test_stopped_session_never_reads_secrets_or_advertises_stale_links(self):
        self.data["State"].update(Running=False, Status="exited")
        result = self.collect()
        self.assertEqual(result["ui"], {})
        self.assertEqual(result["environment"]["services"]["novnc"], "stopped")
        self.assertNotIn("http://", result["markdown"])
        self.assertFalse(any(c.args[0] == "exec" for c in self.ex.docker.call_args_list))

    def test_probe_failure_does_not_claim_healthy_or_hide_successful_creation(self):
        self.probe_error = True
        result = self.collect("start")
        self.assertEqual(result["environment"]["event"], "start")
        self.assertEqual(result["environment"]["services"]["novnc"], "unknown")
        self.assertNotIn("test-token", result["markdown"])
        self.assertTrue(result["environment"]["notes"])

    def test_identity_check_failure_uses_unconfirmed_snapshot_without_other_docker_calls(self):
        with patch(
            "browser_workbench.environment.sessions.bound",
            side_effect=WorkbenchError("identity changed"),
        ):
            result = environment.describe(self.store, self.session, "start")
        self.assertEqual(result["ui"], {})
        self.assertEqual(result["environment"]["container_status"], "unknown")
        self.ex.docker.assert_not_called()

    def test_mount_mismatch_does_not_claim_verified_persistence(self):
        self.data["Mounts"][0]["Name"] = "different-volume"
        self.assertFalse(self.collect()["environment"]["storage"]["mount_verified"])

    def test_project_paths_and_uninstalled_browser_are_reported_truthfully(self):
        self.session["project"] = "/local/project"
        self.session["storage"] = {
            "kind": "bind",
            "project": "/remote/project",
            "data": "/remote/project/sessions/s-card",
            "cloakbrowser_cache": "/home/user/.BrowserWorkbench/runtimes/cloakbrowser/linux-amd64",
        }
        self.data["Mounts"] = [
            {
                "Type": "bind",
                "Source": self.session["storage"]["data"],
                "Destination": "/data",
                "RW": True,
            }
        ]
        self.probe["browser"].update(
            available=["chromium"], cloakbrowser={"status": "not_installed", "source": "official"}
        )
        result = self.collect()
        self.assertTrue(result["environment"]["storage"]["mount_verified"])
        self.assertFalse(result["environment"]["storage"]["cache_mount_verified"])
        self.assertNotIn("cloakbrowser", result["environment"]["browser"]["available"])
        self.assertIn("/remote/project/sessions/s-card", result["markdown"])
        self.assertIn("/local/project", result["markdown"])
        self.assertIn("首次选择时从官方安装", result["markdown"])

    def test_same_daemon_with_renamed_host_reports_current_hostname(self):
        self.ex.inspect_host.return_value = {"docker_id": "daemon", "hostname": "renamed-host"}
        with patch("browser_workbench.sessions.executor", return_value=self.ex):
            result = environment.collect(self.store, "s-card")
        self.assertEqual(result["environment"]["hostname"], "renamed-host")

    def test_ssh_card_reports_default_data_path_without_a_remote_project(self):
        data_path = "/home/remote-user/.BrowserWorkbench/sessions/s-card"
        self.session.update(
            target={"transport": "ssh", "ssh_alias": "my-server"},
            project="/local/project",
            storage={
                "kind": "bind",
                "project": None,
                "data": data_path,
                "cloakbrowser_cache": "/home/remote-user/.BrowserWorkbench/runtimes/cloakbrowser/linux-amd64",
            },
        )
        self.data["Mounts"] = [
            {"Type": "bind", "Source": data_path, "Destination": "/data", "RW": True}
        ]
        result = self.collect("start")
        self.assertTrue(result["environment"]["storage"]["mount_verified"])
        self.assertIn(f"`{data_path}`", result["markdown"])
        self.assertIn("未指定，使用默认会话目录", result["markdown"])

    def test_cli_keeps_json_and_adds_card_for_each_lifecycle_command(self):
        for action in ["start", "resume", "recreate"]:
            result = self.collect(action)
            args = ["--home", str(self.store.root), "session", action] + (
                [] if action == "start" else ["s-card"]
            )
            for fmt in ["json", "markdown"]:
                with (
                    patch("browser_workbench.cli.sessions." + action, return_value=self.session),
                    patch("browser_workbench.cli.environment.describe", return_value=result),
                    patch("sys.stdout", new_callable=io.StringIO) as output,
                ):
                    self.assertEqual(cli.main([*args, "--format", fmt]), 0)
                if fmt == "json":
                    payload = json.loads(output.getvalue())
                    self.assertEqual(payload["id"], "s-card")
                    self.assertEqual(payload["ui"], result["ui"])
                else:
                    self.assertEqual(output.getvalue(), result["markdown"])

    def test_failed_create_returns_identity_and_nonzero_exit_without_ready_urls(self):
        with (
            patch(
                "browser_workbench.cli.sessions.start",
                side_effect=sessions.SessionOperationError("startup denied", self.session),
            ),
            patch("sys.stdout", new_callable=io.StringIO) as output,
            patch("sys.stderr", new_callable=io.StringIO),
        ):
            self.assertEqual(cli.main(["--home", str(self.store.root), "session", "start"]), 2)
        result = json.loads(output.getvalue())
        self.assertEqual(result["id"], "s-card")
        self.assertEqual(result["environment"]["error"], "startup denied")
        self.assertEqual(result["ui"], {})
        self.assertNotIn("http://", result["markdown"])

    def test_probe_distinguishes_running_without_cdp_from_a_reused_launcher_pid(self):
        root = Path(self.temp.name) / "container"
        files = {
            "proc/net/tcp": "header\n0: 00000000:170C 00000000:0000 0A\n1: 00000000:1F90 00000000:0000 0A\n2: 00000000:17C0 00000000:0000 0A\n",
            "proc/net/tcp6": "header\n",
            "tmp/.X11-unix/X0": "",
            "usr/bin/chromium": "",
            "data/ca/mitmproxy-ca-cert.pem": "cert",
            "data/secrets.json": '{"mitm":"fixture"}',
            "data/browser.pid": "42",
            "proc/42/cmdline": "python3\0/opt/workbench/open-browser\0chromium\0about:blank\0",
            "proc/42/task/42/children": "43",
            "proc/43/cmdline": "chromium\0",
        }
        for name, content in files.items():
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)

        def mapped_path(name):
            return root / str(name).lstrip("/")

        def http(port, path, *args, **kwargs):
            return {(7070, "/novnc/vnc.html"): True, (7070, "/mitmweb/state.json"): {}}.get(
                (port, path)
            )

        with (
            patch("browser_workbench.environment_probe.Path", side_effect=mapped_path),
            patch("browser_workbench.environment_probe.http", side_effect=http),
        ):
            result = environment_probe.probe()
            self.assertEqual(result["browser"]["status"], "running")
            self.assertEqual(result["browser"]["engine"], "chromium")
            self.assertEqual(result["services"]["cdp"], "unavailable")
            (root / "proc/42/cmdline").write_text("unrelated-process\0")
            result = environment_probe.probe()
            self.assertEqual(result["browser"]["status"], "not_started")
            self.assertIsNone(result["browser"]["engine"])
            self.assertEqual(result["services"]["cdp"], "waiting")

    def test_rpc_probe_uses_shared_version_and_supports_containers_without_helper(self):
        root = Path(self.temp.name) / "container"
        for name, content in {
            "proc/net/tcp": "header\n0: 00000000:2F30 00000000:0000 0A\n",
            "proc/net/tcp6": "header\n",
            "opt/jsrpc/jsrpc": "binary",
            "data/rpc/access.json": '{"token":"fixture"}',
        }.items():
            file = root / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content)

        with (
            patch(
                "browser_workbench.environment_probe.Path",
                side_effect=lambda name: root / str(name).lstrip("/"),
            ),
            patch("browser_workbench.environment_probe.http", return_value=None) as http,
            patch("browser_workbench.cloak_runtime.status", return_value={"status": "unknown"}),
        ):
            for version in ("2.006", None):
                with patch.object(rpc_client, "jsrpc_version", return_value=version):
                    status = environment_probe.probe()["rpc"]
                self.assertEqual(status["version"], version)
                self.assertEqual(status["service"], "partial")
            with patch.dict(
                "sys.modules", {"browser_workbench.rpc_client": ModuleType("old_rpc_client")}
            ):
                status = environment_probe.probe()["rpc"]
                self.assertIsNone(status["version"])
                self.assertEqual(status["service"], "partial")
                # A running older bridge still supplies its own observed status.
                (root / "proc/net/tcp").write_text("header\n0: 00000000:2F31 00000000:0000 0A\n")
                http.return_value = {"service": "running", "version": "old-observed"}
                self.assertEqual(environment_probe.probe()["rpc"]["version"], "old-observed")


if __name__ == "__main__":
    unittest.main()
