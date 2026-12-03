"""Isolated containers and host-bound session records."""

from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
import secrets
import sys
import time
import uuid

from .config import MACOS_SYSTEM_FONTS, Store, WorkbenchError
from . import cloak_download, storage
from .executor import executor
from .ports import allocate, unavailable_ports

IMAGE = "browserworkbench/browser-workbench:0.7.1"
LABEL = "io.browser-workbench.session"
NETWORK_LABEL = "io.browser-workbench.network"
NETWORK_VERSION = "single-port-v2"
FONT_MOUNTPOINT = "/usr/local/share/fonts/macos"


class SessionOperationError(WorkbenchError):
    """Include the newly assigned identity when creation fails partway through."""

    def __init__(self, message, session):
        super().__init__(message)
        self.session = session.copy()


def bound(store: Store, session_id: str):
    session = store.session(session_id)
    ex = executor(session["target"])
    host = ex.inspect_host()
    if host["docker_id"] != session["host"]["docker_id"]:
        raise WorkbenchError(
            "Docker daemon identity changed; refusing to operate on a different host"
        )
    session["host"] = {**session["host"], **host}
    return session, ex


def owned_container(ex, session):
    # The ID survives a rename even if the process exits before saving the new name.
    data = json.loads(
        ex.docker("inspect", session.get("container_id") or session["container"]).stdout
    )[0]
    if data["Config"].get("Labels", {}).get(LABEL) != session["id"]:
        raise WorkbenchError("container ownership does not match the session")
    session["container_id"] = data["Id"]
    session["container"] = data["Name"].removeprefix("/")
    return data


def endpoints(data):
    ports = data["NetworkSettings"].get("Ports", {})
    published = {key: value for key, value in ports.items() if value}
    bindings = published.get("7070/tcp", [])
    if set(published) != {"7070/tcp"} or len(bindings) != 1 or bindings[0]["HostIp"] != "127.0.0.1":
        raise WorkbenchError("session must publish only Caddy port 7070 on loopback")
    return {"gateway": int(bindings[0]["HostPort"])}


def require_image(ex, image, project_storage=False, host=None):
    data = json.loads(ex.docker("image", "inspect", image).stdout)[0]
    if (data.get("Config", {}).get("Labels") or {}).get(NETWORK_LABEL) != NETWORK_VERSION:
        raise WorkbenchError(
            f"image {image} does not support the single-port gateway; build the current Dockerfile first"
        )
    if (
        project_storage
        and (data.get("Config", {}).get("Labels") or {}).get("io.browser-workbench.storage")
        != "project-bind-v1"
    ):
        raise WorkbenchError(
            "image needs project storage and runtime CloakBrowser installation; build the current Dockerfile first"
        )
    if host:
        architecture = {"x86_64": "amd64", "aarch64": "arm64"}.get(
            host.get("architecture"), host.get("architecture")
        )
        if data.get("Architecture") and data["Architecture"] != architecture:
            raise WorkbenchError(
                "image platform differs from the target Docker host; build/load the matching architecture"
            )
    return data


def prepare_font_mount(ex, session, *, replacing=False):
    source = session["target"].get("macos_font_dir", MACOS_SYSTEM_FONTS)
    if session["host"].get("os") != "Darwin" or source is None:
        return None
    mount = storage.mount(source, FONT_MOUNTPOINT, readonly=True)
    # Docker also accepts files as bind sources. Check custom directories up front,
    # and recheck sharing before removing an existing desktop.
    if replacing or source != MACOS_SYSTEM_FONTS:
        result = ex.docker(
            "run",
            "--rm",
            "--pull=never",
            "--network=none",
            "--mount",
            mount,
            "--entrypoint",
            "/usr/bin/test",
            session["image"],
            "-d",
            FONT_MOUNTPOINT,
            check=False,
        )
        if result.returncode:
            detail = result.stderr.decode(errors="replace").strip() or "expected a directory"
            raise WorkbenchError(f"cannot mount macOS font directory {source}: {detail}")
    return mount


