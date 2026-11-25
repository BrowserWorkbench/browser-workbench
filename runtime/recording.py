"""On-demand desktop recording, owned and stopped by supervisord."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import math
import os
from pathlib import Path
import re
import signal
import struct
import subprocess
import sys
import time
import uuid

ROOT = Path("/data/recordings")
REQUEST = Path("/run/workbench-recording.json")
ACTIVE = {"starting", "recording", "finalizing"}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def validate_id(value):
    if not re.fullmatch(r"rec-[a-f0-9]{16}", value):
        raise ValueError("invalid recording ID")
    return value


def save(record):
    path = ROOT / (validate_id(record["id"]) + ".json")
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n")
    temporary.replace(path)


def supervisor(action):
    result = subprocess.run(
        ["/opt/venv/bin/supervisorctl", "-c", "/etc/supervisor/workbench.conf", action, "recorder"],
        capture_output=True,
        text=True,
        timeout=145,
    )
    if action == "status" and result.stdout.startswith("recorder "):
        return result.stdout.split()[1]
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip() or "recorder control failed")
    return result.stdout


@contextmanager
def control_lock():
    ROOT.mkdir(parents=True, exist_ok=True)
    with (ROOT / ".control.lock").open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def records():
    state = supervisor("status")
    request = json.loads(REQUEST.read_text()) if REQUEST.exists() else {}
    result = []
    for path in ROOT.glob("rec-*.json"):
        item = json.loads(path.read_text())
        if item["status"] in ACTIVE and (
            item["id"] != request.get("id") or state not in {"STARTING", "RUNNING", "STOPPING"}
        ):
            item.update(
                status="interrupted",
                error="Recorder stopped before MP4 finalization; partial file retained",
            )
        result.append(item)
    return sorted(result, key=lambda item: (item["started_at"], item["id"]), reverse=True)


def command(fps, size, partial, duration=None):
    args = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "warning",
        "-n",
        "-f",
        "x11grab",
        "-framerate",
        str(fps),
        "-video_size",
        size,
        "-draw_mouse",
        "1",
        "-i",
        ":0.0",
        "-an",
        "-vf",
        "pad=ceil(iw/2)*2:ceil(ih/2)*2",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "23",
        "-pix_fmt",
        "yuv420p",
        "-r",
        str(fps),
        "-fps_mode",
        "cfr",
        "-movflags",
        "+faststart",
    ]
    if duration is not None:
        args += ["-t", str(duration)]
    return [*args, "-f", "mp4", str(partial)]


def has_faststart(path):
    """Read top-level MP4 boxes without loading the video into memory."""
    size = path.stat().st_size
    moov = False
    with path.open("rb") as stream:
        while stream.tell() + 8 <= size:
            offset = stream.tell()
            length, kind = struct.unpack(">I4s", stream.read(8))
            header = 8
            if length == 1:
                extended = stream.read(8)
                if len(extended) != 8:
                    return False
                length = struct.unpack(">Q", extended)[0]
                header = 16
            elif length == 0:
                length = size - offset
            if length < header or offset + length > size:
                return False
            if kind == b"moov":
                moov = True
            if kind == b"mdat":
                return moov
            stream.seek(offset + length)
    return False


def run():
    record = json.loads(REQUEST.read_text())
    rid = validate_id(record["id"])
    partial = ROOT / (rid + ".partial.mp4")
    final = ROOT / (rid + ".mp4")
    child = None
    stopping = False

    def stop(signum, frame):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        display = subprocess.check_output(
            ["xdpyinfo", "-display", ":0"], env={**os.environ, "LC_ALL": "C"}, timeout=5
        ).decode()
        size = re.search(r"dimensions:\s+(\d+x\d+)", display)
        if not size:
            raise RuntimeError("desktop dimensions are unavailable")
        record["resolution"] = size[1]
        with (ROOT / (rid + ".log")).open("ab") as log:
            child = subprocess.Popen(
                command(record["fps"], size[1], partial, record.get("duration_limit")),
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=log,
            )
        record["status"] = "recording"
        save(record)
        while child.poll() is None:
            if stopping:
                record["status"] = "finalizing"
                save(record)
                try:
                    child.stdin.write(b"q\n")
                    child.stdin.flush()
                except BrokenPipeError:
                    pass
                child.stdin.close()
                child.wait(timeout=115)
                break
            time.sleep(0.1)
        if child.returncode != 0:
            raise RuntimeError(f"FFmpeg exited with code {child.returncode}; see {record['log']}")
        probe = json.loads(
            subprocess.check_output(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_streams",
                    "-show_format",
                    "-of",
                    "json",
                    str(partial),
                ],
                timeout=15,
            )
        )
        video = next(
            (stream for stream in probe["streams"] if stream["codec_type"] == "video"), None
        )
        if (
            not video
            or float(probe["format"].get("duration", 0)) <= 0
            or not has_faststart(partial)
        ):
            raise RuntimeError("recording has no playable video or faststart metadata")
        if final.exists():
            raise RuntimeError("final recording already exists; refusing to replace it")
        partial.rename(final)
        record.update(
            status="completed",
            finished_at=now(),
            bytes=final.stat().st_size,
            duration=float(probe["format"]["duration"]),
            codec=video["codec_name"],
            frame_rate=video["avg_frame_rate"],
        )
        save(record)
    except Exception as exc:
        if child and child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        record.update(status="failed", finished_at=now(), error=str(exc))
        save(record)
        raise
    finally:
        if child and child.stdin:
            child.stdin.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    start = sub.add_parser("start")
    start.add_argument("--fps", type=int, default=5)
    start.add_argument("--duration", type=float)
    for action in ["stop", "status", "list", "run"]:
        sub.add_parser(action)
    info = sub.add_parser("info")
    info.add_argument("recording")
    args = parser.parse_args()
    if args.action == "run":
        return run()
    with control_lock():
        stopped_active = False
        if args.action == "start":
            if not 1 <= args.fps <= 60 or (
                args.duration is not None
                and (not math.isfinite(args.duration) or args.duration <= 0)
            ):
                raise ValueError("FPS must be 1–60 and duration must be positive and finite")
            if supervisor("status") in {"STARTING", "RUNNING", "STOPPING"}:
                raise RuntimeError("a recording is already active; stop it before starting another")
            rid = "rec-" + uuid.uuid4().hex[:16]
            record = {
                "id": rid,
                "status": "starting",
                "started_at": now(),
                "fps": args.fps,
                "duration_limit": args.duration,
                "format": "mp4",
                "faststart": True,
                "audio": False,
                "container_path": str(ROOT / (rid + ".mp4")),
                "partial_path": str(ROOT / (rid + ".partial.mp4")),
                "log": str(ROOT / (rid + ".log")),
            }
            save(record)
            REQUEST.write_text(json.dumps(record))
            supervisor("start")
        elif args.action == "stop":
            if supervisor("status") in {"STARTING", "RUNNING", "STOPPING"}:
                stopped_active = True
                supervisor("stop")
        items = records()
        if args.action == "list":
            result = items
        elif args.action == "info":
            rid = validate_id(args.recording)
            result = next((item for item in items if item["id"] == rid), None)
            if result is None:
                raise ValueError("recording not found")
        else:
            current = json.loads(REQUEST.read_text()).get("id") if REQUEST.exists() else None
            result = next(
                (item for item in items if item["id"] == current),
                items[0] if items else {"status": "idle"},
            )
        if (args.action == "start" or stopped_active) and result.get("status") in {
            "failed",
            "interrupted",
        }:
            raise RuntimeError(result.get("error", "recording did not finalize"))
        print(json.dumps(result))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
