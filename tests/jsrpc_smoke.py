"""Opt-in tests of optional function exports on local Docker and loopback SSH."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from unittest.mock import patch
from websockets.asyncio.client import connect

from browser_workbench import access, environment, rpc, sessions, storage
from browser_workbench.config import Store
from browser_workbench.executor import executor
from smoke_cache import NONROOT_OWNER, nonroot_storage, runtime_home, start_with_first_download

FIXTURE = r"""
from http.server import BaseHTTPRequestHandler, HTTPServer
import datetime, ipaddress, ssl, threading, time
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        body=(b'<html><title>RPC fixture</title><body>fixture<iframe src="/frame"></iframe></body></html>'
              if self.path == "/main" else b'<html><title>Strict RPC fixture</title><body>strict fixture</body></html>')
        self.send_response(200)
        self.send_header("Content-Type","text/html")
        self.send_header("Content-Security-Policy", "default-src 'none'; script-src 'none'; connect-src 'none'; frame-src 'self'")
        self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)
http=HTTPServer(('127.0.0.1',19080),Handler)
key=rsa.generate_private_key(public_exponent=65537,key_size=2048)
ca=x509.load_pem_x509_certificate(Path('/data/ca/mitmproxy-ca-cert.pem').read_bytes())
ca_key=serialization.load_pem_private_key(Path('/data/ca/mitmproxy-ca.pem').read_bytes(),None)
now=datetime.datetime.now(datetime.timezone.utc)
cert=(x509.CertificateBuilder().subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,'localhost')]))
 .issuer_name(ca.subject).public_key(key.public_key()).serial_number(x509.random_serial_number())
 .not_valid_before(now-datetime.timedelta(minutes=1)).not_valid_after(now+datetime.timedelta(days=1))
 .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1')),x509.DNSName('localhost')]),False)
 .sign(ca_key,hashes.SHA256()))