def run_container(store, ex, session, font_mount):
    # Ask the selected execution host, so SSH control uses the target's timezone.
    stamp = ex.run(["date", "+%y%m%d_%H%M"]).stdout.decode().strip()
    if not re.fullmatch(r"[0-9]{6}_[0-9]{4}", stamp):
        raise WorkbenchError("target date did not return a valid container creation timestamp")
    session["container_created_local"] = stamp
    session.pop("container_id", None)  # Explicit recreate replaces the old container ID.
    session.pop("tunnel_port", None)  # A replacement prefers its new shared gateway port.
    # Recreate also advances beyond the removed container's last mappings.
    minimum = max(session["ports"].values(), default=0) + 1
    session["port_allocation"] = NETWORK_VERSION
    for attempt in range(64):
        ports = allocate(ex, minimum)
        gateway_port = ports["gateway"]
        session["ports"] = ports
        session["container"] = f"workbench_{stamp}_{gateway_port}"
        store.save_session(session)
        # Creation reserves the final name and publishes the planned bindings in
        # Docker's inventory before startup, including across separate control hosts.
        layout = session.get("storage")
        mounts = (
            [
                "--mount",
                storage.mount(layout["data"], "/data"),
                "--mount",
                storage.mount(layout["cloakbrowser_cache"], "/cache/cloakbrowser"),
            ]
            if layout
            else ["--mount", f"type=volume,source={session['volume']},target=/data"]
        )
        if font_mount:
            mounts.extend(["--mount", font_mount])
        identity = []
        if layout:
            uid, gid = (0, 0) if session["host"].get("rootless") else (layout["uid"], layout["gid"])
            identity = [
                "--user",
                f"{uid}:{gid}",
                "--tmpfs",
                f"/run:uid={uid},gid={gid},mode=700",
                "-e",
                "HOME=/tmp/workbench-home",
                "-e",
                "USER=workbench",
                "-e",
                "SSL_CERT_FILE=/data/ca/ca-bundle.crt",
                "-e",
                "REQUESTS_CA_BUNDLE=/data/ca/ca-bundle.crt",
                "-e",
                "CURL_CA_BUNDLE=/data/ca/ca-bundle.crt",
                "-e",
                "NODE_EXTRA_CA_CERTS=/data/ca/mitmproxy-ca-cert.pem",
            ]
            if uid:
                identity += [
                    "-e",
                    "LD_PRELOAD=/opt/workbench/libnss_wrapper.so",
                    "-e",
                    "NSS_WRAPPER_PASSWD=/tmp/workbench-passwd",
                    "-e",
                    "NSS_WRAPPER_GROUP=/tmp/workbench-group",
                ]
        result = ex.docker(
            "create",
            "--name",
            session["container"],
            "--hostname",
            f"workbench-{gateway_port}",
            "-e",
            f"WORKBENCH_DESKTOP_NAME={gateway_port}",
            "-e",
            f"WORKBENCH_HOST_OS={session['host'].get('os', 'Linux')}",
            "--label",
            f"{LABEL}={session['id']}",
            "--shm-size",
            "2g",
            "--restart",
            "unless-stopped",
            "--stop-timeout",
            "180",
            *mounts,
            *identity,
            "-p",
            f"127.0.0.1:{gateway_port}:7070",
            session["image"],
            check=False,
        )
        if result.returncode:
            error = result.stderr.decode(errors="replace").strip()
            if "container name" in error.lower() and "already in use" in error.lower():
                minimum = max(ports.values()) + 1
                continue  # A concurrent creator reserved this name; never touch it.
            raise WorkbenchError(error or "container creation failed")
        session["container_id"] = result.stdout.decode().strip()
        store.save_session(session)
        owned_container(ex, session)
        result = ex.docker("start", session["container_id"], check=False)
        if not result.returncode:
            return
        error = result.stderr.decode(errors="replace").strip()
        if not any(
            marker in error.lower()
            for marker in [
                "address already in use",
                "port is already allocated",
                "port is already in use",
            ]
        ):
            raise WorkbenchError(error or "container startup failed")
        # Docker is the final bind check for host services and simultaneous startups.
        # Only remove our own never-started attempt; retain its session data volume.
        data = owned_container(ex, session)
        started_at = data["State"].get("StartedAt", "")
        if data["State"]["Running"] or not started_at.startswith("0001-01-01T00:00:00"):
            raise WorkbenchError(error)
        ex.docker("rm", session["container_id"])
        session.pop("container_id")
        store.save_session(session)
        minimum = max(ports.values()) + 1
    raise WorkbenchError("port allocation conflicted 64 times; retry session creation later")


