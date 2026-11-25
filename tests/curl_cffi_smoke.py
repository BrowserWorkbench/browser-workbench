"""Local/SSH HTTP and WSS through direct, transparent CONNECT and capture routes."""

import argparse
import json
from pathlib import Path
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from browser_workbench import http_client, rpc, sessions
from browser_workbench.config import Store
from browser_workbench.executor import executor
from smoke_cache import runtime_home
from test_ssh_integration import SSHIntegrationTests
from http_fingerprint_fixture import ZSTD_BODY


def check(target, label, image, checks, backend="curl_cffi"):
    with tempfile.TemporaryDirectory(prefix="bw-curl-session-") as directory:
        root = Path(directory)
        store = Store(root / "state")
        target = {
            **target,
            "project_dir": str(root / "remote"),
            "runtime_home": runtime_home(target, root / "cache"),
        }
        store.add_target(label, target)
        ex = executor(target)
        session = sessions.start(store, label, image, project=root)
        container = session["container"]
        try:
            assert not rpc.control(store, session["id"], "status").get("running", False)
            fixture_modules = ["http_fingerprint_fixture.py"]
            if backend == "curl_cffi":
                fixture_modules.extend(["http_proxy_fixture.py", "curl_websocket_fixture.py"])
            for name in fixture_modules:
                ex.docker(
                    "exec",
                    "-i",
                    container,
                    "/opt/venv/bin/python",
                    "-c",
                    "import pathlib,sys; p=pathlib.Path(sys.argv[1]); "
                    "p.parent.mkdir(exist_ok=True); p.write_bytes(sys.stdin.buffer.read())",
                    "/tmp/bw-http-fixtures/" + name,
                    input=(ROOT / "tests" / name).read_bytes(),
                )

            def start_fixture(name, ready, *arguments):
                ex.docker(
                    "exec",
                    "-d",
                    container,
                    "/opt/venv/bin/python",
                    "/tmp/bw-http-fixtures/" + name,
                    *arguments,
                )
                for _ in range(100):
                    status = ex.docker("exec", container, "cat", ready, check=False)
                    if status.returncode == 0:
                        return json.loads(status.stdout)
                    time.sleep(0.1)
                raise AssertionError(name + " did not start")

            fixture = start_fixture(
                "http_fingerprint_fixture.py",
                "/data/test-http-fixture/ready.json",
                "--directory",
                "/data/test-http-fixture",
            )
            if backend == "curl_cffi":
                proxy = start_fixture(
                    "http_proxy_fixture.py",
                    "/data/test-http-proxy.json",
                    "--ready",
                    "/data/test-http-proxy.json",
                )
                websocket = start_fixture(
                    "curl_websocket_fixture.py",
                    "/data/test-ws-fixture/ready.json",
                    "--directory",
                    "/data/test-ws-fixture",
                )
            profiles = http_client.control(store, session["id"], "profiles", backend=backend)
            if backend == "curl_cffi":
                assert profiles["curl_cffi_version"] == "0.17.0" and len(profiles["profiles"]) == 47
            else:
                assert (
                    profiles["requests_go_version"] == "1.0.10b1"
                    and len(profiles["profiles"]) == 24
                ), profiles
                assert profiles["native"]["source"] == "upstream-release-package"
                assert not profiles["native"]["protocol_reporting"]
            checks.append(label + "_community_profiles_without_updates")
            config = root / "private-request.json"

            def request(spec, parse_json=True):
                config.write_text(json.dumps({"backend": backend, "url": fixture["url"], **spec}))
                result = http_client.control(store, session["id"], "request", config)
                assert result["ok"], result
                raw = ex.docker("exec", container, "cat", result["output_dir"] + "/body.bin").stdout
                # This endpoint serves only synthetic fixture data. Preserve the
                # proxy's failure reason instead of losing it during cleanup.
                assert result["http_success"], (result, raw.decode(errors="replace"))
                body = json.loads(raw) if parse_json else raw
                return result, body

            direct, observed = request({"verify": fixture["ca"], "route": "direct"})
            assert observed["alpn"] == "h2"
            if backend == "curl_cffi":
                assert direct["actual_http_version"] == "V2_0"
            else:
                assert direct["actual_http_version"] is None and not direct["protocol_reported"]
            assert direct["profile_resolved"] == (
                "chrome152" if backend == "curl_cffi" else "TLS_CHROME_LATEST"
            )
            checks.append(label + "_bound_target_direct_tls_http2")
            if backend == "curl_cffi":
                tunneled, tunnel_observed = request(
                    {"verify": fixture["ca"], "route": "proxy", "proxy": proxy["url"]}
                )
                assert tunneled["origin_tls_fingerprint"] == "depends-on-proxy-interception"
                for field in ("ja3n", "alpn", "http2_settings", "headers"):
                    assert observed[field] == tunnel_observed[field], (
                        field,
                        observed,
                        tunnel_observed,
                    )
                checks.append(label + "_explicit_connect_preserves_tls_http2")
            # Only configure this disposable proxy to trust the synthetic upstream CA.
            script = """import json,os
from pathlib import Path
from browser_workbench.mitmclient import MitmwebClient
os.environ['MITMPROXY_WEB_PASSWORD']=json.load(open('/data/secrets.json'))['mitm']
certificates=[Path('/data/test-http-fixture/fixture.crt')]
if Path('/data/test-ws-fixture/fixture.crt').exists():
    certificates.append(Path('/data/test-ws-fixture/fixture.crt'))
Path('/data/test-fixture-cas.pem').write_bytes(b''.join(p.read_bytes() for p in certificates))
with MitmwebClient('http://127.0.0.1:8081') as client:
    client.set_options({'ssl_verify_upstream_trusted_ca':'/data/test-fixture-cas.pem'})
"""
            ex.docker("exec", container, "/opt/venv/bin/python", "-c", script)
            intercepted, upstream = request({"route": "capture"})
            assert (
                intercepted["origin_tls_fingerprint"] == "mitmproxy"
                and intercepted["tls_verification"]
            )
            assert observed["ja3n"] != upstream["ja3n"]
            flows = sessions.capture_command(
                store, session["id"], ["wait", "~d localhost", "--timeout", "10", "--jsonl"]
            )
            assert flows.returncode == 0
            checks.append(label + "_capture_visible_and_origin_tls_changes")
            if backend == "curl_cffi":
                for ws_client, prefix, expected_tunnels in (
                    ("curl_cffi", "/ws", 2),
                    ("websockets", "/websockets", 3),
                ):
                    ws_label = label if ws_client == "curl_cffi" else label + "_websockets"

                    def ws_request(path, ca, selected_proxy=None):
                        script = """import faulthandler,json,sys
faulthandler.dump_traceback_later(30, exit=True)
sys.path.insert(0, '/tmp/bw-http-fixtures')
from curl_websocket_fixture import exchange, exchange_websockets
run = exchange if sys.argv[4] == "curl_cffi" else exchange_websockets
print(json.dumps(run(sys.argv[1], sys.argv[2], sys.argv[3] or None)))
"""
                        result = ex.docker(
                            "exec",
                            container,
                            "/opt/venv/bin/python",
                            "-c",
                            script,
                            websocket["url"] + path,
                            ca,
                            selected_proxy or "",
                            ws_client,
                            stream_stderr=True,
                        )
                        return json.loads(result.stdout)

                    ws_direct = ws_request(prefix + "-direct", websocket["ca"])
                    assert ws_direct["alpn"] == "http/1.1"
                    checks.append(ws_label + "_verified_wss_text_binary_fragment_close")
                    ws_tunneled = ws_request(prefix + "-proxy", websocket["ca"], proxy["url"])
                    assert ws_direct["ja3n"] == ws_tunneled["ja3n"]
                    assert ws_direct["alpn"] == ws_tunneled["alpn"]
                    checks.append(ws_label + "_explicit_connect_wss_preserves_tls")
                    ws_captured = ws_request(
                        prefix + "-capture",
                        "/data/ca/mitmproxy-ca-cert.pem",
                        "http://127.0.0.1:8080",
                    )
                    assert ws_direct["ja3n"] != ws_captured["ja3n"]
                    script = """import json,os,sys,time
from pathlib import Path
sys.path.insert(0, '/tmp/bw-http-fixtures')
from curl_websocket_fixture import BINARY_MESSAGE,CLOSE_REASON,TEXT_MESSAGE
prefix=sys.argv[1]
from browser_workbench.mitmclient import MitmwebClient
os.environ['MITMPROXY_WEB_PASSWORD']=json.load(open('/data/secrets.json'))['mitm']
with MitmwebClient('http://127.0.0.1:8081') as client:
    for _ in range(100):
        matches=[f for f in client.parsed_flows() if f.request.path == prefix + '-capture' and f.websocket]
        if matches and matches[-1].websocket.timestamp_end is not None:
            break
        time.sleep(0.05)
    else:
        raise AssertionError('Completed captured WebSocket flow not found')
    flow=matches[-1]
    assert flow.response.status_code == 101
    ws=flow.websocket
    sent=[(int(m.type),m.content) for m in ws.messages if m.from_client]
    received=[(int(m.type),m.content) for m in ws.messages if not m.from_client]
    expected=[(1,TEXT_MESSAGE.encode()),(2,BINARY_MESSAGE)]
    assert sent == expected, sent
    assert received[1:] == expected, received
    assert (ws.close_code,ws.close_reason,ws.closed_by_client) == (1000,CLOSE_REASON.decode(),True)
records=json.loads(Path('/data/test-ws-fixture/observations.json').read_text())
assert {r['path'] for r in records if r['path'].startswith(prefix + '-')} == {prefix + '-direct',prefix + '-proxy',prefix + '-capture'}, records
assert all((r['close_code'],r['close_reason']) == (1000,CLOSE_REASON.decode()) for r in records)
for _ in range(100):
    tunnels=json.loads(Path('/data/test-http-proxy.requests.json').read_text())
    if len(tunnels) == int(sys.argv[2]):
        break
    time.sleep(0.05)
assert len(tunnels) == int(sys.argv[2]) and all(t['method'] == 'CONNECT' and t['connected'] for t in tunnels), tunnels
"""
                    ex.docker(
                        "exec",
                        container,
                        "/opt/venv/bin/python",
                        "-c",
                        script,
                        prefix,
                        str(expected_tunnels),
                    )
                    checks.append(ws_label + "_capture_wss_text_binary_close_frames")
                for fault_route, ca, selected_proxy in (
                    ("direct", websocket["ca"], ""),
                    ("proxy", websocket["ca"], proxy["url"]),
                    ("capture", "/data/ca/mitmproxy-ca-cert.pem", "http://127.0.0.1:8080"),
                ):
                    for phase in ("before", "after"):
                        script = """import faulthandler,json,sys
faulthandler.dump_traceback_later(3, exit=True)
from pathlib import Path
from urllib.parse import urlsplit
sys.path.insert(0, '/tmp/bw-http-fixtures')
from curl_websocket_fixture import exchange_websockets
path = urlsplit(sys.argv[1]).path
def seen():
    return sum(r['path'] == path for r in json.loads(Path('/data/test-ws-fixture/observations.json').read_text()))
baseline = seen()
try:
    exchange_websockets(sys.argv[1], sys.argv[2], sys.argv[3] or None, timeout=.25)
except TimeoutError:
    assert seen() > baseline, 'Fault peer was not reached'
    print(json.dumps({'timeout_handled': True}))
else:
    raise AssertionError('Incomplete TLS record did not cause a timeout')
"""
                        result = ex.docker(
                            "exec",
                            container,
                            "/opt/venv/bin/python",
                            "-c",
                            script,
                            websocket["url"] + "/stall-tls-" + phase + "-upgrade",
                            ca,
                            selected_proxy,
                            stream_stderr=True,
                        )
                        assert json.loads(result.stdout)["timeout_handled"]
                        checks.append(
                            label
                            + "_websockets_"
                            + fault_route
                            + "_tls_"
                            + phase
                            + "_timeout_cleanup"
                        )
            for route in ("direct", "capture"):
                selected = {"route": route}
                if route == "direct":
                    selected["verify"] = fixture["ca"]
                result, body = request(
                    {**selected, "url": fixture["url"] + "/zstd"}, parse_json=False
                )
                assert body == ZSTD_BODY and not result["body_truncated"], result
                checks.append(label + "_" + route + "_zstd_multiframe_decoded")
                result, body = request(
                    {**selected, "url": fixture["url"] + "/zstd-large", "max_body_bytes": 111},
                    parse_json=False,
                )
                assert (
                    body == b"x" * 111 and result["body_bytes"] == 111 and result["body_truncated"]
                ), result
                checks.append(label + "_" + route + "_zstd_decoded_body_limit")
            # Verify mitmproxy itself decodes the captured wire representation,
            # independently of the selected HTTP client's decoder.
            script = """import json,os
from browser_workbench.mitmclient import MitmwebClient
os.environ['MITMPROXY_WEB_PASSWORD']=json.load(open('/data/secrets.json'))['mitm']
with MitmwebClient('http://127.0.0.1:8081') as client:
    matches=[f for f in client.parsed_flows() if f.request.path == '/zstd']
    assert matches and matches[-1].response.headers['content-encoding'] == 'zstd'
    assert json.loads(matches[-1].response.content)['message'] == 'workbench-zstd-fixture'
"""
            ex.docker("exec", container, "/opt/venv/bin/python", "-c", script)
            checks.append(label + "_mitmproxy_decodes_captured_zstd")
            result, _ = request({"verify": fixture["ca"], "method": "POST", "json": {"value": 42}})
            assert result["body_bytes"] > 0
            checks.append(label + "_post_response_persisted_in_project")
            status = rpc.control(store, session["id"], "status")
            assert status.get("service") == "stopped", status
            assert (
                ex.docker("exec", container, "test", "!", "-e", "/data/rpc/access.json").returncode
                == 0
            )
            assert ex.docker("exec", container, "/opt/workbench/healthcheck").returncode == 0
            checks.append(label + "_existing_services_healthy_rpc_stays_off")
            if backend == "requests-go":
                from browser_workbench import environment

                card = environment.collect(store, session["id"])
                assert card["environment"]["http_go_client"]["version"] == "1.0.10b1"
                assert "requests-go" in card["markdown"]
                assert (
                    http_client.control(store, session["id"], "profiles")["backend"] == "curl_cffi"
                )
                checks.append(label + "_environment_inventory_and_curl_default_preserved")
        finally:
            try:
                sessions.stop(store, session["id"])
            finally:
                ex.docker("rm", session["container_id"], check=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--ssh", action="store_true")
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    checks = []
    check({"transport": "local"}, "local", args.image, checks)
    if args.ssh:
        SSHIntegrationTests.setUpClass()
        try:
            check(SSHIntegrationTests.ex.target, "ssh", args.image, checks)
        finally:
            SSHIntegrationTests.tearDownClass()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    report = {"status": "passed", "tests": checks, "image": args.image}
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report))


if __name__ == "__main__":
    main()
