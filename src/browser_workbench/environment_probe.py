"""Read-only, standard-library probe, streamed into existing containers over stdin."""

import json
import importlib.metadata
from pathlib import Path
import urllib.request


def http(port, path, headers=None, as_json=False):
    # Container proxy environment variables must not redirect these local checks.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
    try:
        with opener.open(request, timeout=2) as response:
            return json.load(response) if as_json else response.status == 200
    except (OSError, ValueError):
        return None


def probe():
    listeners = set()
    for name in ("/proc/net/tcp", "/proc/net/tcp6"):
        for line in Path(name).read_text().splitlines()[1:]:
            fields = line.split()
            if fields[3] == "0A":
                listeners.add(int(fields[1].rsplit(":", 1)[-1], 16))
    # Opening unauthenticated VNC connections can blacklist the client. Check
    # its listener and X socket without performing an RFB handshake.
    desktop = bool(
        {5900, 6080}.issubset(listeners)
        and Path("/tmp/.X11-unix/X0").exists()
        and http(7070, "/novnc/vnc.html")
    )
    try:
        secrets = json.loads(Path("/data/secrets.json").read_text())
        mitm = http(
            7070, "/mitmweb/state.json", {"Authorization": "Bearer " + secrets["mitm"]}, True
        )
    except (OSError, ValueError, KeyError):
        mitm = None
    capture = (
        isinstance(mitm, dict)
        and 8080 in listeners
        and Path("/data/ca/mitmproxy-ca-cert.pem").is_file()
    )
    engine = None
    launcher_running = False
    child_running = False
    try:
        pid = int(Path("/data/browser.pid").read_text())
        argv = Path(f"/proc/{pid}/cmdline").read_bytes().decode().split("\0")
        index = argv.index("/opt/workbench/open-browser")
        launcher_running = True
        if argv[index + 1] in {"chromium", "cloakbrowser"}:
            engine = argv[index + 1]
        child_running = any(
            Path(f"/proc/{child}/cmdline").read_bytes()
            for child in Path(f"/proc/{pid}/task/{pid}/children").read_text().split()
        )
    except (OSError, ValueError, IndexError):
        pass
    browser = http(9222, "/json/version", as_json=True)
    ready = isinstance(browser, dict) and bool(browser.get("webSocketDebuggerUrl"))
    gateway = http(7070, "/json/version", as_json=True) if ready else None
    cdp = isinstance(gateway, dict) and bool(gateway.get("webSocketDebuggerUrl"))
    available = []
    if Path("/usr/bin/chromium").exists():
        available.append("chromium")
    try:
        from browser_workbench.cloak_runtime import status

        cloak = status()
    except (ImportError, OSError, ValueError):
        cloak = {"status": "unknown"}
    if cloak["status"] == "ready":
        available.append("cloakbrowser")
    rpc = {"service": "not_installed", "clients": []}
    if Path("/opt/jsrpc/jsrpc").is_file():
        try:
            from browser_workbench.rpc_client import jsrpc_version

            version = jsrpc_version()
        except ImportError:
            # Existing containers may predate the shared version helper.
            version = None
        rpc = {
            "service": "partial" if 12080 in listeners else "stopped",
            "version": version,
            "clients": [],
        }
        if 12081 in listeners:
            try:
                token = json.loads(Path("/data/rpc/access.json").read_text())["token"]
                rpc = http(12081, "/status", {"Authorization": "Bearer " + token}, True) or {
                    "service": "unknown",
                    "version": version,
                    "clients": [],
                }
            except (OSError, ValueError, KeyError):
                rpc["service"] = "unknown"
    try:
        http_client = {"status": "installed", "version": importlib.metadata.version("curl_cffi")}
    except importlib.metadata.PackageNotFoundError:
        http_client = {"status": "not_installed"}
    try:
        http_go_client = {
            "status": "installed",
            "version": importlib.metadata.version("requests-go"),
        }
    except importlib.metadata.PackageNotFoundError:
        http_go_client = {"status": "not_installed"}
    return {
        "http_client": http_client,
        "http_go_client": http_go_client,
        "rpc": rpc,
        "services": {
            "novnc": "ready" if desktop else "unavailable",
            "mitmweb": "ready" if capture else "unavailable",
            "cdp": "ready" if cdp else ("unavailable" if ready or launcher_running else "waiting"),
        },
        "browser": {
            "engine": engine,
            "status": "ready"
            if ready
            else (
                "running" if child_running else "starting" if launcher_running else "not_started"
            ),
            "available": available,
            "cloakbrowser": cloak,
        },
    }


if __name__ == "__main__":
    print(json.dumps(probe()))
