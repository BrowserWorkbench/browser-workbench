"""Opt-in real Caddy/CDP/UI test on Linux Docker, with an isolated SSH tunnel.

Build the current Dockerfile first. Only disposable test sessions are removed.
The headless UI client uses host networking to exercise the real published port.
"""

import asyncio
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from urllib.parse import urlsplit

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root / "src"), str(root / "tests")]
from websockets.asyncio.client import connect
from browser_workbench import access, environment, sessions
from browser_workbench.config import Store
from browser_workbench.executor import executor
from browser_workbench.task_history import History
from smoke_cache import runtime_home, start_with_first_download
from test_ssh_integration import SSHIntegrationTests

opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def fetch(url):
    with opener.open(url, timeout=3) as response:
        return json.load(response)


async def cdp_check(base):
    version = fetch(base + "/json/version")
    assert urlsplit(version["webSocketDebuggerUrl"]).netloc == urlsplit(base).netloc, version
    async with connect(version["webSocketDebuggerUrl"], proxy=None, open_timeout=5) as socket:
        await socket.send(json.dumps({"id": 1, "method": "Browser.getVersion"}))
        response = json.loads(await asyncio.wait_for(socket.recv(), 5))
        assert response["id"] == 1 and response["result"]["product"]
        await asyncio.wait_for(await socket.ping(b"workbench-cdp"), 5)
    assert socket.close_code == 1000
    # Browser-level CDP becomes reachable before Chromium creates its first tab.
    # Require the intended page, but allow that separate startup phase to finish.
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        pages = fetch(base + "/json/list")
        page = next(
            (item for item in pages if item["type"] == "page" and item["url"] == "about:blank"),
            None,
        )
        if page is not None:
            break
        await asyncio.sleep(0.1)
    else:
        raise AssertionError(f"about:blank page did not become available: {pages}")
    assert urlsplit(page["webSocketDebuggerUrl"]).netloc == urlsplit(base).netloc, page
    async with connect(page["webSocketDebuggerUrl"], proxy=None, open_timeout=5) as socket:
        await socket.send(
            json.dumps({"id": 2, "method": "Runtime.evaluate", "params": {"expression": "21 * 2"}})
        )
        response = json.loads(await asyncio.wait_for(socket.recv(), 5))
        assert response["id"] == 2 and response["result"]["result"]["value"] == 42, response
        await asyncio.wait_for(await socket.ping(b"workbench-page"), 5)
    assert socket.close_code == 1000


def check_task_history(store, ex, session, label):
    history = History(store.root)
    events = history.search("", kind="environment")
    assert len(events) == 1, "expected exactly one automatic environment record"
    project = store.root
    transport = ex.target["transport"]
    target_project = Path(ex.target["project_dir"]).resolve() if transport == "ssh" else project
    data_path = target_project / "sessions" / session["id"]
    expected = {
        "action": "start",
        "status": "running",
        "session_id": session["id"],
        "cwd": str(Path.cwd()),
        "project": str(project),
        "transport": transport,
        "target_name": label,
        "data_path": str(data_path),
    }
    for key, value in expected.items():
        assert events[0][key] == value, f"incorrect environment history field: {key}"
    assert history.path.stat().st_mode & 0o777 == 0o600, "history file must be private"

    def command(*args):
        result = subprocess.run(
            [
                sys.executable,
                str(root / "scripts/browserctl"),
                "--home",
                str(store.root),
                "history",
                *args,
            ],
            capture_output=True,
            check=False,
            timeout=10,
        )
        assert result.returncode == 0, f"history {args[0]} exited {result.returncode}"
        return json.loads(result.stdout)

    assert command("search", session["id"], "--kind", "environment") == events
    task = command("task", "start", "Gateway smoke validation", "--project", str(project))
    assert task["status"] == "active"
    note = command(
        "note",
        "Gateway readiness",
        "--symptom",
        "Synthetic readiness delay",
        "--solution",
        "Wait for the health check",
        "--task",
        task["id"],
    )
    assert command("search", "Synthetic readiness delay", "--kind", "note") == [note]
    assert note["task_id"] == task["id"] and note["project"] == str(project)
    task = command(
        "task",
        "finish",
        task["id"],
        "--status",
        "completed",
        "--summary",
        "Gateway readiness verified",
        "--session",
        session["id"],
    )
    assert command("search", "Gateway smoke validation", "--kind", "task") == [task]
    assert task["status"] == "completed" and task["sessions"] == [session["id"]]

    history_fields = {"cwd", "history", "history_id", "task_id"}
    assert history_fields.isdisjoint(store.session(session["id"]))
    if transport == "ssh":
        result = ex.run(
            [
                "python3",
                "-c",
                (
                    "import json, sys\n"
                    "from pathlib import Path\n"
                    "project, data = map(Path, sys.argv[1:])\n"
                    "session = json.loads((data / 'session.json').read_text())\n"
                    "print(json.dumps([sorted(session), any(project.rglob('history.sqlite3*'))]))"
                ),
                str(target_project),
                str(data_path),
            ]
        )
        session_fields, has_history = json.loads(result.stdout)
        assert history_fields.isdisjoint(session_fields) and not has_history


