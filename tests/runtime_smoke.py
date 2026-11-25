"""Opt-in Docker smoke test. Creates and removes only its own labeled sessions."""

import argparse
import asyncio
from argparse import Namespace
import json
import os
from pathlib import Path
import subprocess
import socket
import tempfile
import time
import tomllib
import urllib.request
from unittest.mock import patch
from websockets.asyncio.client import connect

from browser_workbench import images, sessions
from browser_workbench.cli import export_capture
from browser_workbench.config import Store
from browser_workbench.executor import executor
from browser_workbench.mitmclient import MitmwebClient
from browser_workbench.flows import websocket_url
from smoke_cache import runtime_home


def check_iv8(ex, container, label, report):
    # Use the installed runtime/helper directly: no uv or network dependency setup.
    command = ["exec", container, "/opt/venv/bin/python", "/opt/workbench/run_iv8.py"]
    result = ex.docker(
        *command,
        "--eval",
        "document.body.innerHTML='<p id=answer>42</p>';"
        "window.answer=null;setTimeout(()=>window.answer=document.getElementById('answer').textContent,10)",
        "--advance-ms",
        "20",
        "--result",
        "({answer:window.answer,sum:6*7})",
    )
    payload = json.loads(result.stdout)
    assert payload["ok"] and payload["iv8_version"] == "0.1.4", payload
    assert payload["result"] == {"answer": "42", "sum": 42}, payload
    timeout = ex.docker(*command, "--eval", "while(true){}", "--timeout", "2", check=False)
    assert timeout.returncode == 124, timeout
    assert json.loads(timeout.stdout)["error"]["type"] == "Timeout"
    report["tests"].append(label + "_iv8_dom_timers_and_process_timeout")
    print(report["tests"][-1], flush=True)


def check_trust_stores(ex, container, label, report):
    code = """
import hashlib, ssl
def anchors(path):
    ctx = ssl.create_default_context(cafile=path)
    result = {hashlib.sha256(der).hexdigest() for der in ctx.get_ca_certs(binary_form=True)}
    assert result, path + " has no CA certificates"
    return result

system = anchors("/etc/ssl/certs/ca-certificates.crt")
session = anchors("/data/ca/ca-bundle.crt")
mitmproxy = anchors("/data/ca/mitmproxy-ca-cert.pem")
assert session == system | mitmproxy, "session CA bundle must inherit system CAs and the session CA"
print("system and session CA inheritance verified")
"""
    ex.docker("exec", container, "/opt/venv/bin/python", "-c", code)
    report["tests"].append(label + "_system_and_session_ca_inheritance")


def check_keyless_cloakbrowser(ex, container):
    code = """
from importlib.metadata import version
from cloakbrowser.license import resolve_license_key
from cloakbrowser.config import get_chromium_version
assert resolve_license_key() is None, 'CloakBrowser acceptance must run without a license key'
print('keyless CloakBrowser', version('cloakbrowser'), 'Playwright', version('playwright'),
      'Chromium', get_chromium_version())
"""
    result = ex.docker("exec", container, "/opt/venv/bin/python", "-c", code)
    print(result.stdout.decode().strip(), flush=True)


def service_versions():
    root = Path(__file__).resolve().parents[1]
    python_version = next(
        line.removeprefix("ARG PYTHON_VERSION=").strip()
        for line in (root / "Dockerfile").read_text().splitlines()
        if line.startswith("ARG PYTHON_VERSION=")
    )
    project = tomllib.loads((root / "pyproject.toml").read_text())
    desktop_versions = dict(
        requirement.split("==", 1)
        for requirement in project["project"]["optional-dependencies"]["desktop"]
    )
    return {"python": python_version, "desktop": desktop_versions}


