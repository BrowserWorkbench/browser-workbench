"""Container-side client for the optional JsRpc function-export service."""

import fcntl
import json
import os
from pathlib import Path
import runpy
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.request

from .config import write_json

ROOT = Path("/data/rpc")
JSRPC = Path("/opt/jsrpc")
SUPERVISOR = ["/opt/venv/bin/supervisorctl", "-c", "/etc/supervisor/workbench.conf"]
CONFIG = (
    'BasicListen: "127.0.0.1:12080"\nDefaultTimeOut: 30\nCloseLog: true\n'
    "CloseWebLog: true\nMode: release\nCors: false\nHttpsServices:\n"
    "  IsEnable: false\nRouterReplace:\n  IsEnable: false\n"
)


def jsrpc_version():
    try:
        value = runpy.run_path(str(JSRPC / "install.py")).get("VERSION")
    except (OSError, ValueError, SyntaxError):
        return None
    return value if isinstance(value, str) and value else None


def request(action, payload=None):
    token = json.loads((ROOT / "access.json").read_text())["token"]
    is_get = action in {"status", "clients", "targets"}
    req = urllib.request.Request(
        "http://127.0.0.1:12081/" + action,
        data=None if is_get else json.dumps(payload or {}).encode(),
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            req, timeout=40
        ) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        return json.load(exc)


def supervisor(action, name):
    result = subprocess.run(
        [*SUPERVISOR, action, name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=25
    )
    if result.returncode and not (action == "start" and b"already started" in result.stdout):
        if action == "stop" and b"not running" in result.stdout:
            return
        raise RuntimeError(result.stdout.decode(errors="replace").strip())


def prepare():
    os.umask(0o077)
    for name in ("", "actions", "results", "logs", "exports"):
        (ROOT / name).mkdir(parents=True, exist_ok=True, mode=0o700)
    access = ROOT / "access.json"
    if not access.exists():
        write_json(
            access, {"token": secrets.token_urlsafe(32), "group": "bw-" + secrets.token_hex(16)}
        )
    # Do not accept a user-supplied listener or silently fall back to upstream defaults.
    (ROOT / "config.yaml").write_text(CONFIG)


def control(action, payload):
    if not (JSRPC / "jsrpc").is_file():
        raise RuntimeError(
            "this image does not include JsRpc; build/use the current Browser Workbench image"
        )
    if action == "status":
        try:
            return request("status")
        except (OSError, ValueError):
            service = "stopped"
            if (ROOT / "access.json").is_file():
                try:
                    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                    with opener.open("http://127.0.0.1:12080/list", timeout=1) as response:
                        json.load(response)
                    service = "partial"
                except (OSError, ValueError):
                    pass
            return {
                "ok": True,
                "service": service,
                "version": jsrpc_version(),
                "clients": [],
                "transport": "cdp-bridge",
                "data": str(ROOT),
            }
    if action in {"start", "stop"}:
        # Lifecycle only creates data when explicitly requested, never at session startup.
        ROOT.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (ROOT / ".lifecycle.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            if action == "start":
                prepare()
                supervisor("start", "jsrpc-core")
                supervisor("start", "jsrpc-bridge")
                for _ in range(100):
                    try:
                        result = request("status")
                        if result["service"] == "running":
                            return result
                    except (OSError, ValueError):
                        pass
                    time.sleep(0.1)
                raise RuntimeError("JsRpc did not become ready; inspect /data/rpc/logs/")
            try:
                request("detach-all")
            except (OSError, ValueError):
                pass
            supervisor("stop", "jsrpc-bridge")
            supervisor("stop", "jsrpc-core")
            return {"ok": True, "service": "stopped"}
    if action == "credentials":
        return {"ok": True, **json.loads((ROOT / "access.json").read_text())}
    return request(action, payload)


def main():
    try:
        payload = json.load(sys.stdin)
        result = control(payload.pop("action"), payload)
    except Exception as exc:
        result = {"ok": False, "error": {"code": "RpcUnavailable", "message": str(exc)}}
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
