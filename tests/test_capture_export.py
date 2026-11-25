from argparse import Namespace
from contextlib import redirect_stderr
import hashlib
import io
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from browser_workbench import cli
from browser_workbench.config import WorkbenchError


class CaptureExportTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.prior_snapshot = "/data/exports/prior.mitm"
        self.original = "/data/captures/flows.mitm"
        self.remote_files = {
            self.prior_snapshot: b"another export",
            self.original: b"original capture",
        }
        self.har = b'{"log":{"entries":[]}}'
        self.bad_checksum = False
        self.fail_cleanup = False
        self.executor = Mock()
        self.executor.docker.side_effect = self.docker
        session = {"id": "s-test", "container": "test-container", "container_id": "test-id"}
        self.enterContext(
            patch.object(cli.sessions, "bound", return_value=(session, self.executor))
        )
        self.enterContext(patch.object(cli.sessions, "owned_container"))
        self.enterContext(patch.object(cli.sessions, "capture_command", side_effect=self.save))

    def save(self, store, session_id, command):
        self.snapshot = command[-1]
        self.remote_files[self.snapshot] = b"capture snapshot"
        return CompletedProcess(command, 0)

    def docker(self, action, container, command, *args, **options):
        if command == "mitmdump":
            self.remote_files[args[-1].removeprefix("hardump=")] = self.har
        elif command == "sha256sum":
            body = b"different file" if self.bad_checksum else self.remote_files[args[0]]
            return CompletedProcess(args, 0, hashlib.sha256(body).hexdigest().encode())
        elif command == "cat":
            options["stdout"].write(self.remote_files[args[0]])
        elif command == "rm":
            self.assertEqual(container, "test-id")
            self.assertEqual(args, ("--", self.snapshot))
            self.assertEqual(self.output.read_bytes(), self.har)
            if self.fail_cleanup:
                raise WorkbenchError("permission denied")
            del self.remote_files[self.snapshot]
        else:
            self.fail(f"unexpected Docker command: {command}")
        return CompletedProcess(args, 0)

    def export(self, file_format):
        self.output = self.directory / f"export.{file_format}"
        args = Namespace(session="s-test", output=self.output, format=file_format, filter=None)
        return cli.export_capture(Mock(), args)

    def test_har_export_cleans_only_its_snapshot_after_saving(self):
        result = self.export("har")
        self.assertEqual(result["container_path"], self.snapshot + ".har")
        self.assertEqual(self.output.read_bytes(), self.har)
        self.assertEqual(
            set(self.remote_files), {self.original, self.prior_snapshot, result["container_path"]}
        )
        self.assertEqual(self.remote_files[result["container_path"]], self.har)

    def test_har_checksum_failure_retains_snapshot(self):
        self.bad_checksum = True
        with self.assertRaisesRegex(WorkbenchError, "checksum mismatch"):
            self.export("har")
        self.assertFalse(self.output.exists())
        self.assertIn(self.snapshot, self.remote_files)

    def test_direct_mitm_export_retains_remote_result(self):
        result = self.export("mitm")
        self.assertEqual(result["container_path"], self.snapshot)
        self.assertEqual(self.output.read_bytes(), self.remote_files[self.snapshot])

    def test_cleanup_error_warns_after_successful_export(self):
        self.fail_cleanup = True
        with redirect_stderr(io.StringIO()) as stderr:
            result = self.export("har")
        self.assertEqual(result["local_path"], str(self.output))
        self.assertEqual(self.output.read_bytes(), self.har)
        self.assertIn(self.snapshot, self.remote_files)
        self.assertIn("HAR saved", stderr.getvalue())
        self.assertIn("permission denied", stderr.getvalue())
