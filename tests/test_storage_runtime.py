import io
import json
import os
from pathlib import Path
import tarfile
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

from browser_workbench import cloak_runtime, storage, storage_host
from browser_workbench.config import Store, WorkbenchError
from browser_workbench.executor import executor
from browser_workbench.image_audit import audit_archive


class StorageTests(unittest.TestCase):
    def ssh_executor(self, remote_home, **options):
        def run(_argv, *, input):
            request = json.loads(input)
            handlers = {"prepare": storage_host.prepare, "record": storage_host.write_record}
            original_umask = os.umask(0o077)
            try:
                with patch.object(Path, "home", return_value=remote_home):
                    result = handlers[request["action"]](request)
            finally:
                os.umask(original_umask)
            return Mock(stdout=json.dumps(result).encode())

        ex = Mock(target={"transport": "ssh", **options})
        ex.run.side_effect = run
        return ex

    def test_project_data_is_isolated_and_runtime_cache_shared(self):
        with tempfile.TemporaryDirectory(prefix="project with spaces,") as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            ex = executor({"transport": "local", "runtime_home": str(root / "shared")})
            host = {"architecture": "aarch64"}
            p1, a = storage.prepare(ex, host, "s-one", project)
            _, b = storage.prepare(ex, host, "s-two", project)
            self.assertNotEqual(a["data"], b["data"])
            self.assertEqual(a["cloakbrowser_cache"], b["cloakbrowser_cache"])
            self.assertEqual(Path(a["data"]), project / "sessions/s-one")
            self.assertTrue(a["cloakbrowser_cache"].endswith("linux-arm64"))
            self.assertEqual((project / ".gitignore").read_text(), "/sessions/\n")
            record = {"id": "s-one", "project": p1, "storage": a}
            store = Store(root / "control")
            store.save_session(record)
            with patch("pathlib.Path.cwd", return_value=root):
                self.assertEqual(store.session("s-one"), record)
            self.assertEqual(
                json.loads((project / "sessions/s-one/session.json").read_text()), record
            )
            # Docker mount syntax must round-trip commas/spaces as one source value.
            import csv

            fields = next(csv.reader([storage.mount(a["data"], "/data")]))
            self.assertIn("source=" + a["data"], fields)

    def test_ssh_default_uses_remote_user_data_directory_separate_from_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            local = root / "local"
            remote_home = root / "remote-home"
            local.mkdir()
            remote_home.mkdir()
            cache_root = remote_home / "custom-cache"
            ex = self.ssh_executor(remote_home, runtime_home=str(cache_root))

            project, layout = storage.prepare(ex, {"architecture": "amd64"}, "s-test", local)
            remote_data = remote_home / ".BrowserWorkbench/sessions/s-test"
            self.assertIsNone(layout["project"])
            self.assertEqual(Path(layout["data"]), remote_data)
            self.assertEqual(
                Path(layout["cloakbrowser_cache"]), cache_root / "runtimes/cloakbrowser/linux-amd64"
            )
            self.assertTrue((remote_data / "ca").is_dir())
            self.assertFalse((remote_home / ".BrowserWorkbench/.gitignore").exists())

            record = {"id": "s-test", "project": project, "storage": layout, "target": ex.target}
            store = Store(root / "control")
            storage.save(store, ex, record)
            self.assertEqual(json.loads((remote_data / "session.json").read_text()), record)
            self.assertEqual(
                json.loads((local / "sessions/s-test/session.json").read_text()), record
            )
            self.assertEqual(store.session("s-test"), record)

    def test_ssh_session_project_overrides_saved_target_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            local = root / "local"
            local.mkdir()
            saved = root / "saved-project"
            explicit = root / "explicit-project"
            ex = self.ssh_executor(
                root / "remote-home", project_dir=str(saved), runtime_home=str(root / "cache")
            )
            host = {"architecture": "amd64"}

            _, saved_layout = storage.prepare(ex, host, "s-saved", local)
            _, explicit_layout = storage.prepare(ex, host, "s-explicit", local, str(explicit))
            for layout, target, session_id in (
                (saved_layout, saved, "s-saved"),
                (explicit_layout, explicit, "s-explicit"),
            ):
                with self.subTest(project=target):
                    self.assertEqual(Path(layout["project"]), target)
                    self.assertEqual(Path(layout["data"]), target / "sessions" / session_id)
                    self.assertEqual((target / ".gitignore").read_text(), "/sessions/\n")

    def test_symlink_session_directory_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            project.mkdir()
            outside = root / "outside"
            outside.mkdir()
            (project / "sessions").symlink_to(outside)
            ex = executor({"transport": "local", "runtime_home": str(root / "cache")})
            with self.assertRaises(WorkbenchError):
                storage.prepare(ex, {"architecture": "amd64"}, "s-test", project)
            self.assertEqual(list(outside.iterdir()), [])


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        env = patch.dict(
            os.environ,
            {
                "CLOAKBROWSER_CACHE_DIR": str(self.root),
                "CLOAKBROWSER_DOWNLOAD_URL": "",
                "CLOAKBROWSER_SKIP_CHECKSUM": "",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        config = types.ModuleType("cloakbrowser.config")
        config.get_platform_tag = lambda: "linux-arm64"
        config.get_chromium_version = lambda: "1.2.3.4"
        download = types.ModuleType("cloakbrowser.download")

        def fetch():
            binary = Path(os.environ["CLOAKBROWSER_CACHE_DIR"]) / "chromium-1.2.3.4/chrome"
            binary.parent.mkdir()
            binary.write_text("fixture browser")
            binary.chmod(0o700)
            return str(binary)

        self.fetch_impl = fetch
        self.fetch = Mock(side_effect=fetch)
        download.ensure_binary = self.fetch
        modules = patch.dict(
            "sys.modules", {"cloakbrowser.config": config, "cloakbrowser.download": download}
        )
        modules.start()
        self.addCleanup(modules.stop)

    def test_install_needs_mount_then_reuses_verified_completed_directory(self):
        self.assertEqual(cloak_runtime.status()["status"], "not_installed")
        with patch.object(Path, "is_mount", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "mounted"):
                cloak_runtime.install()
        self.fetch.assert_not_called()
        with patch.object(Path, "is_mount", return_value=True):
            first = cloak_runtime.install()
            second = cloak_runtime.install()
        self.assertEqual(first["status"], "ready")
        self.assertFalse(first["reused"])
        self.assertTrue(second["reused"])
        self.fetch.assert_called_once()
        self.assertEqual(list(self.root.glob(".install-*")), [])
        self.assertTrue(Path(second["binary"]).is_file())

    def test_failed_download_is_retryable_and_never_ready(self):
        self.fetch.side_effect = RuntimeError("signature verification failed")
        with patch.object(Path, "is_mount", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "signature"):
                cloak_runtime.install()
        self.assertEqual(cloak_runtime.status()["status"], "failed")
        self.assertEqual(list(self.root.glob(".install-*")), [])
        self.assertFalse((self.root / "chromium-1.2.3.4").exists())
        stale = self.root / ".install-crashed"
        stale.mkdir()
        (stale / "partial-download").write_bytes(b"partial")
        self.fetch.side_effect = self.fetch_impl
        with patch.object(Path, "is_mount", return_value=True):
            self.assertEqual(cloak_runtime.install()["status"], "ready")
        self.assertFalse(stale.exists())

    def test_missing_recorded_binary_is_downloaded_again(self):
        with patch.object(Path, "is_mount", return_value=True):
            first = cloak_runtime.install()
            Path(first["binary"]).unlink()
            self.assertEqual(cloak_runtime.status()["status"], "not_installed")
            recovered = cloak_runtime.install()
        self.assertEqual(recovered["status"], "ready")
        self.assertFalse(recovered["reused"])
        self.assertEqual(self.fetch.call_count, 2)
        self.assertTrue(Path(recovered["binary"]).is_file())

    def test_interrupted_install_and_untrusted_paths_are_not_ready(self):
        (self.root / "installation.json").write_text('{"status":"installing"}')
        self.assertEqual(cloak_runtime.status()["status"], "interrupted")
        (self.root / "installation.json").write_text('{"status":"ready","binary":"/bin/sh"}')
        self.assertEqual(cloak_runtime.status()["status"], "not_installed")


class LayerAuditTests(unittest.TestCase):
    def test_deleted_binary_in_earlier_layer_still_blocks_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "image.tar"

            def layer(names):
                output = io.BytesIO()
                with tarfile.open(fileobj=output, mode="w") as tar:
                    for name in names:
                        info = tarfile.TarInfo(name)
                        info.size = 1
                        tar.addfile(info, io.BytesIO(b"x"))
                return output.getvalue()

            with tarfile.open(archive, "w") as tar:
                for name, content in {
                    "manifest.json": json.dumps(
                        [{"Layers": ["a/layer.tar", "b/layer.tar"]}]
                    ).encode(),
                    "a/layer.tar": layer(["root/.cloakbrowser/chromium-1/chrome"]),
                    "b/layer.tar": layer(["root/.wh..cloakbrowser"]),
                }.items():
                    info = tarfile.TarInfo(name)
                    info.size = len(content)
                    tar.addfile(info, io.BytesIO(content))
            with self.assertRaisesRegex(WorkbenchError, "bundled CloakBrowser"):
                audit_archive(archive)