def wait_ready(store, session, ex):
    actual_ports = endpoints(owned_container(ex, session))
    if actual_ports != session["ports"]:
        raise WorkbenchError("container mappings differ from its preallocated ports")
    session["ports"] = actual_ports
    session["status"] = "starting"
    store.save_session(session)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        check = ex.docker("exec", session["container"], "/opt/workbench/healthcheck", check=False)
        if check.returncode == 0:
            session["status"] = "running"
            storage.save(store, ex, session)
            return session
        time.sleep(1)
    session["status"] = "failed"
    store.save_session(session)
    raise WorkbenchError(f"session {session['id']} did not become healthy; inspect session logs")


def _working_directory():
    try:
        return str(Path.cwd())
    except OSError:
        return None


@contextmanager
def _creation_history(store, session, cwd, action):
    from .task_history import History

    history = History(store.root)
    event_id = "e-" + (session["id"][2:] if action == "start" else uuid.uuid4().hex[:16])

    def record(status):
        try:
            history.record_environment(
                session, cwd=cwd, action=action, status=status, event_id=event_id
            )
        except (WorkbenchError, OSError):
            print(
                "Warning: could not record environment history on this control host.",
                file=sys.stderr,
            )

    record("creating")
    result = "failed"
    try:
        yield
        result = "running"
    finally:
        record(result)


def start(
    store: Store, target_name: str | None, image: str = IMAGE, *, project=None, remote_project=None
):
    cwd = _working_directory()
    name, target = store.target(target_name)
    ex = executor(target)
    host = ex.inspect_host()
    require_image(ex, image, project_storage=True, host=host)
    session_id = "s-" + uuid.uuid4().hex[:16]
    container = "bw-" + session_id
    project, layout = storage.prepare(ex, host, session_id, project, remote_project)
    token = secrets.token_urlsafe(32)
    vnc = secrets.token_hex(4)  # Classic VNC uses eight characters.
    session = {
        "id": session_id,
        "target_name": name,
        "target": target,
        "host": host,
        "container": container,
        "project": project,
        "storage": layout,
        "image": image,
        "status": "creating",
        "created_at": time.time(),
        "ports": {},
    }
    store.save_session(session)
    # Secrets travel through stdin into the container, not docker run arguments or image layers.
    try:
        with _creation_history(store, session, cwd, "start"):
            cloak_download.ensure(ex, image, host, layout)
            run_container(store, ex, session, prepare_font_mount(ex, session))
            ex.docker(
                "exec",
                "-i",
                session["container"],
                "python3",
                "-c",
                "import sys,os; from pathlib import Path; p=Path('/data/secrets.json'); "
                "os.umask(0o077); t=p.with_suffix('.tmp'); t.write_bytes(sys.stdin.buffer.read()); t.replace(p)",
                input=json.dumps({"mitm": token, "vnc": vnc}).encode(),
            )
            return wait_ready(store, session, ex)
    except Exception as exc:
        session["status"] = "failed"
        store.save_session(session)
        try:
            storage.save(store, ex, session)
        except (WorkbenchError, OSError, ValueError):
            pass  # Preserve the original failure and local recovery record if SSH is unavailable.
        raise SessionOperationError(str(exc), session) from exc


def status(store: Store, session_id: str):
    session, ex = bound(store, session_id)
    data = owned_container(ex, session)
    return {
        **session,
        "state": data["State"],
        "ports": endpoints(data) if data["State"]["Running"] else session["ports"],
    }


def stop(store: Store, session_id: str):
    from .recordings import stop_for_shutdown

    session, ex = bound(store, session_id)
    data = owned_container(ex, session)
    if data["State"]["Running"]:
        stop_for_shutdown(ex, session)
        ex.docker("exec", session["container"], "/opt/workbench/close-browser")
    ex.docker("stop", "--time", "180", session["container"], timeout=190)
    session["status"] = "stopped"
    storage.save(store, ex, session)
    return session