def check(target, label, image, report, screenshots=None, with_cloakbrowser=True):
    with tempfile.TemporaryDirectory(prefix="bw-single-port-") as directory:
        store = Store(Path(directory))
        target = {
            **target,
            "project_dir": str(Path(directory) / "remote-project"),
            "runtime_home": runtime_home(target, Path(directory) / "runtimes"),
        }
        store.add_target(label, target)
        ex = executor(target)
        tunnel = None
        client_name = None
        try:
            session = start_with_first_download(store, label, image, project=Path(directory))
            report["tests"].append(label + "_first_cloakbrowser_download_from_official_source")
            check_task_history(store, ex, session, label)
            report["tests"].append(label + "_control_history_environment_and_task_lifecycle")
            data = sessions.owned_container(ex, session)
            assert set(key for key, value in data["NetworkSettings"]["Ports"].items() if value) == {
                "7070/tcp"
            }
            ports = sessions.endpoints(data)
            gateway_port = ports["gateway"]
            hostname = ex.docker("exec", session["container"], "hostname").stdout.decode().strip()
            assert hostname == f"workbench-{gateway_port}", hostname
            if target["transport"] == "ssh":
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", 0))
                    port = probe.getsockname()[1]
                assert port != gateway_port
                command = access.tunnel_command(ex, session, port, gateway_port)
                assert command.count("-L") == 1
                tunnel = subprocess.Popen(
                    command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
                )
                ports = {"gateway": port}
            links = access.connection_links(ex, session, ports)
            assert (
                len({urlsplit(links[key]).port for key in ["home", "novnc", "mitmweb", "cdp"]}) == 1
            )
            for _ in range(50):
                if tunnel and tunnel.poll() is not None:
                    raise RuntimeError("isolated SSH tunnel exited")
                try:
                    with opener.open(links["novnc"].split("#")[0], timeout=2) as response:
                        assert b"noVNC" in response.read()
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                raise AssertionError("gateway is unreachable")
            for browser in ["chromium", *(["cloakbrowser"] if with_cloakbrowser else [])]:
                sessions.browser_open(store, session["id"], "about:blank", browser)
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    try:
                        fetch(links["cdp"] + "/json/version")
                        break
                    except OSError:
                        time.sleep(0.3)
                asyncio.run(cdp_check(links["cdp"]))
                current = environment.collect(store, session["id"])
                assert current["environment"]["services"]["cdp"] == "ready"
                sessions.browser_close(store, session["id"])
                report["tests"].append(
                    label + "_" + browser + "_cdp_discovery_browser_and_page_websockets"
                )
                print(report["tests"][-1], flush=True)
            for _ in range(20):
                ex.docker("exec", session["container"], "/opt/workbench/healthcheck")
            # Separate headless client, outside the tested container's network namespace.
            # --rm removes this disposable client even if its assertions fail.
            client_name = "bw-ui-" + session["id"]
            mounts = []
            if screenshots:
                destination = screenshots.resolve() / label
                destination.mkdir(parents=True, exist_ok=True)
                mounts = ["--mount", f"type=bind,source={destination},target=/screenshots"]
            result = subprocess.run(
                [
                    "docker",
                    "--context",
                    "default",
                    "run",
                    "--rm",
                    "-i",
                    "--name",
                    client_name,
                    "--network",
                    "host",
                    "--entrypoint",
                    "/opt/venv/bin/python",
                    "--mount",
                    f"type=bind,source={root / 'tests/browser_ui_smoke.py'},target=/ui-smoke.py,readonly",
                    "--mount",
                    f"type=bind,source={root / 'tests/http_fingerprint_fixture.py'},target=/http_fingerprint_fixture.py,readonly",
                    *mounts,
                    image,
                    "/ui-smoke.py",
                    "--external",
                    "--expected-novnc-title",
                    f"{gateway_port} - noVNC",
                    "--expected-mitmweb-title",
                    f"{gateway_port} - mitmweb",
                    *(["--screenshots", "/screenshots"] if screenshots else []),
                ],
                input=json.dumps(links).encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=120,
            )
            if result.returncode:
                raise RuntimeError(result.stderr.decode(errors="replace"))
            result = json.loads(result.stdout)
            report["tests"].extend(label + "_" + item for item in result["tests"])
            report["tests"].append(label + "_hostname_and_novnc_title_match_gateway_port")
            report.setdefault("desktop_identity", {})[label] = {
                "hostname": hostname,
                "gateway_port": gateway_port,
                "client_port": ports["gateway"],
                "novnc_title": result["novnc_title"],
                "mitmweb_titles": result["mitmweb_titles"],
            }
            print(
                label + ": noVNC and authenticated mitmweb UI/API/WebSockets passed on one port",
                flush=True,
            )
        finally:
            if client_name:
                subprocess.run(
                    ["docker", "--context", "default", "rm", "-f", client_name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=15,
                )
            if tunnel:
                tunnel.terminate()
                tunnel.communicate(timeout=5)
            for path in (store.root / "sessions").glob("*.json"):
                record = json.loads(path.read_text())
                data = sessions.owned_container(ex, record)
                if data["State"]["Running"]:
                    sessions.stop(store, record["id"])
                ex.docker("rm", record["container_id"])
                if record.get("volume"):
                    ex.docker("volume", "rm", record["volume"])


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", default=sessions.IMAGE)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--screenshots", type=Path)
    cloak = parser.add_mutually_exclusive_group()
    cloak.add_argument("--with-cloakbrowser", action="store_true", default=True)
    cloak.add_argument("--without-cloakbrowser", action="store_false", dest="with_cloakbrowser")
    args = parser.parse_args()
    report = {"tests": []}
    check(
        {"transport": "local"},
        "local",
        args.image,
        report,
        args.screenshots,
        args.with_cloakbrowser,
    )
    SSHIntegrationTests.setUpClass()
    try:
        check(
            SSHIntegrationTests.ex.target,
            "ssh",
            args.image,
            report,
            args.screenshots,
            args.with_cloakbrowser,
        )
    finally:
        SSHIntegrationTests.tearDownClass()
    metadata = json.loads(
        subprocess.check_output(["docker", "--context", "default", "image", "inspect", args.image])
    )[0]
    report.update(
        status="passed",
        image_id=metadata["Id"],
        platform=metadata["Os"] + "/" + metadata["Architecture"],
    )
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print("Single-port smoke checks passed.", flush=True)
