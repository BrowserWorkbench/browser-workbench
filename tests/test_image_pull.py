"""Race real isolated client processes; no registry login or image mutation."""

import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from browser_workbench import cli, images, sessions
from browser_workbench.config import Store, WorkbenchError
import test_ssh_integration as ssh_fixture


CLIENT = """#!{python}
import json, os, signal, sys, time
from pathlib import Path
root = Path(__file__).parent
config = json.loads((root / "fixture.json").read_text())
args = sys.argv[3:]
if args[:2] == ["context", "inspect"]:
    print(json.dumps([{{"Endpoints": {{"docker": {{"Host": "unix:///fixture.sock"}}}}}}]))
elif args[0] == "info":
    print(json.dumps({{"OSType": "linux", "Architecture": config["architecture"]}}))
elif args[0] == "pull":
    source = "ghcr" if args[-1].startswith("ghcr.io/") else "hub"
    spec = config[source]
    (root / (source + ".pid")).write_text(str(os.getpid()))
    def stop(number, frame):
        (root / (source + ".stopped")).write_text(str(number))
        sys.exit(128 + number)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGHUP, stop)
    print(source + " started", flush=True)
    time.sleep(spec["delay"])
    print(spec.get("error", source + " completed"), flush=True)
    sys.exit(spec.get("code", 0))
elif args[:2] == ["image", "inspect"]:
    spec = config["ghcr" if args[-1].startswith("ghcr.io/") else "hub"]
    print(json.dumps([{{
        "Id": "sha256:" + ("ghcr" if args[-1].startswith("ghcr.io/") else "hub"),
        "Architecture": spec.get("architecture", config["normalized"]),
        "Config": {{"Labels": {{
            "io.browser-workbench.network": "single-port-v2",
            "io.browser-workbench.storage": "project-bind-v1"
        }}}}
    }}]))
elif args[0] == "tag":
    (root / "tagged.json").write_text(json.dumps(args[1:]))
else:
    raise RuntimeError(args)
"""


class PullTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="bw parallel pull ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = self.root / "docker fixture"
        self.client.write_text(CLIENT.format(python=sys.executable))
        self.client.chmod(0o755)
        self.target = {"transport": "local", "docker_bin": str(self.client)}

    def configure(self, ghcr, hub, architecture="aarch64"):
        normalized = "arm64" if architecture == "aarch64" else "amd64"
        (self.root / "fixture.json").write_text(
            json.dumps(
                {
                    "architecture": architecture,
                    "normalized": normalized,
                    "ghcr": ghcr,
                    "hub": hub,
                }
            )
        )

    def pull(self):
        with contextlib.redirect_stderr(io.StringIO()):
            return images.pull_default(self.target)

    def test_either_registry_can_win_and_slow_clients_stop_for_both_architectures(self):
        for architecture, winner in (("aarch64", "hub"), ("x86_64", "ghcr")):
            with self.subTest(architecture=architecture, winner=winner):
                self.configure(
                    {"delay": 0.1 if winner == "ghcr" else 30},
                    {"delay": 0.1 if winner == "hub" else 30},
                    architecture,
                )
                started = time.monotonic()
                result = self.pull()
                self.assertLess(time.monotonic() - started, 10)
                self.assertEqual(result["image"], sessions.IMAGE)
                self.assertEqual(
                    {record["image"] for record in result["sources"]},
                    {f"{registry}/{sessions.IMAGE}" for registry in ("ghcr.io", "docker.io")},
                )
                registry = "ghcr.io" if winner == "ghcr" else "docker.io"
                self.assertTrue(result["source"].startswith(registry + "/"))
                self.assertEqual(
                    result["platform"],
                    "linux/" + ("arm64" if architecture == "aarch64" else "amd64"),
                )
                self.assertEqual(
                    json.loads((self.root / "tagged.json").read_text()),
                    ["sha256:" + winner, sessions.IMAGE],
                )
                loser = "ghcr" if winner == "hub" else "hub"
                pid = int((self.root / (loser + ".pid")).read_text())
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)
                self.assertTrue((self.root / (loser + ".stopped")).is_file())
                self.assertIn("cancelled", [record["status"] for record in result["sources"]])

    def test_failed_registry_does_not_prevent_the_other_from_succeeding(self):
        self.configure({"delay": 0.05, "code": 1, "error": "unauthorized"}, {"delay": 0.25})
        result = self.pull()
        self.assertTrue(result["source"].startswith("docker.io/"))
        failed = next(record for record in result["sources"] if record["status"] == "failed")
        self.assertIn("unauthorized", failed["error"])

    def test_fast_incompatible_image_does_not_cancel_a_valid_source(self):
        self.configure({"delay": 0.05, "architecture": "amd64"}, {"delay": 0.25})
        result = self.pull()
        self.assertEqual(result["image_id"], "sha256:hub")
        self.assertIn("platform differs", result["sources"][0]["error"])

    def test_two_failures_report_both_sources_without_retagging(self):
        self.configure(
            {"delay": 0.05, "code": 1, "error": "ghcr unavailable"},
            {"delay": 0.05, "code": 1, "error": "hub unavailable"},
        )
        with self.assertRaisesRegex(WorkbenchError, "both registries") as failure:
            self.pull()
        self.assertIn("ghcr unavailable", str(failure.exception))
        self.assertIn("hub unavailable", str(failure.exception))
        self.assertFalse((self.root / "tagged.json").exists())

    def test_interruption_stops_only_this_invocations_clients(self):
        self.configure({"delay": 30}, {"delay": 30})
        clients = []
        popen = subprocess.Popen

        def launch(*args, **kwargs):
            process = popen(*args, **kwargs)
            if any("ghcr.io/" in argument or "docker.io/" in argument for argument in args[0]):
                clients.append(process)
            return process

        unrelated = popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            with (
                patch.object(images.subprocess, "Popen", side_effect=launch),
                patch.object(images, "wait", side_effect=KeyboardInterrupt),
            ):
                with self.assertRaises(KeyboardInterrupt):
                    self.pull()
            self.assertEqual(len(clients), 2)
            self.assertTrue(all(process.poll() is not None for process in clients))
            self.assertIsNone(unrelated.poll())
        finally:
            unrelated.terminate()
            unrelated.wait(timeout=5)

    def test_cli_without_image_uses_race_and_explicit_images_remain_explicit(self):
        self.assertIsNone(cli.parser().parse_args(["image", "pull"]).image)
        self.assertEqual(
            cli.parser().parse_args(["image", "pull", "custom/image:fixed"]).image,
            "custom/image:fixed",
        )
        store = Store(self.root / "state")
        store.add_target("fixture", self.target)
        with (
            patch.object(images, "pull_default", return_value={"status": "pulled"}) as pull,
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(cli.main(["--home", str(store.root), "image", "pull"]), 0)
        pull.assert_called_once_with(self.target)
        self.assertEqual(json.loads(output.getvalue())["status"], "pulled")


@unittest.skipUnless(
    os.geteuid() == 0 and shutil.which("sshd") and Path("/run/sshd").exists(),
    "requires isolated loopback sshd",
)
class SSHPullTests(PullTests):
    @classmethod
    def setUpClass(cls):
        ssh_fixture.SSHIntegrationTests.setUpClass()
        # Pull cancellation also works on SSH accounts that disallow PTYs.
        fixture = ssh_fixture.SSHIntegrationTests
        with (fixture.root / "sshd_config").open("a") as config:
            config.write("PermitTTY no\n")
        fixture.process.send_signal(signal.SIGHUP)

    @classmethod
    def tearDownClass(cls):
        ssh_fixture.SSHIntegrationTests.tearDownClass()

    def setUp(self):
        super().setUp()
        self.target.update(ssh_fixture.SSHIntegrationTests.ex.target)

    def test_remote_losing_pull_receives_cancellation_without_a_pty(self):
        self.configure({"delay": 30}, {"delay": 0.3})
        result = self.pull()
        self.assertEqual(result["image_id"], "sha256:hub")
        stopped = self.root / "ghcr.stopped"
        deadline = time.monotonic() + 3
        while not stopped.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(stopped.exists(), "remote Docker client continued after SSH cancellation")