def resume(store: Store, session_id: str):
    session, ex = bound(store, session_id)
    data = owned_container(ex, session)
    if not data["State"]["Running"]:
        blocked = unavailable_ports(ex, session["ports"])
        if blocked:
            raise WorkbenchError(
                f"session host ports are occupied: {blocked}; release them before resuming"
            )
    ex.docker("start", session["container"])
    return wait_ready(store, session, ex)


def recreate(store: Store, session_id: str):
    """Explicit container replacement retaining the owned session's data volume."""
    from .recordings import stop_for_shutdown

    cwd = _working_directory()
    session, ex = bound(store, session_id)
    data = owned_container(ex, session)
    with _creation_history(store, session, cwd, "recreate"):
        require_image(
            ex, session["image"], project_storage=bool(session.get("storage")), host=session["host"]
        )
        if session.get("storage"):
            layout = storage.prepare_runtime(
                ex, session["host"], runtime_home=session["storage"]["runtime_home"]
            )
            layout.update(uid=session["storage"]["uid"], gid=session["storage"]["gid"])
            cloak_download.ensure(ex, session["image"], session["host"], layout)
        font_mount = prepare_font_mount(ex, session, replacing=True)
        if data["State"]["Running"]:
            stop_for_shutdown(ex, session)
            ex.docker("exec", session["container"], "/opt/workbench/close-browser")
        ex.docker("stop", "--time", "180", session["container"], timeout=190)
        ex.docker("rm", session["container"])  # No --volumes: CA, captures and profiles survive.
        session["status"] = "recreating"
        store.save_session(session)
        run_container(store, ex, session, font_mount)
        return wait_ready(store, session, ex)


def browser_open(store: Store, session_id: str, url: str, browser: str):
    from urllib.parse import urlsplit

    if url != "about:blank" and urlsplit(url).scheme not in {"http", "https"}:
        raise WorkbenchError("URL must use http/https or be about:blank")
    session, ex = bound(store, session_id)
    owned_container(ex, session)
    if browser == "cloakbrowser":
        if session.get("storage"):
            _runtime(ex, session, "install")
        else:
            # Existing containers retain their old launcher and installed
            # binary. Never download into their writable layer or named data volume.
            result = ex.docker(
                "exec",
                session["container"],
                "python3",
                "-c",
                "from cloakbrowser.config import get_binary_path; "
                "import os,sys; p=get_binary_path(); "
                "sys.exit(0 if p.is_file() and os.access(p,os.X_OK) else 42)",
                check=False,
            )
            if result.returncode:
                raise WorkbenchError(
                    (result.stderr or b"").decode(errors="replace").strip()
                    or "CloakBrowser is absent in this legacy environment; create a new project-backed session"
                )
    ex.docker("exec", "-d", session["container"], "/opt/workbench/open-browser", browser, url)
    return {
        "session": session_id,
        "browser": browser,
        "url": url,
        "log": "/data/browser.log",
        "status": "launch_requested",
    }


def _runtime(ex, session, action):
    if not session.get("storage"):
        raise WorkbenchError(
            "runtime installation needs a project-backed session; create one with the current image"
        )
    result = ex.docker(
        "exec",
        session["container"],
        "python3",
        "-m",
        "browser_workbench.cloak_runtime",
        action,
        timeout=None,
        stream_stderr=action == "install",
    )
    return json.loads(result.stdout)


def browser_runtime(store, session_id, action):
    session, ex = bound(store, session_id)
    owned_container(ex, session)
    return {"session": session_id, "cloakbrowser": _runtime(ex, session, action)}


def browser_close(store: Store, session_id: str):
    session, ex = bound(store, session_id)
    owned_container(ex, session)
    ex.docker("exec", session["container"], "/opt/workbench/close-browser")
    return {"session": session_id, "status": "browser_stopped"}


def capture_command(store: Store, session_id: str, arguments: list[str], *, stdout=None):
    session, ex = bound(store, session_id)
    owned_container(ex, session)
    return ex.docker(
        "exec",
        session["container"],
        "/opt/workbench/mitmctl",
        *arguments,
        stdout=stdout,
        check=False,
        timeout=None,
    )
