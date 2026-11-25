import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest.mock import Mock, patch
import zipfile

from browser_workbench import cli, images, sessions
from browser_workbench.config import WorkbenchError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("workbench_release", ROOT / "scripts/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "source"
        for path in release.paths(ROOT, source=True):
            dest = self.root / path.relative_to(ROOT)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)

    def version_inputs(self):
        return {name: (self.root / name).read_bytes() for name in release.VERSION_FILES}

    def test_set_version_synchronizes_manifests_runtime_and_cli_image_defaults(self):
        original_project = tomllib.loads((self.root / "pyproject.toml").read_text())
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(release.main(["--root", str(self.root), "set-version", "0.6.0rc1"]), 0)
        result = json.loads(output.getvalue())
        self.assertEqual(result["version"], "0.6.0rc1")
        self.assertEqual(set(result["updated"]), set(release.VERSION_FILES))
        self.assertEqual(release.inspect(self.root, tag="v0.6.0rc1")["errors"], [])
        manifest = json.loads((self.root / "plugin.json").read_text())
        self.assertEqual(
            json.loads((self.root / ".codex-plugin/plugin.json").read_text()),
            release.compatibility_manifest(manifest),
        )
        project = tomllib.loads((self.root / "pyproject.toml").read_text())
        original_project["project"]["version"] = "0.6.0rc1"
        self.assertEqual(project, original_project)
        # Import in a fresh process: this test process already imported the real checkout.
        environment = {**os.environ, "PYTHONPATH": str(self.root / "src")}
        command = [
            sys.executable,
            "-c",
            "import json; from browser_workbench import cli, sessions; "
            "print(json.dumps([sessions.IMAGE, "
            "cli.parser().parse_args(['session', 'start']).image, "
            "cli.parser().parse_args(['image', 'build']).image]))",
        ]
        actual = subprocess.run(
            command, cwd=self.root, env=environment, check=True, capture_output=True, text=True
        )
        self.assertEqual(
            json.loads(actual.stdout), ["browserworkbench/browser-workbench:0.6.0rc1"] * 3
        )
        version = subprocess.run(
            [sys.executable, "-c", "from browser_workbench import cli; cli.main(['--version'])"],
            cwd=self.root,
            env=environment,
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(version.stdout.strip(), "browserctl 0.6.0rc1")

    def test_default_image_tag_is_checked_from_the_inspected_source(self):
        path = self.root / "src/browser_workbench/sessions.py"
        path.write_text(path.read_text().replace(sessions.IMAGE, sessions.IMAGE + "-wrong"))
        self.assertTrue(
            any("default IMAGE tag" in item for item in release.inspect(self.root)["errors"])
        )
        self.assertEqual(release.inspect(ROOT)["errors"], [])

    def test_invalid_versions_leave_every_version_input_unchanged(self):
        before = self.version_inputs()
        for version in [
            "../0.6.0",
            "0.6.0\n",
            "01.6.0",
            "0.6.0+local",
            "0.6.0;echo unsafe",
            "0.6.0-rc.1",
            "0.6.0rc01",
            "0.6",
            "1" * 129 + ".0.0",
        ]:
            with self.subTest(version=version):
                with self.assertRaises(ValueError):
                    release.set_version(self.root, version)
                self.assertEqual(self.version_inputs(), before)

    def test_failed_prospective_release_validation_leaves_versions_unchanged(self):
        before = self.version_inputs()
        (self.root / "assets/icon.svg").unlink()
        with self.assertRaisesRegex(ValueError, "icon.svg"):
            release.set_version(self.root, "0.6.0")
        self.assertEqual(self.version_inputs(), before)

    def test_set_version_rejects_private_source_without_partial_updates(self):
        before = self.version_inputs()
        (self.root / "runtime/private.har").write_text("{}")
        with self.assertRaisesRegex(ValueError, "private/generated"):
            release.set_version(self.root, "0.6.0")
        self.assertEqual(self.version_inputs(), before)

    def test_set_version_rejects_symlinked_manifest_before_any_write(self):
        before = self.version_inputs()
        path = self.root / ".codex-plugin/plugin.json"
        outside = Path(self.temp.name) / "outside-manifest.json"
        outside.write_bytes(path.read_bytes())
        path.unlink()
        path.symlink_to(outside)
        with self.assertRaisesRegex(ValueError, "symlink"):
            release.set_version(self.root, "0.6.0")
        self.assertEqual(self.version_inputs(), before)
        self.assertEqual(outside.read_bytes(), before[".codex-plugin/plugin.json"])

    def test_set_version_rejects_symlinked_parent_before_any_write(self):
        before = self.version_inputs()
        path = self.root / ".codex-plugin"
        outside = Path(self.temp.name) / "outside-manifests"
        path.rename(outside)
        path.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, "symlink"):
            release.set_version(self.root, "0.6.0")
        self.assertEqual(self.version_inputs(), before)

    def test_set_version_rolls_back_if_a_destination_write_fails(self):
        before = self.version_inputs()
        real_sync = os.fsync
        calls = 0

        def sync(descriptor):
            nonlocal calls
            calls += 1
            if calls == 3:
                raise OSError("fixture disk write failure")
            return real_sync(descriptor)

        with patch.object(release.os, "fsync", side_effect=sync):
            with self.assertRaisesRegex(OSError, "disk write failure"):
                release.set_version(self.root, "0.6.0")
        self.assertEqual(self.version_inputs(), before)

    def test_source_and_compatibility_manifests_and_resources_validate(self):
        manifest = json.loads((self.root / "plugin.json").read_text())
        old_email = manifest["author"].get("email", "")
        project_file = self.root / "pyproject.toml"
        project_file.write_text(
            project_file.read_text().replace("email = " + json.dumps(old_email), 'email = "a@b.c"')
        )
        manifest["author"]["email"] = "a@b.c"
        (self.root / "plugin.json").write_text(json.dumps(manifest))
        (self.root / ".codex-plugin/plugin.json").write_text(
            json.dumps(release.compatibility_manifest(manifest))
        )
        report = release.inspect(self.root)
        self.assertEqual(report["errors"], [])
        self.assertTrue(any("contact email" in item for item in report["blockers"]))
        with self.assertRaises(ValueError):
            release.package(self.root, Path(self.temp.name) / "public")

    def test_archives_are_reproducible_and_exclude_private_working_files(self):
        for name in [
            "validation/private.json",
            ".venv/secret",
            "skills/js-analysis/scripts/ast/node_modules/private.js",
            ".state/secrets.json",
            "recordings/private.mp4",
            ".git/config",
        ]:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("not for distribution")
        a = release.package(self.root, Path(self.temp.name) / "a", preview=True)
        b = release.package(self.root, Path(self.temp.name) / "b", preview=True)
        self.assertEqual([p.read_bytes() for p in a], [p.read_bytes() for p in b])
        with zipfile.ZipFile(a[0]) as archive:
            names = archive.namelist()
            self.assertIn("browser-workbench/runtime/Caddyfile", names)
            self.assertIn("browser-workbench/LICENSE", names)
            self.assertFalse(
                any(
                    "private" in name or "node_modules" in name or "validation/" in name
                    for name in names
                )
            )
        with tarfile.open(a[1]) as archive:
            self.assertTrue(
                any(name.endswith(".github/workflows/ci.yml") for name in archive.getnames())
            )
        original = a[0].read_bytes()
        with self.assertRaises(ValueError):
            release.package(self.root, a[0].parent, preview=True)
        self.assertEqual(a[0].read_bytes(), original)

    def test_symlink_or_private_file_in_shipped_source_blocks_packaging(self):
        secret = Path(self.temp.name) / "secret"
        secret.write_text("outside input")
        link = self.root / "src/escaped.py"
        link.symlink_to(secret)
        self.assertTrue(release.inspect(self.root)["errors"])
        link.unlink()
        (self.root / "runtime/private.har").write_text("{}")
        with self.assertRaises(ValueError):
            release.package(self.root, Path(self.temp.name) / "out", preview=True)

    def test_mismatched_tag_and_missing_asset_are_errors(self):
        (self.root / "assets/icon.svg").unlink()
        report = release.inspect(self.root, tag="v99.0.0")
        self.assertTrue(any("tag" in error for error in report["errors"]))
        self.assertTrue(any("icon.svg" in error for error in report["errors"]))

    def test_build_context_contains_metadata_but_not_capture_data(self):
        (self.root / "validation").mkdir()
        (self.root / "validation/private.har").write_text("{}")
        names = [p.relative_to(self.root).as_posix() for p in images.context_files(self.root)]
        self.assertIn("LICENSE", names)
        self.assertIn("README.md", names)
        self.assertIn("skills/iv8/scripts/run_iv8.py", names)
        self.assertFalse(any("validation" in name for name in names))
        (self.root / "src/outside.py").symlink_to(Path(self.temp.name) / "outside")
        with self.assertRaises(WorkbenchError):
            images.context_files(self.root)

    def test_build_context_rejects_symlink_parent_of_iv8_helper(self):
        scripts = self.root / "skills/iv8/scripts"
        moved = scripts.with_name("scripts-real")
        scripts.rename(moved)
        scripts.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(WorkbenchError, "symlink"):
            images.context_files(self.root)

    def test_native_runtime_binary_is_not_a_plugin_source_input(self):
        (self.root / "runtime/jsrpc/jsrpc").write_bytes(b"\x7fELFfixture")
        self.assertTrue(
            any("compiled binary" in error for error in release.inspect(self.root)["errors"])
        )

    def test_rpc_credentials_cannot_be_packaged_with_runtime_sources(self):
        (self.root / "runtime/jsrpc/access.json").write_text('{"token":"fixture-not-for-release"}')
        with self.assertRaisesRegex(ValueError, "private/generated"):
            release.package(self.root, Path(self.temp.name) / "out", preview=True)

    def test_default_build_streams_iv8_helper_to_local_and_ssh_targets(self):
        for target in [
            {"transport": "local"},
            {"transport": "ssh", "ssh_alias": "root@192.168.1.1"},
        ]:
            with self.subTest(target=target):
                received = {}

                def run(command, *, stdin):
                    with tarfile.open(fileobj=stdin, mode="r:gz") as archive:
                        received["helper"] = archive.extractfile(
                            "skills/iv8/scripts/run_iv8.py"
                        ).read()
                        received["names"] = archive.getnames()
                    received["command"] = command
                    return subprocess.CompletedProcess(command, 0)

                with (
                    patch("browser_workbench.executor.Executor.inspect_host"),
                    patch("subprocess.run", side_effect=run),
                ):
                    result = images.build(target, self.root, "workbench:test")
                self.assertFalse(result["cloakbrowser_bundled"])
                self.assertTrue(result["iv8_bundled"])
                self.assertNotIn("INSTALL_CLOAKBROWSER", " ".join(received["command"]))
                self.assertEqual(
                    received["helper"], (self.root / "skills/iv8/scripts/run_iv8.py").read_bytes()
                )
                self.assertFalse(any("node_modules" in name for name in received["names"]))


