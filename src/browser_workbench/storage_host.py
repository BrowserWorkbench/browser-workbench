"""Small Python-3-only host helper; sent over SSH without installing the plugin."""

import json
import os
from pathlib import Path
import tempfile


def private_directory(path):
    if path.is_symlink():
        raise ValueError("storage directory must not be a symlink: " + str(path))
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    return path


def ignore_sessions(project):
    path = project / ".gitignore"
    if path.is_symlink():
        raise ValueError(".gitignore must not be a symlink")
    # Append under a lock so parallel environment creation preserves other rules.
    import fcntl

    with path.open("a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.seek(0)
        content = stream.read()
        if "/sessions/" not in content.splitlines():
            stream.write(("\n" if content and not content.endswith("\n") else "") + "/sessions/\n")


def prepare_runtime(request):
    os.umask(0o077)
    if request["architecture"] not in {"amd64", "arm64"}:
        raise ValueError("runtime supports linux/amd64 and linux/arm64")
    configured_home = request.get("runtime_home")
    runtime_home = (
        Path(configured_home).expanduser() if configured_home else Path.home() / ".BrowserWorkbench"
    )
    if not runtime_home.is_absolute():
        raise ValueError("runtime home must be absolute or start with ~/")
    runtime_home = private_directory(runtime_home).resolve()
    runtimes = private_directory(runtime_home / "runtimes")
    cloak = private_directory(runtimes / "cloakbrowser")
    cache = private_directory(cloak / ("linux-" + request["architecture"]))
    return {
        "runtime_home": str(runtime_home),
        "cloakbrowser_cache": str(cache),
        "uid": os.getuid(),
        "gid": os.getgid(),
    }


def prepare(request):
    os.umask(0o077)
    project = None
    if request["project"] is None:
        session_root = private_directory(Path.home() / ".BrowserWorkbench").resolve()
    else:
        project = Path(request["project"]).expanduser()
        if not project.is_absolute():
            raise ValueError("target project must be absolute or start with ~/")
        project = project.resolve()
        project.mkdir(parents=True, exist_ok=True)
        session_root = project
    data = private_directory(private_directory(session_root / "sessions") / request["id"])
    for name in ("profiles", "captures", "exports", "recordings", "ca", "addons", "overrides"):
        private_directory(data / name)
    runtime = prepare_runtime(request)
    if project is not None:
        ignore_sessions(project)
    return {
        "kind": "bind",
        "project": str(project) if project is not None else None,
        "data": str(data),
        **runtime,
    }


def write_record(request):
    path = Path(request["path"])
    if path.is_symlink() or not path.parent.is_dir():
        raise ValueError("invalid session record path")
    fd, temporary = tempfile.mkstemp(prefix=".session-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(request["record"], stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return {"written": str(path)}


if __name__ == "__main__":
    import sys

    request = json.load(sys.stdin)
    actions = {"prepare": prepare, "runtime": prepare_runtime, "record": write_record}
    print(json.dumps(actions[request["action"]](request)))
