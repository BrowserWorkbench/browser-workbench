import importlib.util
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

from browser_workbench import distribution as policy, images
from browser_workbench.config import WorkbenchError

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("distribution_release", ROOT / "scripts/release.py")
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


def secret():
    # Synthetic token assembled at runtime, never a literal secret in source.
    return ("ghp_" + "X" * 36).encode()


def fixture(root):
    for path in release.paths(ROOT, source=True):
        target = root / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


class DistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "source"
        fixture(self.root)

    def put(self, name, data=b"synthetic fixture"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return path

    def reject_everywhere(self, name, message=None):
        for source in (False, True):
            with self.assertRaises(policy.DistributionError) as caught:
                release.paths(self.root, source=source)
            self.assertIn(name, str(caught.exception))
            self.assertNotIn(secret().decode(), str(caught.exception))
        with self.assertRaises(WorkbenchError) as caught:
            images.context_files(self.root)
        self.assertIn(name, str(caught.exception))
        if message:
            self.assertIn(message, str(caught.exception))
        for transport in ("local", "ssh"):
            with patch.object(images, "executor") as connect:
                with self.assertRaises(WorkbenchError):
                    images.build({"transport": transport}, self.root, "fixture:blocked")
                connect.assert_not_called()

    def test_private_names_case_and_backups_are_blocked_in_every_route(self):
        for name in [
            "runtime/.env",
            "runtime/.ENV.production",
            "runtime/access.json",
            "runtime/ACCESS.JSON.bak",
            "runtime/secrets.json~",
            "runtime/bindings.json",
            "src/browser_workbench/id_ed25519.backup",
            "runtime/debug.log",
            "runtime/state.sqlite3-wal.db",
            "runtime/capture.HAR.gz",
            "runtime/browser/Login Data",
            "runtime/session.json",
            "runtime/authorization.pem",
            "runtime/dependencies.whl",
            "runtime/Cookies-journal",
            "runtime/storage.sqlite-wal",
        ]:
            with self.subTest(name=name):
                path = self.put(name)
                try:
                    self.reject_everywhere(name)
                finally:
                    path.unlink()

    def test_nested_private_directories_are_blocked(self):
        for name in [
            "runtime/profiles/a/state",
            "runtime/sessions/a/value",
            "src/.SSH/config",
            "runtime/.BrowserWorkbench/config.json",
            "runtime/.docker/config.json",
            "runtime/captures/response.txt",
        ]:
            with self.subTest(name=name):
                path = self.put(name)
                private = path.relative_to(self.root).parts[1]
                try:
                    self.reject_everywhere(str(Path(name).parts[0] + "/" + private))
                finally:
                    shutil.rmtree(self.root / Path(name).parts[0] / private)

    def test_secret_content_cannot_hide_under_a_normal_source_filename(self):
        values = [
            secret(),
            ("github_pat_" + "X" * 60).encode(),
            ("dckr_pat_" + "X" * 30).encode(),
            ("sk-proj-" + "X" * 40).encode(),
            ("AKIA" + "X" * 16).encode(),
            b"-----BEGIN " + b"OPENSSH PRIVATE KEY-----",
            b"-----BEGIN " + b"ENCRYPTED PRIVATE KEY-----",
            b"-----BEGIN " + b"PGP PRIVATE KEY BLOCK-----",
        ]
        path = self.root / "runtime/notes.txt"
        for data in values:
            with self.subTest(kind=data[:6]):
                path.write_bytes(b"prefix\n" + data + b"\n")
                self.reject_everywhere("runtime/notes.txt")
                with self.assertRaises(ValueError) as caught:
                    release.package(self.root, Path(self.temp.name) / "output")
                self.assertNotIn(data.decode(), str(caught.exception))
                self.assertFalse((Path(self.temp.name) / "output").exists())
        path.unlink()

    def test_renamed_database_binary_and_archives_are_rejected(self):
        for data in [
            b"SQLite format 3\x00test",
            b"\x7fELFtest",
            b"MZtest",
            b"PK\x03\x04test",
            b"\x1f\x8btest",
        ]:
            path = self.put("runtime/renamed.txt", data)
            try:
                self.reject_everywhere("runtime/renamed.txt")
            finally:
                path.unlink()

    def test_caches_are_pruned_and_legitimate_runtime_files_survive(self):
        for name in [
            "runtime/node_modules/pkg/value",
            "src/__pycache__/module.pyc",
            "runtime/.venv/cache.txt",
            "runtime/.cache/anything",
        ]:
            self.put(name, secret())
        expected = {
            "runtime/jsrpc/bridge.mjs",
            "runtime/jsrpc/vendor/LICENSE",
            "runtime/site/workbench/icon.svg",
            "src/browser_workbench/config.py",
            "skills/iv8/scripts/run_iv8.py",
            ".dockerignore",
        }
        lists = [release.paths(self.root), images.context_files(self.root)]
        for entries in lists:
            names = {path.relative_to(self.root).as_posix() for path in entries}
            self.assertTrue(expected <= names)
            self.assertFalse(any("node_modules" in name or "__pycache__" in name for name in names))
        stream = io.BytesIO()
        policy.write_image_context(self.root, stream)
        with tarfile.open(fileobj=io.BytesIO(stream.getvalue())) as archive:
            self.assertTrue(expected <= set(archive.getnames()))
            for member in archive:
                self.assertTrue(member.isfile())
                self.assertNotIn(secret(), archive.extractfile(member).read())

    def test_generated_python_lock_is_not_required_or_distributed(self):
        self.assertFalse((self.root / "uv.lock").exists())
        before = (
            release.paths(self.root),
            release.paths(self.root, source=True),
            images.context_files(self.root),
        )
        # A developer's incidental lock must not enter plugins or either build route.
        self.put("uv.lock", secret())
        self.assertEqual(
            before,
            (
                release.paths(self.root),
                release.paths(self.root, source=True),
                images.context_files(self.root),
            ),
        )

    def test_links_and_special_files_are_rejected(self):
        outside = Path(self.temp.name) / "outside"
        outside.write_bytes(b"synthetic")
        path = self.root / "runtime/innocent.txt"
        path.symlink_to(outside)
        self.reject_everywhere("runtime/innocent.txt", "symlink")
        path.unlink()
        os.link(outside, path)
        self.reject_everywhere("runtime/innocent.txt", "hard-linked")
        path.unlink()
        os.mkfifo(path)
        self.reject_everywhere("runtime/innocent.txt", "non-regular")
        path.unlink()

    def test_linked_ancestor_cannot_be_used_when_reading_selected_files(self):
        source = self.root / "runtime/browser"
        moved = self.root / "runtime/browser-real"
        source.rename(moved)
        source.symlink_to(moved, target_is_directory=True)
        with self.assertRaisesRegex(policy.DistributionError, "symlink"):
            policy.read_checked(self.root, source / "cloakbrowser_mitm_capture.py")

    def test_edited_input_is_rechecked_before_a_build_can_connect(self):
        path = self.put("runtime/innocent.txt", b"safe")
        original = policy.image_inputs

        def change_after_selection(root):
            paths = original(root)
            path.write_bytes(secret())
            return paths

        with (
            patch.object(policy, "image_inputs", side_effect=change_after_selection),
            patch.object(images, "executor") as connect,
        ):
            with self.assertRaisesRegex(WorkbenchError, "GitHub token"):
                images.build({"transport": "ssh"}, self.root, "fixture:blocked")
            connect.assert_not_called()

    def test_plugin_serializer_rechecks_bytes_and_publishes_no_partial_package(self):
        path = self.put("runtime/innocent.txt", b"safe")
        original = release.read_checked

        def change_on_archive_read(root, selected):
            if selected == path:
                path.write_bytes(secret())
            return original(root, selected)

        output = Path(self.temp.name) / "output"
        with patch.object(release, "read_checked", side_effect=change_on_archive_read):
            with self.assertRaisesRegex(ValueError, "GitHub token"):
                release.package(self.root, output)
        self.assertFalse(list(output.iterdir()))

    def test_finished_context_is_not_reread_during_local_or_ssh_transmission(self):
        path = self.put("runtime/innocent.txt", b"safe")
        for transport in ("local", "ssh"):
            path.write_bytes(b"safe")
            ex = Mock()
            ex.inspect_host.side_effect = lambda: path.write_bytes(secret())
            ex.docker_args.side_effect = lambda *args: ["docker", *args]
            ex.command.side_effect = lambda argv: (
                argv if transport == "local" else ["ssh", "fixture", *argv]
            )

            def receive(argv, *, stdin):
                with tarfile.open(fileobj=stdin) as archive:
                    self.assertEqual(archive.extractfile("runtime/innocent.txt").read(), b"safe")
                return subprocess.CompletedProcess(argv, 0)

            with (
                patch.object(images, "executor", return_value=ex),
                patch("subprocess.run", side_effect=receive),
            ):
                images.build({"transport": transport}, self.root, "fixture:safe")

    def test_stale_dockerignore_stops_packaging_and_building(self):
        (self.root / ".dockerignore").write_text("**\n!runtime/**\n")
        self.assertTrue(
            any("stale .dockerignore" in error for error in release.inspect(self.root)["errors"])
        )
        with self.assertRaisesRegex(WorkbenchError, "stale .dockerignore"):
            images.context_files(self.root)

    def test_context_command_emits_no_archive_bytes_on_sensitive_input(self):
        self.put("runtime/notes.txt", secret())
        result = subprocess.run(
            [sys.executable, str(ROOT / "scripts/build_context.py"), "--root", str(self.root)],
            capture_output=True,
            timeout=20,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b"")
        self.assertIn(b"runtime/notes.txt", result.stderr)
        self.assertNotIn(secret(), result.stderr)


if __name__ == "__main__":
    unittest.main()
