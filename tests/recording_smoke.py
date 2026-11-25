"""Opt-in desktop recording checks on local Docker and isolated real SSH."""

import asyncio
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import time
import urllib.request

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "src"), str(root / "tests")]
from websockets.asyncio.client import connect
from browser_workbench import environment, recordings, sessions
from browser_workbench.config import Store, WorkbenchError
from browser_workbench.executor import executor
from smoke_cache import runtime_home
from test_ssh_integration import SSHIntegrationTests

spec = importlib.util.spec_from_file_location("recording_runtime", root / "runtime/recording.py")
runtime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runtime)


def check(target, label, report, image=sessions.IMAGE):
    with tempfile.TemporaryDirectory(prefix="bw-recording-") as directory:
        store = Store(Path(directory) / "state")
        target = {
            **target,
            "project_dir": str(Path(directory) / "remote-project"),
            "runtime_home": runtime_home(target, Path(directory) / "runtimes"),
        }
        store.add_target(label, target)
        ex = executor(target)
        try:
            session = sessions.start(store, label, image, project=Path(directory))
            sid = session["id"]
            assert recordings.control(store, sid, "status")["recording"]["status"] == "idle"
            assert (
                environment.collect(store, sid)["environment"]["storage"]["paths"]["桌面录像"]
                == "/data/recordings"
            )
            sessions.browser_open(store, sid, "about:blank", "chromium")
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for _ in range(100):
                try:
                    with opener.open(
                        f"http://127.0.0.1:{session['ports']['gateway']}/json/list", timeout=1
                    ) as response:
                        page = next(item for item in json.load(response) if item["type"] == "page")
                    break
                except (OSError, StopIteration):
                    time.sleep(0.2)
            else:
                raise AssertionError("browser did not start")

            async def prepare_page():
                async with connect(page["webSocketDebuggerUrl"], proxy=None) as socket:
                    expression = "document.body.innerHTML='<h1 style=font-size:70px>Recording test</h1>';setInterval(()=>{document.body.style.background=['#de4952','#408ab7','#53b887'][Math.floor(Date.now()/400)%3]},100)"
                    await socket.send(
                        json.dumps(
                            {
                                "id": 1,
                                "method": "Runtime.evaluate",
                                "params": {"expression": expression},
                            }
                        )
                    )
                    assert "result" in json.loads(await asyncio.wait_for(socket.recv(), 5))

            asyncio.run(prepare_page())
            current = recordings.control(store, sid, "start")["recording"]
            rid = current["id"]
            assert current["fps"] == 5 and current["faststart"] and current["format"] == "mp4"
            try:
                recordings.control(store, sid, "start")
                raise AssertionError("concurrent recorder accepted")
            except WorkbenchError as exc:
                assert "already active" in str(exc)
            try:
                recordings.export(store, sid, rid, Path(directory) / "unfinished.mp4")
                raise AssertionError("unfinished recording exported")
            except WorkbenchError as exc:
                assert "not finalized" in str(exc)
            time.sleep(4)
            completed = recordings.control(store, sid, "stop")["recording"]
            assert completed["status"] == "completed", completed
            assert completed["frame_rate"] == "5/1" and completed["codec"] == "h264", completed
            assert completed["duration"] >= 1
            output = Path(directory) / "desktop.mp4"
            exported = recordings.export(store, sid, rid, output)
            assert runtime.has_faststart(output) and exported["bytes"] == output.stat().st_size
            probe = json.loads(
                ex.docker(
                    "exec",
                    session["container"],
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_streams",
                    "-show_format",
                    "-of",
                    "json",
                    completed["container_path"],
                ).stdout
            )
            assert len(probe["streams"]) == 1
            stream = probe["streams"][0]
            assert (stream["codec_type"], stream["pix_fmt"], stream["avg_frame_rate"]) == (
                "video",
                "yuv420p",
                "5/1",
            )
            assert int(stream["nb_frames"]) >= 5
            decoded = ex.docker(
                "exec",
                session["container"],
                "ffmpeg",
                "-v",
                "error",
                "-i",
                completed["container_path"],
                "-f",
                "framemd5",
                "-",
            ).stdout.decode()
            hashes = {
                line.split(",")[-1].strip()
                for line in decoded.splitlines()
                if not line.startswith("#")
            }
            assert len(hashes) > 1, "video did not capture changing desktop content"
            report["tests"].append(
                label + "_on_demand_5fps_h264_mp4_faststart_animated_desktop_and_verified_export"
            )
            print(report["tests"][-1], flush=True)
            automatic = recordings.control(store, sid, "start", fps=10, duration=2)["recording"]
            for _ in range(100):
                result = recordings.control(store, sid, "status")["recording"]
                if result["status"] == "completed":
                    break
                assert result["status"] not in {"failed", "interrupted"}, result
                time.sleep(0.2)
            else:
                raise AssertionError("automatic duration did not stop recording")
            assert result["id"] == automatic["id"] and result["frame_rate"] == "10/1"
            report["tests"].append(label + "_custom_fps_duration_and_concurrent_start_rejection")
            if target["transport"] == "local":
                for shutdown in ["session_stop", "docker_stop", "recreate"]:
                    before = recordings.control(store, sid, "start")["recording"]
                    time.sleep(2)
                    if shutdown == "session_stop":
                        sessions.stop(store, sid)
                        session = sessions.resume(store, sid)
                    elif shutdown == "docker_stop":
                        ex.docker("stop", session["container"], timeout=190)
                        session = sessions.resume(store, sid)
                    else:
                        session = sessions.recreate(store, sid)
                    result = recordings.control(store, sid, "info", recording=before["id"])[
                        "recording"
                    ]
                    assert result["status"] == "completed", result
                    exported = recordings.export(
                        store, sid, before["id"], Path(directory) / (shutdown + ".mp4")
                    )
                    assert runtime.has_faststart(Path(exported["local_path"]))
                    report["tests"].append(
                        shutdown + "_finalizes_before_desktop_shutdown_and_preserves_video"
                    )
                    print(report["tests"][-1], flush=True)
            report["tests"].append(label + "_idle_after_resume_and_recordings_list_retained")
            assert all(
                item["status"] == "completed"
                for item in recordings.control(store, sid, "list")["recordings"]
            )
        finally:
            for path in (store.root / "sessions").glob("*.json"):
                record = json.loads(path.read_text())
                data = sessions.owned_container(ex, record)
                if data["State"]["Running"]:
                    sessions.stop(store, record["id"])
                ex.docker("rm", record["container_id"])
                if record.get("volume"):
                    ex.docker("volume", "rm", record["volume"])


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--image", default=sessions.IMAGE)
    args = parser.parse_args()
    report = {"tests": []}
    check({"transport": "local"}, "local", report, args.image)
    SSHIntegrationTests.setUpClass()
    try:
        check(SSHIntegrationTests.ex.target, "ssh", report, args.image)
    finally:
        SSHIntegrationTests.tearDownClass()
    ex = executor({"transport": "local"})
    metadata = json.loads(ex.docker("image", "inspect", args.image).stdout)[0]
    report.update(
        status="passed",
        image_id=metadata["Id"],
        platform=metadata["Os"] + "/" + metadata["Architecture"],
    )
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print("Recording checks passed.", flush=True)
