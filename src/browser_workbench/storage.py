"""Project data bindings and per-execution-host shared runtime caches."""

import json
from pathlib import Path

from .config import WorkbenchError
from .storage_host import ignore_sessions, private_directory


def host_call(ex, request):
    result = ex.run(
        ["python3", "-c", Path(__file__).with_name("storage_host.py").read_text()],
        input=json.dumps(request).encode(),
    )
    return json.loads(result.stdout)


def runtime_architecture(host):
    arch = {"x86_64": "amd64", "aarch64": "arm64"}.get(
        host.get("architecture"), host.get("architecture")
    )
    if arch not in {"amd64", "arm64"}:
        raise WorkbenchError("runtime supports linux/amd64 and linux/arm64")
    return arch


def prepare_runtime(ex, host, *, runtime_home=None):
    return host_call(
        ex,
        {
            "action": "runtime",
            "architecture": runtime_architecture(host),
            "runtime_home": ex.target.get("runtime_home") if runtime_home is None else runtime_home,
        },
    )


def prepare(ex, host, session_id, project=None, remote_project=None):
    local_project = Path(project or Path.cwd()).expanduser().resolve()
    if not local_project.is_dir():
        raise WorkbenchError("local project directory must already exist")
    if ex.target["transport"] == "ssh":
        target_project = remote_project or ex.target.get("project_dir")
    else:
        target_project = local_project
    arch = runtime_architecture(host)
    storage = host_call(
        ex,
        {
            "action": "prepare",
            "id": session_id,
            "project": str(target_project) if target_project else None,
            "architecture": arch,
            "runtime_home": ex.target.get("runtime_home"),
        },
    )
    private_directory(private_directory(local_project / "sessions") / session_id)
    ignore_sessions(local_project)
    return str(local_project), storage


def mount(source, destination, *, readonly=False):
    # Docker --mount uses CSV; quote values rather than interpreting commas as options.
    import csv
    import io

    stream = io.StringIO()
    fields = ["type=bind", "source=" + source, "target=" + destination]
    if readonly:
        fields.append("readonly")
    csv.writer(stream, lineterminator="").writerow(fields)
    return stream.getvalue()


def save(store, ex, session):
    store.save_session(session)
    if session.get("storage", {}).get("kind") == "bind" and session["target"]["transport"] == "ssh":
        host_call(
            ex,
            {
                "action": "record",
                "path": session["storage"]["data"] + "/session.json",
                "record": session,
            },
        )
