"""Recording ownership, export gates, and MP4 faststart validation."""

import importlib.util
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import Mock, patch

from browser_workbench import cli, recordings, sessions
from browser_workbench.config import WorkbenchError

spec = importlib.util.spec_from_file_location(
    "recording_runtime", Path(__file__).resolve().parents[1] / "runtime/recording.py"
)
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


class RecordingTests(unittest.TestCase):
    def test_mp4_metadata_must_precede_media_even_with_extended_boxes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.mp4"

            def box(kind, payload=b""):
                return struct.pack(">I4s", 8 + len(payload), kind) + payload

            path.write_bytes(box(b"ftyp", b"isom") + box(b"moov") + box(b"mdat", b"data"))
            self.assertTrue(runtime.has_faststart(path))
            path.write_bytes(box(b"ftyp") + box(b"mdat") + box(b"moov"))
            self.assertFalse(runtime.has_faststart(path))
            path.write_bytes(struct.pack(">I4sQ", 1, b"moov", 16) + box(b"mdat"))
            self.assertTrue(runtime.has_faststart(path))
            for content in [
                b"",
                b"broken",
                struct.pack(">I4s", 1, b"moov"),
                struct.pack(">I4s", 99999, b"moov"),
            ]:
                path.write_bytes(content)
                self.assertFalse(runtime.has_faststart(path))

    def test_stale_active_recording_is_interrupted_and_not_exportable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            record = {"id": "rec-" + "1" * 16, "status": "recording", "started_at": "2026-09-24"}
            (root / (record["id"] + ".json")).write_text(json.dumps(record))
            with (
                patch.object(runtime, "ROOT", root),
                patch.object(runtime, "REQUEST", root / "missing"),
                patch.object(runtime, "supervisor", return_value="STOPPED"),
            ):
                self.assertEqual(runtime.records()[0]["status"], "interrupted")

    def test_invalid_recording_id_never_reaches_remote_executor(self):
        for value in ["../../secrets", "rec-../../x", "-x", "x.mp4"]:
            with patch("browser_workbench.recordings.control") as control:
                with self.assertRaises(WorkbenchError):
                    recordings.export(Mock(), "s-test", value, Path("/tmp/out.mp4"))
                control.assert_not_called()

    def test_only_completed_video_can_be_exported(self):
        for status in ["starting", "recording", "finalizing", "failed", "interrupted"]:
            with (
                tempfile.TemporaryDirectory() as directory,
                patch(
                    "browser_workbench.recordings.control",
                    return_value={"recording": {"status": status}},
                ),
                patch("browser_workbench.recordings.sessions.bound") as bound,
            ):
                with self.assertRaisesRegex(WorkbenchError, "not finalized"):
                    recordings.export(
                        Mock(), "s-test", "rec-" + "1" * 16, Path(directory) / "video.mp4"
                    )
                bound.assert_not_called()

    def test_failed_checksum_keeps_destination_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "video.mp4"
            ex = Mock()
            ex.docker.return_value.stdout = b"0" * 64 + b"  file\n"
            session = {"container": "owned", "host": {"hostname": "runtime"}}
            with (
                patch(
                    "browser_workbench.recordings.control",
                    return_value={"recording": {"status": "completed"}},
                ),
                patch("browser_workbench.recordings.sessions.bound", return_value=(session, ex)),
                patch("browser_workbench.recordings.sessions.owned_container"),
            ):
                with self.assertRaisesRegex(WorkbenchError, "checksum"):
                    recordings.export(Mock(), "s-test", "rec-" + "1" * 16, output)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_cli_defaults_to_five_fps_and_no_automatic_deadline(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("browser_workbench.cli.recordings.control", return_value={}) as control,
            patch("sys.stdout", new_callable=io.StringIO),
        ):
            self.assertEqual(cli.main(["--home", directory, "record", "start", "s-test"]), 0)
            self.assertEqual(control.call_args.kwargs, {"fps": 5, "duration": None})

    def test_stop_refuses_container_shutdown_when_finalization_fails(self):
        session = {"container": "owned"}
        ex = Mock()
        with (
            patch("browser_workbench.sessions.bound", return_value=(session, ex)),
            patch(
                "browser_workbench.sessions.owned_container",
                return_value={"State": {"Running": True}},
            ),
            patch(
                "browser_workbench.recordings.stop_for_shutdown",
                side_effect=WorkbenchError("finalization failed"),
            ),
        ):
            with self.assertRaisesRegex(WorkbenchError, "finalization failed"):
                sessions.stop(Mock(), "s-test")
        ex.docker.assert_not_called()

    def test_worker_ids_and_supervised_config_do_not_allow_arbitrary_paths(self):
        self.assertEqual(runtime.validate_id("rec-" + "a" * 16), "rec-" + "a" * 16)
        with self.assertRaises(ValueError):
            runtime.validate_id("../secrets.json")


if __name__ == "__main__":
    unittest.main()
