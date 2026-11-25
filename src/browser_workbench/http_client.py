"""Run an HTTP probe on the session's recorded local or SSH execution target."""

import json

from . import sessions
from .config import WorkbenchError
from .http_probe import BACKENDS, MAX_SPEC


def control(store, session_id, action, spec_path=None, backend=None):
    payload = {"action": action}
    if backend is not None:
        if backend not in BACKENDS:
            raise WorkbenchError("unsupported HTTP backend")
        payload["backend"] = backend
    if action == "request":
        with spec_path.open("rb") as stream:
            data = stream.read(MAX_SPEC + 1)
        if len(data) > MAX_SPEC:
            raise WorkbenchError("request specification exceeds 8 MiB")
        payload["spec"] = json.loads(data)
    session, ex = sessions.bound(store, session_id)
    if not sessions.owned_container(ex, session)["State"]["Running"]:
        raise WorkbenchError("resume this session before using HTTP probes")
    result = ex.docker(
        "exec",
        "-i",
        session["container"],
        "/opt/venv/bin/python",
        "-m",
        "browser_workbench.http_probe",
        "control",
        input=json.dumps(payload, ensure_ascii=False).encode(),
        timeout=150,
        check=False,
    )
    try:
        report = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise WorkbenchError(
            "HTTP helper unavailable; rebuild the image with the selected HTTP backend"
        ) from None
    if not isinstance(report, dict):
        raise WorkbenchError("invalid HTTP helper response")
    selected = payload.get("backend")
    if selected is None and isinstance(payload.get("spec"), dict):
        selected = payload["spec"].get("backend")
    if selected == "requests-go" and report.get("ok") and report.get("backend") != selected:
        raise WorkbenchError(
            "this image cannot select requests-go; rebuild it before using that backend"
        )
    return {"session": session_id, "hostname": session["host"].get("hostname"), **report}
