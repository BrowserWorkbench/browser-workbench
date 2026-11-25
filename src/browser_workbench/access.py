"""Authenticated UI links shared by the CLI and environment cards."""

import json
import socket
from urllib.parse import quote, urlencode

from . import sessions
from .config import WorkbenchError


def client_port(session, ports):
    """Keep every tool link on the last selected local SSH forwarding port."""
    if session["target"]["transport"] == "ssh":
        return session.get("tunnel_port", ports["gateway"])
    return ports["gateway"]


def choose_tunnel_port(preferred):
    if not 1 <= preferred <= 65535:
        raise WorkbenchError("tunnel port must be between 1 and 65535")
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", preferred))
        except OSError:
            probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def connection_links(ex, session, ports):
    """Build authenticated links for the ports reachable by the UI client."""
    credentials = json.loads(
        ex.docker("exec", session["container"], "cat", "/data/secrets.json").stdout
    )
    base = f"http://127.0.0.1:{ports['gateway']}"
    return {
        "home": base
        + "/#"
        + urlencode({"vnc": credentials["vnc"], "mitm": credentials["mitm"]}, quote_via=quote),
        "cdp": base,
        "novnc": base
        + "/novnc/vnc.html?"
        + urlencode({"autoconnect": 1, "resize": "scale", "path": "/novnc/websockify"})
        + "#"
        + urlencode({"password": credentials["vnc"]}, quote_via=quote),
        "mitmweb": base + "/mitmweb/?" + urlencode({"token": credentials["mitm"]}),
    }


def ui(store, session_id, ports=None):
    session, ex = sessions.bound(store, session_id)
    ports = ports or sessions.endpoints(sessions.owned_container(ex, session))
    return describe(ex, {**session, "id": session_id}, ports)


def describe(ex, session, ports):
    """Describe host-local access; SSH links remain conditional on a client tunnel."""
    if session["target"]["transport"] == "ssh":
        port = client_port(session, ports)
        return {
            "run_tunnel_on_user_computer": tunnel_command(ex, session, port, ports["gateway"]),
            "after_tunnel": connection_links(ex, session, {"gateway": port}),
            "credentials": f"browserctl session credentials {session['id']}",
        }
    return {
        **connection_links(ex, session, ports),
        "credentials": f"browserctl session credentials {session['id']}",
        "host": session["host"]["hostname"],
    }


def tunnel_command(ex, session, local_port, remote_port):
    return [
        *ex.ssh_args(),
        "-N",
        "-o",
        "ExitOnForwardFailure=yes",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-L",
        f"127.0.0.1:{local_port}:127.0.0.1:{remote_port}",
        "--",
        session["target"]["ssh_alias"],
    ]