class InstallationTests(unittest.TestCase):
    def test_legacy_browser_never_downloads_into_an_old_container(self):
        ex = Mock()
        ex.docker.return_value = subprocess.CompletedProcess([], 42, b"", b"")
        with (
            patch.object(sessions, "bound", return_value=({"container": "old"}, ex)),
            patch.object(sessions, "owned_container"),
        ):
            with self.assertRaisesRegex(WorkbenchError, "legacy"):
                sessions.browser_open(Mock(), "s-old", "about:blank", "cloakbrowser")
        self.assertEqual(ex.docker.call_count, 1)
        self.assertNotIn("-d", ex.docker.call_args.args)

    def test_cli_build_has_no_binary_bundling_switch(self):
        args = cli.parser().parse_args(["image", "build"])
        self.assertFalse(hasattr(args, "with_cloakbrowser"))
        for option in ["--with-cloakbrowser", "--without-cloakbrowser"]:
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.parser().parse_args(["image", "build", option])

    def test_client_diagnostics_need_no_docker_ssh_or_state(self):
        with tempfile.TemporaryDirectory() as directory:
            state = Path(directory) / "state"
            output = io.StringIO()
            with (
                patch("browser_workbench.diagnostics.shutil.which", return_value=None),
                contextlib.redirect_stdout(output),
            ):
                self.assertEqual(cli.main(["--home", str(state), "doctor", "--client"]), 0)
            result = json.loads(output.getvalue())
            self.assertTrue(result["ok"])
            self.assertFalse(result["capabilities"]["local_docker_cli_present"])
            self.assertFalse(state.exists())

    def test_missing_source_fails_before_connecting_to_target(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("browser_workbench.images.executor") as connect,
        ):
            with self.assertRaisesRegex(WorkbenchError, "needs the plugin source"):
                images.source_root(Path(directory))
            connect.assert_not_called()

    def test_failed_runtime_install_does_not_launch_browser(self):
        ex = Mock()
        ex.docker.side_effect = WorkbenchError("download failed")
        with (
            patch.object(
                sessions,
                "bound",
                return_value=({"container": "test", "storage": {"kind": "bind"}}, ex),
            ),
            patch.object(sessions, "owned_container"),
        ):
            with self.assertRaisesRegex(WorkbenchError, "download failed"):
                sessions.browser_open(Mock(), "s-test", "about:blank", "cloakbrowser")
        self.assertEqual(ex.docker.call_count, 1)
        self.assertNotIn("-d", ex.docker.call_args.args)

    def test_runtime_install_keeps_transport_failure_distinct(self):
        ex = Mock()
        ex.docker.side_effect = WorkbenchError("SSH connection refused")
        with (
            patch.object(
                sessions,
                "bound",
                return_value=({"container": "test", "storage": {"kind": "bind"}}, ex),
            ),
            patch.object(sessions, "owned_container"),
        ):
            with self.assertRaisesRegex(WorkbenchError, "SSH connection refused"):
                sessions.browser_open(Mock(), "s-test", "about:blank", "cloakbrowser")


if __name__ == "__main__":
    unittest.main()
