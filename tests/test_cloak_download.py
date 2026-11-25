"""Disposable downloads preserve host selection, ownership and failure semantics."""

import contextlib
import csv
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

from browser_workbench import cloak_download, storage
from browser_workbench.config import Store, WorkbenchError
from browser_workbench.executor import executor


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.layout = {
            "cloakbrowser_cache": "/target/cache with space,comma",
            "uid": 1234,
            "gid": 5678,
        }
        self.ready = {
            "status": "ready",
            "binary": "/cache/cloakbrowser/chromium-1/chrome",
            "reused": True,
        }
        self.ex = Mock()
        self.ex.docker.return_value = subprocess.CompletedProcess(
            [], 0, json.dumps(self.ready).encode(), b""
        )

    def test_one_shot_uses_target_uid_cache_and_managed_python_without_services(self):
        self.assertEqual(cloak_download.ensure(self.ex, "image:test", {}, self.layout), self.ready)
        self.ex.docker.assert_called_once()
        args = self.ex.docker.call_args.args
        self.assertEqual(args[:2], ("run", "--rm"))
        self.assertEqual(args[args.index("--user") + 1], "1234:5678")
        self.assertEqual(args[args.index("--entrypoint") + 1], "/opt/venv/bin/python")
        fields = next(csv.reader([args[args.index("--mount") + 1]]))
        self.assertIn("source=" + self.layout["cloakbrowser_cache"], fields)
        self.assertIn("target=/cache/cloakbrowser", fields)
        self.assertEqual(
            args[-4:], ("image:test", "-m", "browser_workbench.cloak_runtime", "install")
        )
        self.assertNotIn("-p", args)
        self.assertNotIn("-d", args)
        self.assertIsNone(self.ex.docker.call_args.kwargs["timeout"])
        self.assertTrue(self.ex.docker.call_args.kwargs["stream_stderr"])

    def test_rootless_container_root_maps_to_target_user(self):
        cloak_download.ensure(self.ex, "image:test", {"rootless": True}, self.layout)
        args = self.ex.docker.call_args.args
        self.assertEqual(args[args.index("--user") + 1], "0:0")

    def test_failure_cleans_only_its_owned_downloader_and_keeps_original_error(self):
        for owned in (True, False):
            with self.subTest(owned=owned):
                calls = []

                def docker(*args, **kwargs):
                    calls.append(args)
                    if args[0] == "run":
                        raise WorkbenchError("official download failed")
                    if args[0] == "inspect":
                        label = calls[0][calls[0].index("--label") + 1].split("=", 1)[1]
                        data = {
                            "Id": "owned-id",
                            "Config": {
                                "Labels": {cloak_download.LABEL: label if owned else "someone-else"}
                            },
                        }
                        return subprocess.CompletedProcess(
                            args, 0, json.dumps([data]).encode(), b""
                        )
                    return subprocess.CompletedProcess(args, 0, b"", b"")

                self.ex.docker.side_effect = docker
                with self.assertRaisesRegex(WorkbenchError, "official download failed"):
                    cloak_download.ensure(self.ex, "image:test", {}, self.layout)
                self.assertEqual(any(call[0] == "rm" for call in calls), owned)
                if owned:
                    self.assertEqual(calls[-1], ("rm", "-f", "owned-id"))

    def test_interrupted_download_cleans_container(self):
        self.ex.docker.side_effect = [
            KeyboardInterrupt(),
            subprocess.CompletedProcess([], 1, b"", b""),
        ]
        with self.assertRaises(KeyboardInterrupt):
            cloak_download.ensure(self.ex, "image:test", {}, self.layout)
        self.assertEqual(self.ex.docker.call_args.args[0], "inspect")

    def test_non_ready_result_is_not_reported_as_success(self):
        self.ex.docker.side_effect = [
            subprocess.CompletedProcess([], 0, b'{"status":"failed"}', b""),
            subprocess.CompletedProcess([], 1, b"", b""),
        ]
        with self.assertRaisesRegex(WorkbenchError, "ready browser"):
            cloak_download.ensure(self.ex, "image:test", {}, self.layout)

    def test_container_exit_failure_does_not_accept_a_stale_success_record(self):
        self.ex.docker.side_effect = [
            subprocess.CompletedProcess([], 9, json.dumps(self.ready).encode(), b""),
            subprocess.CompletedProcess([], 1, b"", b""),
        ]
        with self.assertRaisesRegex(WorkbenchError, "container failed \\(9\\)"):
            cloak_download.ensure(self.ex, "image:test", {}, self.layout)

    def test_runtime_prepare_creates_only_architecture_cache_without_project_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for architecture in ("aarch64", "x86_64"):
                ex = executor({"transport": "local", "runtime_home": str(root / "shared")})
                layout = storage.prepare_runtime(ex, {"architecture": architecture})
                arch = "arm64" if architecture == "aarch64" else "amd64"
                cache = root / "shared/runtimes/cloakbrowser" / ("linux-" + arch)
                self.assertEqual(Path(layout["cloakbrowser_cache"]), cache)
                self.assertTrue(cache.is_dir())
                self.assertEqual(cache.stat().st_mode & 0o777, 0o700)
            self.assertFalse(list(root.rglob("sessions")))
            self.assertFalse(list(root.rglob(".gitignore")))
            with self.assertRaisesRegex(WorkbenchError, "amd64 and linux/arm64"):
                storage.prepare_runtime(ex, {"architecture": "unsupported"})

    def test_ssh_prefetch_uses_selected_target_without_requiring_a_project(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(Path(directory))
            target = {"transport": "ssh", "ssh_alias": "fixture-server"}
            store.add_target("remote", target)
            host = {"hostname": "actual-target", "architecture": "x86_64"}
            self.ex.inspect_host.return_value = host
            with (
                patch.object(cloak_download, "executor", return_value=self.ex) as factory,
                patch("browser_workbench.sessions.require_image") as image,
                patch.object(storage, "prepare_runtime", return_value=self.layout),
            ):
                result = cloak_download.download(store, "remote", "image:test")
            factory.assert_called_once_with(target)
            image.assert_called_once_with(self.ex, "image:test", project_storage=True, host=host)
            self.assertEqual(result["host"], "actual-target")
            self.assertEqual(result["platform"], "linux/amd64")
            self.assertEqual(result["cache"], self.layout["cloakbrowser_cache"])
            self.assertFalse((Path(directory) / "sessions").exists())

    def test_entrypoint_propagates_success_failure_and_interruption(self):
        for failure, code in (
            (None, 0),
            (WorkbenchError("fixture failure"), 1),
            (KeyboardInterrupt(), 130),
        ):
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                with (
                    patch.object(
                        cloak_download,
                        "download",
                        return_value={"cloakbrowser": self.ready},
                        side_effect=failure,
                    ),
                    contextlib.redirect_stdout(io.StringIO()) as output,
                    contextlib.redirect_stderr(io.StringIO()) as error,
                ):
                    result = cloak_download.main(
                        ["--home", directory, "--target", "remote", "--image", "image:test"]
                    )
                self.assertEqual(result, code)
                if code == 0:
                    self.assertEqual(
                        json.loads(output.getvalue())["cloakbrowser"]["status"], "ready"
                    )
                else:
                    self.assertEqual(output.getvalue(), "")
                    self.assertTrue(error.getvalue())
