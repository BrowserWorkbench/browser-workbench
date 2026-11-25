"""Record and retrieve desktop video on the session's bound Docker host."""

import json
import os
from pathlib import Path
import re
import socket
import tempfile

from . import images, sessions
from .config import WorkbenchError

RUNTIME = "/opt/workbench/recording.py"


def control(store, session_id, action, *, fps=5, duration=None, recording=None):
    session, ex = sessions.bound(store, session_id)
    data = sessions.owned_container(ex, session)
    if not data["State"]["Running"]:
        raise WorkbenchError("resume the session before controlling or exporting recordings")
    if ex.docker("exec", session["container"], "test", "-f", RUNTIME, check=False).returncode:
        raise WorkbenchError("this image has no recording support; use the current Dockerfile")
    args = [action]
    if action == "start":
        args += ["--fps", str(fps)]
        if duration is not None:
            args += ["--duration", str(duration)]
    if recording is not None:
        args += [recording]
    result = ex.docker("exec", session["container"], "python3", RUNTIME, *args, timeout=155)
    return {
        "session": session_id,
        "hostname": session["host"]["hostname"],
        "recordings" if action == "list" else "recording": json.loads(result.stdout),
    }


def stop_for_shutdown(ex, session):
    # A session without recording support has nothing to finalize.
    if not ex.docker("exec", session["container"], "test", "-f", RUNTIME, check=False).returncode:
        ex.docker("exec", session["container"], "python3", RUNTIME, "stop", timeout=155)


def export(store, session_id, recording_id, output):
    if not re.fullmatch(r"rec-[a-f0-9]{16}", recording_id):
        raise WorkbenchError("invalid recording ID")
    output = Path(output).expanduser().resolve()
    if output.suffix.lower() != ".mp4":
        raise WorkbenchError("recording output must have an .mp4 extension")
    if output.exists():
        raise WorkbenchError("output exists; choose another path")
    info = control(store, session_id, "info", recording=recording_id)["recording"]
    if info["status"] != "completed":
        raise WorkbenchError(
            "recording is not finalized; stop it and check its status before exporting"
        )
    session, ex = sessions.bound(store, session_id)
    sessions.owned_container(ex, session)
    remote = f"/data/recordings/{recording_id}.mp4"
    checksum = (
        ex.docker("exec", session["container"], "sha256sum", remote).stdout.decode().split()[0]
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".recording-", dir=output.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            ex.docker("exec", session["container"], "cat", remote, stdout=stream, timeout=None)
        if images.digest(Path(temporary)) != checksum:
            raise WorkbenchError("recording transfer checksum mismatch")
        # Publish without replacing a destination created concurrently.
        os.link(temporary, output)
    finally:
        os.unlink(temporary)
    return {
        "session": session_id,
        "recording": recording_id,
        "local_path": str(output),
        "local_hostname": socket.gethostname(),
        "runtime_hostname": session["host"]["hostname"],
        "container_path": remote,
        "sha256": checksum,
        "bytes": output.stat().st_size,
    }