def check_service_python(ex, container, label, report):
    code = """
import importlib.metadata, json, pathlib, subprocess, sys
expected = json.loads(sys.argv[1])
managed = pathlib.Path(sys.executable).resolve()
assert sys.version.split()[0] == expected['python'], sys.version
base = pathlib.Path(sys.base_prefix)
assert base.is_relative_to('/opt/python'), base
assert {p.resolve() for p in pathlib.Path('/opt/python').glob('cpython-*') if p.is_dir()} == {base.resolve()}
assert pathlib.Path('/proc/1/exe').resolve() == managed, 'Supervisor uses a different interpreter'
assert b'/opt/venv/bin/supervisord' in pathlib.Path('/proc/1/cmdline').read_bytes().split(b'\\0')
workers = []
for process in pathlib.Path('/proc').glob('[0-9]*'):
    try:
        command = (process / 'cmdline').read_bytes().split(b'\\0')
        if b'/opt/venv/bin/websockify' in command:
            assert (process / 'exe').resolve(strict=True) == managed, 'websockify uses a different interpreter'
            workers.append(str(process))
    except FileNotFoundError:
        continue
assert workers, 'websockify process not found'
for name, version in expected['desktop'].items():
    package = importlib.metadata.distribution(name)
    assert package.version == version, (name, package.version)
    assert pathlib.Path(package.locate_file('')).is_relative_to('/opt/venv'), name
pid = subprocess.check_output(['/opt/venv/bin/supervisorctl', '-c', '/etc/supervisor/workbench.conf', 'pid'], text=True)
assert pid.strip() == '1', pid
system = pathlib.Path('/usr/bin/python3').resolve()
assert system.is_relative_to('/usr/bin'), system
prefix = subprocess.check_output(['/usr/bin/python3', '-c', 'import sys; print(sys.base_prefix)'], text=True).strip()
assert prefix == '/usr', prefix
print(json.dumps({'service_python': str(managed), 'websockify_processes': len(workers), 'system_python': str(system)}))
"""
    ex.docker("exec", container, "/opt/venv/bin/python", "-c", code, json.dumps(service_versions()))
    report["tests"].append(
        label + "_supervisor_and_websockify_use_managed_python_system_python_preserved"
    )
    print(report["tests"][-1], flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--ssh",
        action="store_true",
        help="also use an isolated loopback sshd and test image save/load",
    )
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--image", default=sessions.IMAGE)
    cloak = parser.add_mutually_exclusive_group()
    cloak.add_argument("--with-cloakbrowser", action="store_true", default=True)
    cloak.add_argument("--without-cloakbrowser", action="store_false", dest="with_cloakbrowser")
    args = parser.parse_args()
    created = []
    ssh_fixture = None
    report = {"tests": []}
    with tempfile.TemporaryDirectory(prefix="bw-runtime-") as directory:
        root = Path(directory)
        store = Store(root / "state")
        local = {"transport": "local"}
        local["runtime_home"] = runtime_home(local, root / "runtime-cache")
        store.add_target("local-test", local)
        try:
            session = sessions.start(store, "local-test", args.image, project=root)
            created.append(session)
            assert (
                sessions.browser_runtime(store, session["id"], "status")["cloakbrowser"]["status"]
                == "ready"
            )
            print("local session healthy; CloakBrowser cache prepared before startup", flush=True)
            ex = executor(local)
            container = session["container"]
            if args.with_cloakbrowser:
                check_keyless_cloakbrowser(ex, container)
            check_service_python(ex, container, "local", report)
            check_iv8(ex, container, "local", report)
            check_trust_stores(ex, container, "local", report)
            token = json.loads(ex.docker("exec", container, "cat", "/data/secrets.json").stdout)[
                "mitm"
            ]
            base = f"http://127.0.0.1:{session['ports']['gateway']}/mitmweb"
            with (
                patch.dict(os.environ, {"MITMPROXY_WEB_PASSWORD": token}),
                MitmwebClient(base) as client,
            ):
                assert isinstance(client.state(), dict)
                client.set_options({})  # No-op update verifies XSRF through the prefix.

                async def check_updates():
                    async with connect(
                        websocket_url(base),
                        additional_headers=client.headers,
                        proxy=None,
                        open_timeout=5,
                    ) as connection:
                        assert connection.response.status_code == 101

                asyncio.run(check_updates())
            report["tests"].append("gateway_prefixed_client_http_xsrf_and_websocket")
            ca_before = ex.docker(
                "exec", container, "sha256sum", "/data/ca/mitmproxy-ca-cert.pem"
            ).stdout.split()[0]
            profile_hashes = {}
            browsers = ["chromium", *(["cloakbrowser"] if args.with_cloakbrowser else [])]
            for browser in browsers:
                url = "https://example.com/?bw-smoke=" + browser
                sessions.browser_open(store, session["id"], url, browser)
                result = sessions.capture_command(
                    store,
                    session["id"],
                    ["wait", "~u bw-smoke=" + browser, "--timeout", "45", "--jsonl"],
                )
                if result.returncode:
                    raise RuntimeError(
                        result.stderr.decode()
                        + ex.docker("exec", container, "cat", "/data/browser.log").stdout.decode()
                    )
                flow = json.loads(result.stdout)
                assert flow["response"]["status_code"] == 200, flow
                sessions.browser_close(store, session["id"])
                assert (
                    ex.docker("exec", container, "test", "!", "-f", "/data/browser.pid").returncode
                    == 0
                )
                profile_hashes[browser] = ex.docker(
                    "exec", container, "sha256sum", f"/data/profiles/{browser}/Default/Preferences"
                ).stdout.split()[0]
                print(browser + " HTTPS capture and graceful close passed", flush=True)
                report["tests"].append(browser + "_https_200_and_close")
            output = root / "capture.har"
            export_capture(
                store,
                Namespace(
                    session=session["id"], output=output, filter="~d example.com", format="har"
                ),
            )
            har = json.loads(output.read_text())
            assert len(har["log"]["entries"]) >= len(browsers)
            capture_size = int(
                ex.docker("exec", container, "stat", "-c", "%s", "/data/captures/flows.mitm").stdout
            )
            session = sessions.recreate(store, session["id"])
            container = session["container"]
            check_service_python(ex, container, "recreated", report)
            ca_after = ex.docker(
                "exec", container, "sha256sum", "/data/ca/mitmproxy-ca-cert.pem"
            ).stdout.split()[0]
            assert ca_after == ca_before
            for browser, checksum in profile_hashes.items():
                assert (
                    ex.docker(
                        "exec",
                        container,
                        "sha256sum",
                        f"/data/profiles/{browser}/Default/Preferences",
                    ).stdout.split()[0]
                    == checksum
                )
            assert (
                int(
                    ex.docker(
                        "exec", container, "stat", "-c", "%s", "/data/captures/flows.mitm"
                    ).stdout
                )
                >= capture_size
            )
            report["tests"].extend(
                ["har_export_sha256", "recreate_preserves_ca_profiles_and_capture"]
            )
            print("HAR and CA persistence passed", flush=True)
            if args.ssh:
                from test_ssh_integration import SSHIntegrationTests

                ssh_fixture = SSHIntegrationTests
                ssh_fixture.setUpClass()
                remote = {
                    **ssh_fixture.ex.target,
                    # This loopback fixture checks local/SSH reuse on the same host.
                    "runtime_home": local["runtime_home"],
                    "project_dir": str(root / "remote-project"),
                }
                store.add_target("ssh-test", remote)
                remote_session = sessions.start(store, "ssh-test", args.image, project=root)
                created.append(remote_session)
                rx = executor(remote)
                check_service_python(rx, remote_session["container"], "ssh", report)
                check_iv8(rx, remote_session["container"], "ssh", report)
                check_trust_stores(rx, remote_session["container"], "ssh", report)
                if args.with_cloakbrowser:
                    check_keyless_cloakbrowser(rx, remote_session["container"])
                    installed = sessions.browser_runtime(store, remote_session["id"], "install")[
                        "cloakbrowser"
                    ]
                    assert installed["reused"], installed
                    report["tests"].append("ssh_reuses_host_cache_across_project_sessions")
                assert Path(remote_session["storage"]["data"], "session.json").is_file()
                assert Path(root, "sessions", remote_session["id"], "session.json").is_file()
                rx.docker(
                    "exec",
                    remote_session["container"],
                    "curl",
                    "-fsS",
                    "-x",
                    "http://127.0.0.1:8080",
                    "https://example.com/?bw-smoke=ssh",
                )
                export_capture(
                    store,
                    Namespace(
                        session=remote_session["id"],
                        output=root / "ssh.har",
                        filter="~d example.com",
                        format="har",
                    ),
                )
                assert (
                    json.loads((root / "ssh.har").read_text())["log"]["entries"][0]["response"][
                        "status"
                    ]
                    == 200
                )
                assert remote_session["storage"]["data"] != session["storage"]["data"]
                info = sessions.status(store, remote_session["id"])
                with socket.socket() as probe:
                    probe.bind(("127.0.0.1", 0))
                    tunnel_port = probe.getsockname()[1]
                tunnel = subprocess.Popen(
                    [
                        *rx.ssh_args(),
                        "-N",
                        "-o",
                        "ExitOnForwardFailure=yes",
                        "-L",
                        f"127.0.0.1:{tunnel_port}:127.0.0.1:{info['ports']['gateway']}",
                        "--",
                        remote["ssh_alias"],
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                try:
                    for _ in range(50):
                        try:
                            if tunnel.poll() is not None:
                                raise RuntimeError("SSH tunnel exited")
                            with urllib.request.urlopen(
                                f"http://127.0.0.1:{tunnel_port}/novnc/vnc.html", timeout=1
                            ) as response:
                                assert b"noVNC" in response.read()
                            break
                        except OSError:
                            time.sleep(0.1)
                    else:
                        raise RuntimeError("noVNC SSH tunnel did not become reachable")
                finally:
                    tunnel.terminate()
                    tunnel.wait(timeout=5)
                report["tests"].extend(
                    ["ssh_session_and_export", "ssh_novnc_tunnel", "session_volume_isolation"]
                )
                print("SSH session, export and noVNC tunnel passed", flush=True)
                archive = root / "image.tar"
                images.save(local, args.image, archive)
                images.load(remote, archive)
                report["tests"].append("image_save_ssh_load_sha256_and_id")
                print("image save/SSH load passed", flush=True)
            report["image"] = json.loads(ex.docker("image", "inspect", args.image).stdout)[0]["Id"]
            report["architecture"] = ex.inspect_host()["architecture"]
            args.report.write_text(json.dumps(report, indent=2) + "\n")
        finally:
            for session in created:
                session = store.session(session["id"])
                ex = executor(session["target"])
                sessions.owned_container(ex, session)
                ex.docker("stop", "--time", "20", session["container"], check=False)
                ex.docker("rm", session["container"])
                if session.get("volume"):
                    ex.docker("volume", "rm", session["volume"])
            if ssh_fixture is not None:
                ssh_fixture.tearDownClass()


if __name__ == "__main__":
    main()
