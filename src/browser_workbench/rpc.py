"""Explicit JS function export, bound to an existing Workbench session."""

import json
from pathlib import Path
import socket
from urllib.parse import urlencode

from . import sessions
from .access import client_port
from .config import WorkbenchError


def control(store, session_id, action, **payload):
    session, ex = sessions.bound(store, session_id)
    if not sessions.owned_container(ex, session)["State"]["Running"]:
        raise WorkbenchError("resume this session before using JsRpc")
    result = ex.docker(
        "exec",
        "-i",
        session["container"],
        "python3",
        "-m",
        "browser_workbench.rpc_client",
        input=json.dumps({"action": action, **payload}, ensure_ascii=False).encode(),
        timeout=90,
    )
    return {
        "session": session_id,
        "hostname": session["host"].get("hostname"),
        **json.loads(result.stdout),
    }


def endpoint(store, session_id, client_id, name):
    result = control(store, session_id, "export-credentials", client_id=client_id, name=name)
    if not result.get("ok"):
        return result
    session, ex = sessions.bound(store, session_id)
    ports = sessions.endpoints(sessions.owned_container(ex, session))
    remote = session["target"]["transport"] == "ssh"
    port = client_port(session, ports)
    result.update(
        url=f"http://127.0.0.1:{port}/jsrpc/api",
        note="Use the actual local port printed by session tunnel"
        if remote
        else "URL is local to the Docker execution host",
    )
    return result


def ui(store, session_id):
    result = control(store, session_id, "credentials")
    if not result.get("ok"):
        return result
    session, ex = sessions.bound(store, session_id)
    ports = sessions.endpoints(sessions.owned_container(ex, session))
    remote = session["target"]["transport"] == "ssh"
    port = client_port(session, ports)
    return {
        "ok": True,
        "session": session_id,
        "url": f"http://127.0.0.1:{port}/jsrpc/#" + urlencode({"token": result["token"]}),
        "requires_tunnel": remote,
    }


def export_caller(store, session_id, client_id, action, output):
    status = control(store, session_id, "clients")
    if not status.get("ok"):
        return status
    binding = next((b for b in status["clients"] if b["client_id"] == client_id), None)
    if not binding or binding["state"] != "ready" or action not in binding["actions"]:
        raise WorkbenchError("export requires a ready client with the registered action")
    output = Path(output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    # Secrets remain outside the exported source file. The caller only needs a call token.
    text = '''#!/usr/bin/env python3
"""Call an explicitly exported browser function. Supply RPC URL/token in the environment."""
import json, os, sys, urllib.request
payload = {"client_id": %s, "name": %s,
           "params": json.load(sys.stdin) if not sys.stdin.isatty() else {}}
request = urllib.request.Request(os.environ["BROWSER_WORKBENCH_RPC_URL"].rstrip("/") + "/call",
    data=json.dumps(payload).encode(), headers={"Content-Type": "application/json",
    "Authorization": "Bearer " + os.environ["BROWSER_WORKBENCH_RPC_TOKEN"]})
with urllib.request.urlopen(request, timeout=40) as response:
    result = json.load(response)
print(json.dumps(result, ensure_ascii=False))
raise SystemExit(0 if result.get("ok") else 1)
''' % (repr(client_id), repr(action))
    with output.open("x") as stream:
        stream.write(text)
    return {
        "ok": True,
        "session": session_id,
        "client_id": client_id,
        "action": action,
        "local_path": str(output),
        "local_hostname": socket.gethostname(),
        "credentials_command": [
            "browserctl",
            "--home",
            str(store.root),
            "rpc",
            "endpoint",
            session_id,
            "--client",
            client_id,
            "--action",
            action,
        ],
    }