Path('/tmp/rpc-fixture.key').write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
Path('/tmp/rpc-fixture.crt').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
https=HTTPServer(('127.0.0.1',19081),Handler)
ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);ctx.load_cert_chain('/tmp/rpc-fixture.crt','/tmp/rpc-fixture.key')
https.socket=ctx.wrap_socket(https.socket,server_side=True)
threading.Thread(target=http.serve_forever,daemon=True).start()
https.serve_forever()
"""
SOURCE = """({
 value: params => params.value,
 sum: async params => { await new Promise(r=>setTimeout(r,20)); return params.a+params.b; },
 error: () => { throw new Error("fixture-error"); },
 big: () => 1n,
 title: () => ({title:document.title,url:location.href}),
 slow: async () => { await new Promise(r=>setTimeout(r,2000)); window.rpcSlowCompleted=true; return 42; }
})"""


def check(ok, label, report):
    assert ok, label
    report["tests"].append(label)
    print(label, flush=True)


def request(base, method, route, payload=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(
        base + route,
        method=method,
        headers=headers,
        data=json.dumps(payload).encode() if payload is not None else None,
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            req, timeout=35
        ) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, json.load(exc)


def exercise(target, label, image, report, nonroot=False):
    with tempfile.TemporaryDirectory(prefix="bw-rpc-") as directory:
        root = Path(directory)
        target = {
            **target,
            "project_dir": str(root / "remote"),
            "runtime_home": runtime_home(
                target, root / "runtime", owner=NONROOT_OWNER if nonroot else None
            ),
        }
        store = Store(root / "state")
        store.add_target(label, target)
        ex = executor(target)
        tunnel = None

        def owner(*args, **kwargs):
            return nonroot_storage(*prepare(*args, **kwargs))

        prepare = storage.prepare
        try:
            with patch(
                "browser_workbench.sessions.storage.prepare",
                side_effect=owner if nonroot else prepare,
            ):
                if nonroot:
                    session = start_with_first_download(
                        store, label, image, project=root, owner=NONROOT_OWNER
                    )
                    report["tests"].append(
                        "nonroot_first_cloakbrowser_download_from_official_source"
                    )
                else:
                    session = sessions.start(store, label, image, project=root)
            sid, container = session["id"], session["container"]
            check(
                rpc.control(store, sid, "status")["service"] == "stopped",
                label + "_disabled_by_default",
                report,
            )
            check(
                ex.docker("exec", container, "test", "!", "-e", "/data/rpc", check=False).returncode
                == 0,
                label + "_no_rpc_state_at_normal_start",
                report,
            )
            ex.docker("exec", "-d", container, "python3", "-c", FIXTURE)
            # Only this disposable proxy trusts our synthetic HTTPS server's CA.
            # CloakBrowser proxies loopback requests; Chromium may bypass them.
            configured = sessions.capture_command(
                store, sid, ["set", "ssl_verify_upstream_trusted_ca", "/data/ca/ca-bundle.crt"]
            )
            assert configured.returncode == 0, configured.stderr
            for _ in range(50):
                if (
                    ex.docker(
                        "exec",
                        container,
                        "curl",
                        "-fsS",
                        "http://127.0.0.1:19080/frame",
                        check=False,
                    ).returncode
                    == 0
                ):
                    break
                time.sleep(0.1)
            port = session["ports"]["gateway"]
            if target["transport"] == "ssh":
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", 0))
                    port = listener.getsockname()[1]
                tunnel = subprocess.Popen(
                    access.tunnel_command(ex, session, port, session["ports"]["gateway"]),
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                time.sleep(0.3)
            base = f"http://127.0.0.1:{port}/jsrpc/api"

            def cdp(page_id, method, params=None):
                async def exchange():
                    async with connect(
                        f"ws://127.0.0.1:{port}/devtools/page/{page_id}", proxy=None, open_timeout=5
                    ) as channel:
                        await channel.send(
                            json.dumps({"id": 1, "method": method, "params": params or {}})
                        )
                        while True:
                            message = json.loads(await asyncio.wait_for(channel.recv(), 5))
                            if message.get("id") == 1:
                                assert "error" not in message, message
                                return message["result"]

                return asyncio.run(exchange())

            for browser in ["chromium", *([] if nonroot else ["cloakbrowser"])]:
                sessions.browser_open(store, sid, "https://127.0.0.1:19081/main", browser)
                for _ in range(80):
                    try:
                        pages = json.loads(
                            ex.docker(
                                "exec", container, "curl", "-fsS", "http://127.0.0.1:9222/json/list"
                            ).stdout
                        )
                        page = next(
                            p
                            for p in pages
                            if p["type"] == "page"
                            and p["url"].startswith("https://127.0.0.1:19081/")
                        )
                        break
                    except (StopIteration, ValueError, RuntimeError):
                        time.sleep(0.2)
                else:
                    raise AssertionError("browser page missing")
                for _ in range(60):
                    title = cdp(
                        page["id"],
                        "Runtime.evaluate",
                        {"expression": "document.title", "returnByValue": True},
                    )
                    if title["result"].get("value") == "RPC fixture":
                        break
                    time.sleep(0.1)
                assert title["result"]["value"] == "RPC fixture", title
                check(
                    rpc.control(store, sid, "status")["service"] == "stopped",
                    label + "_" + browser + "_ordinary_browsing_keeps_rpc_off",
                    report,
                )
                started = rpc.control(store, sid, "start")
                if started.get("service") != "running":
                    print(json.dumps(started), flush=True)
                    print(
                        ex.docker("logs", "--tail", "50", container).stdout.decode(
                            errors="replace"
                        ),
                        flush=True,
                    )
                    print(
                        ex.docker(
                            "exec", container, "sh", "-c", "cat /data/rpc/logs/*.log", check=False
                        ).stdout.decode(errors="replace"),
                        flush=True,
                    )
                check(
                    started.get("service") == "running",
                    label + "_" + browser + "_explicit_start",
                    report,
                )
                attached = rpc.control(store, sid, "attach", target_id=page["id"])
                assert attached.get("ok"), attached
                client = attached["binding"]["client_id"]
                duplicate = rpc.control(store, sid, "attach", target_id=page["id"])
                assert duplicate["reused"] and duplicate["binding"]["client_id"] == client, (
                    duplicate
                )
                registered = rpc.control(store, sid, "register", client_id=client, source=SOURCE)
                assert registered.get("ok"), registered
                for value in [42, False, None, {"nested": [1, "x"]}]:
                    result = rpc.control(
                        store, sid, "call", client_id=client, name="value", params={"value": value}
                    )
                    assert result.get("ok") and result["result"] == value, result
                check(True, label + "_" + browser + "_https_strict_csp_json_values", report)
                with ThreadPoolExecutor(max_workers=2) as pool:
                    results = list(
                        pool.map(
                            lambda n: rpc.control(
                                store,
                                sid,
                                "call",
                                client_id=client,
                                name="sum",
                                params={"a": n, "b": 1},
                            ),
                            [10, 20],
                        )
                    )
                assert [r["result"] for r in results] == [11, 21], results
                for action in ["error", "big"]:
                    result = rpc.control(store, sid, "call", client_id=client, name=action)
                    assert not result["ok"] and result["error"]["code"] == "ActionError", result
                check(True, label + "_" + browser + "_async_serial_calls_and_errors", report)
                endpoint = rpc.endpoint(store, sid, client, "value")
                code, result = request(
                    base,
                    "POST",
                    "/call",
                    {"client_id": client, "name": "value", "params": {"value": 99}},
                    endpoint["token"],
                )
                assert code == 200 and result["result"] == 99, (code, result)
                assert request(base, "GET", "/clients", token=endpoint["token"])[0] == 401
                assert (
                    request(
                        base,
                        "POST",
                        "/call",
                        {"client_id": client, "name": "title"},
                        endpoint["token"],
                    )[0]
                    == 401
                )
                assert (
                    request(base, "POST", "/call", {"client_id": client, "name": "value"})[0] == 401
                )
                check(True, label + "_" + browser + "_gateway_scoped_credentials", report)
                caller = root / (browser + "-caller.py")
                rpc.export_caller(store, sid, client, "value", caller)
                env = {
                    **os.environ,
                    "BROWSER_WORKBENCH_RPC_URL": base,
                    "BROWSER_WORKBENCH_RPC_TOKEN": endpoint["token"],
                }
                output = subprocess.check_output(
                    ["python3", str(caller)], input=b'{"value":123}', env=env
                )
                assert json.loads(output)["result"] == 123
                card = environment.collect(store, sid)
                assert card["environment"]["rpc"]["service"] == "running"
                assert "jsrpc" in card["environment"]["access"]["links"]
                check(True, label + "_" + browser + "_caller_and_environment_card", report)
                tree = cdp(page["id"], "Page.getFrameTree")["frameTree"]
                frame = tree["childFrames"][0]["frame"]["id"]
                child = rpc.control(store, sid, "attach", target_id=page["id"], frame_id=frame)
                assert child.get("ok"), child
                child_id = child["binding"]["client_id"]
                assert rpc.control(store, sid, "register", client_id=child_id, source=SOURCE)["ok"]
                child_value = rpc.control(store, sid, "call", client_id=child_id, name="title")
                main_value = rpc.control(store, sid, "call", client_id=client, name="title")
                assert child_value["result"]["url"].endswith("/frame"), child_value
                assert main_value["result"]["url"].endswith("/main"), main_value
                assert rpc.control(store, sid, "detach", client_id=child_id)["ok"]
                check(True, label + "_" + browser + "_exact_frame_isolation", report)
                timed_out = rpc.control(
                    store, sid, "call", client_id=client, name="slow", timeout=1
                )
                assert not timed_out["ok"] and timed_out["error"]["code"] == "CdpTimeout", timed_out
                assert not rpc.control(store, sid, "call", client_id=client, name="value")["ok"]
                time.sleep(1.2)
                value = cdp(
                    page["id"],
                    "Runtime.evaluate",
                    {"expression": "window.rpcSlowCompleted === true", "returnByValue": True},
                )
                assert value["result"]["value"] is True, value
                check(
                    True,
                    label + "_" + browser + "_timeout_is_uncertain_and_does_not_kill_page_js",
                    report,
                )
                rebound = rpc.control(store, sid, "attach", target_id=page["id"])
                assert rebound["ok"], rebound
                current = rebound["binding"]["client_id"]
                assert (
                    current != client
                    and rpc.control(store, sid, "register", client_id=current, source=SOURCE)["ok"]
                )
                cdp(page["id"], "Page.navigate", {"url": "https://127.0.0.1:19081/frame"})
                for _ in range(30):
                    current_state = next(
                        c
                        for c in rpc.control(store, sid, "clients")["clients"]
                        if c["client_id"] == current
                    )
                    if current_state["state"] == "stale":
                        break
                    time.sleep(0.1)
                assert current_state["state"] == "stale", current_state
                assert not rpc.control(store, sid, "call", client_id=current, name="title")["ok"]
                value = cdp(
                    page["id"], "Runtime.evaluate", {"expression": "21*2", "returnByValue": True}
                )
                assert value["result"]["value"] == 42
                check(
                    True,
                    label + "_" + browser + "_navigation_invalidates_export_and_cdp_still_works",
                    report,
                )
                # Detach must not close the page or restore the exported connection.
                assert rpc.control(store, sid, "detach", client_id=client)["ok"]
                assert not rpc.control(store, sid, "call", client_id=client, name="value").get("ok")
                pages_after = json.loads(
                    ex.docker(
                        "exec", container, "curl", "-fsS", "http://127.0.0.1:9222/json/list"
                    ).stdout
                )
                assert any(p["id"] == page["id"] for p in pages_after)
                check(True, label + "_" + browser + "_detach_preserves_browser", report)
                assert rpc.control(store, sid, "stop")["service"] == "stopped"
                sessions.browser_close(store, sid)
            before = Path(session["storage"]["data"]) / "rpc/results"
            assert list(before.glob("*.json"))
            ex.docker(
                "exec",
                container,
                "python3",
                "-c",
                "from pathlib import Path; Path('/data/rpc/config.yaml').write_text('BasicListen: \"0.0.0.0:12080\"\\n')",
            )
            denied = ex.docker(
                "exec",
                container,
                "/opt/venv/bin/supervisorctl",
                "-c",
                "/etc/supervisor/workbench.conf",
                "start",
                "jsrpc-core",
                check=False,
            )
            assert denied.returncode != 0
            assert rpc.control(store, sid, "status")["service"] == "stopped"
            ex.docker("exec", container, "/opt/workbench/healthcheck")
            check(True, label + "_invalid_rpc_config_fails_closed_without_harming_capture", report)
            session = sessions.recreate(store, sid)
            check(
                rpc.control(store, sid, "status")["service"] == "stopped"
                and bool(list(before.glob("*.json"))),
                label + "_recreate_preserves_exports_without_enabling_rpc",
                report,
            )
        finally:
            if tunnel:
                tunnel.terminate()
                tunnel.wait(timeout=5)
            for record in store.list_sessions():
                data = sessions.owned_container(ex, record)
                if data["State"]["Running"]:
                    sessions.stop(store, record["id"])
                ex.docker("rm", record["container_id"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--image", default=sessions.IMAGE)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--ssh", action="store_true")
    parser.add_argument("--nonroot", action="store_true")
    args = parser.parse_args()
    report = {"tests": [], "image": args.image}
    exercise(
        {"transport": "local"},
        "nonroot" if args.nonroot else "local",
        args.image,
        report,
        args.nonroot,
    )
    if args.ssh:
        from test_ssh_integration import SSHIntegrationTests

        SSHIntegrationTests.setUpClass()
        try:
            exercise(SSHIntegrationTests.ex.target, "ssh", args.image, report)
        finally:
            SSHIntegrationTests.tearDownClass()
    args.report.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
