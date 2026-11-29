"""Opt-in browser check: run inside an isolated Workbench container."""

import json
import argparse
import re
from pathlib import Path
import sys
import subprocess
import base64
import io
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from playwright.sync_api import expect, sync_playwright
from mitmproxy import connection, http
from mitmproxy.io import FlowWriter
from http_fingerprint_fixture import ZSTD_BODY, ZSTD_FRAMES


def internal_url(url, port):
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, f"127.0.0.1:{port}", parts.path, parts.query, parts.fragment))


def check_navigation_credentials(browser, base):
    context = browser.new_context()
    try:
        page = context.new_page()
        page.goto(base + "/")
        desktop = page.locator("#novnc-link")
        capture = page.locator("#mitmweb-link")
        vnc = page.locator("#vnc-password")
        token = page.locator("#mitm-token")
        dialog = page.locator("#credentials-dialog")
        for link in (desktop, capture):
            expect(link).to_be_hidden()
            assert link.get_attribute("href") is None

        # One manually supplied credential unlocks just its tool, in this page only.
        password = "a +&%#=!"
        page.locator("#credentials-open").click()
        vnc.fill(password)
        page.locator("#credentials-save").click()
        expect(desktop).to_be_visible()
        href = urlsplit(desktop.get_attribute("href"))
        assert href.netloc == urlsplit(base).netloc and href.path == "/novnc/vnc.html"
        assert parse_qs(href.fragment) == {"password": [password]} and "+" not in href.fragment
        assert "password" not in parse_qs(href.query)
        assert capture.get_attribute("href") is None
        assert not urlsplit(page.url).fragment

        # Stub only the popup destination so invented credentials never reach a service.
        context.route("**/mitmweb/**", lambda route: route.fulfill(status=200, body="fixture"))
        page.locator("#mitmweb-unlock").click()
        expect(vnc).to_be_hidden()
        expect(token).to_be_focused()
        example_token = "test +/&%#="
        token.fill(example_token)
        with page.expect_popup() as popup:
            page.locator("#credentials-save").click()
        target = popup.value
        target.wait_for_load_state()
        address = urlsplit(target.url)
        assert address.netloc == urlsplit(base).netloc and address.path == "/mitmweb/"
        assert parse_qs(address.query) == {"token": [example_token]}
        target.close()
        expect(dialog).to_be_hidden()
        assert urlsplit(desktop.get_attribute("href")) == href
        assert page.evaluate("localStorage.length + sessionStorage.length") == 0
        assert page.url == base + "/"

        # Loading a different card discards stale manual and fragment credentials.
        page.evaluate("(value) => location.hash = value", urlencode({"mitm": "card +token"}))
        expect(desktop).to_be_hidden()
        assert desktop.get_attribute("href") is None
        assert parse_qs(urlsplit(capture.get_attribute("href")).query) == {"token": ["card +token"]}
        page.locator("#novnc-unlock").click()
        expect(token).to_be_hidden()
        expect(vnc).to_be_focused()
        vnc.fill("discard")
        page.locator("#credentials-close").click()
        expect(dialog).to_be_hidden()
        expect(desktop).to_be_hidden()
        page.evaluate("location.hash = ''")
        expect(capture).to_be_hidden()
        assert capture.get_attribute("href") is None
    finally:
        context.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--external",
        action="store_true",
        help="use actual client URLs; healthchecks run by the caller",
    )
    parser.add_argument(
        "--screenshots", type=Path, help="optional directory for navigation preview screenshots"
    )
    parser.add_argument("--expected-novnc-title", help="expected title after noVNC connects")
    parser.add_argument("--expected-mitmweb-title", help="expected mitmweb login and home title")
    args = parser.parse_args()
    # Input is the actual `browserctl session ui` result, supplied through stdin.
    links = json.load(sys.stdin)
    novnc = links["novnc"] if args.external else internal_url(links["novnc"], 7070)
    mitmweb = links["mitmweb"] if args.external else internal_url(links["mitmweb"], 7070)
    home = links["home"] if args.external else internal_url(links["home"], 7070)
    base = urlunsplit((*urlsplit(mitmweb)[:2], "", "", ""))
    mitmweb_home = base + "/mitmweb/"
    report = {"tests": []}
    # Regression: the old TCP-only probe blacklisted localhost after five checks.
    for _ in range(0 if args.external else 20):
        subprocess.run(["/opt/workbench/healthcheck"], check=True, capture_output=True)
    if not args.external:
        report["tests"].append("twenty_healthchecks_before_vnc_authentication")
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            executable_path="/usr/bin/chromium",
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage", "--no-proxy-server"],
        )
        try:
            check_navigation_credentials(browser, base)
            report["tests"].append("navigation_manual_credentials_partial_and_replaced_fragment")
            context = browser.new_context(
                viewport={"width": 1360, "height": 970},
                permissions=["clipboard-read", "clipboard-write"],
            )
            page = context.new_page()
            assert page.goto(home).status == 200
            assert page.title() == "环境导航 · Browser Workbench"
            assert page.locator("#cdp-address").input_value() == base
            assert page.locator("#origin").inner_text() == base
            desktop_link = page.locator("#novnc-link").get_attribute("href")
            capture_link = page.locator("#mitmweb-link").get_attribute("href")
            for actual, expected in [(desktop_link, novnc), (capture_link, mitmweb)]:
                a, e = urlsplit(actual), urlsplit(expected)
                assert a[:3] == e[:3]
                assert parse_qs(a.query) == parse_qs(e.query)
                assert parse_qs(a.fragment) == parse_qs(e.fragment)
            # DOM assertions work under strict CSP; wait_for_function evaluates a
            # string inside the page and newer Chromium can correctly reject it.
            expect(page.locator("#cdp-status")).to_have_attribute(
                "data-state", "waiting", timeout=30000
            )
            if args.screenshots:
                args.screenshots.mkdir(parents=True, exist_ok=True)
                page.screenshot(
                    path=str(args.screenshots / "navigation-desktop.png"), full_page=True
                )
            page.set_viewport_size({"width": 390, "height": 844})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            if args.screenshots:
                page.screenshot(
                    path=str(args.screenshots / "navigation-mobile.png"), full_page=True
                )
            # A deterministic response exercises readiness changes without controlling
            # a user browser from the navigation page.
            page.route(
                "**/json/version",
                lambda route: route.fulfill(
                    json={
                        "Browser": "fixture",
                        "webSocketDebuggerUrl": "ws://fixture/devtools/browser/id",
                    }
                ),
            )
            page.reload()
            expect(page.locator("#cdp-status")).to_have_attribute(
                "data-state", "ready", timeout=30000
            )
            page.locator("#copy-cdp").click()
            assert page.evaluate("navigator.clipboard.readText()") == base
            assert page.evaluate("localStorage.length + sessionStorage.length") == 0
            page.route("**/json/version", lambda route: route.fulfill(status=502, body=""))
            page.reload()
            expect(page.locator("#cdp-status")).to_have_attribute(
                "data-state", "waiting", timeout=30000
            )
            report["tests"].append(
                "navigation_authenticated_links_clipboard_responsive_and_cdp_states"
            )
            # Exercise the actual navigation button and the full noVNC handshake.
            with page.expect_popup() as popup:
                page.locator("#novnc-link").click()
            page = popup.value
            expect(page.locator("html")).to_have_class(
                re.compile(r"\bnoVNC_connected\b"), timeout=30000
            )
            context.close()

            context = browser.new_context()
            page = context.new_page()
            response = page.goto(novnc)
            assert response.status == 200
            expect(page.locator("html")).to_have_class(
                re.compile(r"\bnoVNC_connected\b"), timeout=30000
            )
            if args.expected_novnc_title is not None:
                expect(page).to_have_title(args.expected_novnc_title, timeout=10000)
                report["novnc_title"] = page.title()
            state = page.evaluate("""async () => {
                const { default: UI } = await import('/novnc/app/ui.js');
                return {connected: document.documentElement.classList.contains('noVNC_connected'),
                        scale: UI.rfb.scaleViewport};
            }""")
            assert state == {"connected": True, "scale": True}, state
            assert not page.locator("#noVNC_credentials_dlg").is_visible()
            page.screenshot(path="/tmp/oneclick-novnc.png")
            report["tests"].append("novnc_cold_browser_autoconnect_password_fragment_scale")
            context.close()

            context = browser.new_context()
            page = context.new_page()
            assert page.goto(mitmweb_home + "?token=incorrect").status == 403
            assert page.evaluate("async () => (await fetch('/mitmweb/flows')).status") == 403
            report["tests"].append("mitmweb_invalid_token_rejected")
            context.close()

            observe_websockets = """window.__bwSockets = [];
                const Original = window.WebSocket;
                window.WebSocket = class extends Original {
                    constructor(...args) {
                        super(...args); window.__bwSockets.push(this);
                        this.addEventListener('open', () => document.documentElement.setAttribute('data-bw-socket-open', '1'));
                    }
                };"""
            context = browser.new_context()
            context.add_init_script(observe_websockets)
            page = context.new_page()
            assert page.goto(home).status == 200
            with page.expect_popup() as popup:
                page.locator("#mitmweb-link").click()
            page = popup.value
            expect(page.locator("#mitmproxy > *").first).to_be_attached(timeout=30000)
            expect(page.locator("html")).to_have_attribute(
                "data-bw-socket-open", "1", timeout=30000
            )
            assert page.evaluate("async () => (await fetch('/mitmweb/flows')).status") == 200
            report["tests"].append("mitmweb_cold_browser_token_login_ui_api_websocket")
            context.close()

            context = browser.new_context()
            context.add_init_script(observe_websockets)
            page = context.new_page()
            page_errors = []
            page.on("pageerror", lambda error: page_errors.append(str(error)))
            login = page.goto(mitmweb_home)
            assert login.status == 403
            assert login.headers["x-frame-options"] == "DENY"
            assert "default-src 'self'" in login.headers["content-security-policy"]
            expect(page.get_by_role("heading", name="403 Authentication Required")).to_be_visible()
            if args.expected_mitmweb_title is not None:
                expect(page).to_have_title(args.expected_mitmweb_title)
            login_title = page.title()
            assert any(cookie["name"] == "_mitmproxy_xsrf" for cookie in context.cookies())
            page.locator('input[name="token"]').fill(parse_qs(urlsplit(mitmweb).query)["token"][0])
            with page.expect_response(
                lambda response: response.request.method == "POST" and response.url == mitmweb_home
            ) as form:
                page.locator('form input[type="submit"]').click()
            assert form.value.status == 200
            assert any(
                cookie["name"].startswith("mitmproxy-auth-")
                and cookie["httpOnly"]
                and cookie["sameSite"] == "Strict"
                for cookie in context.cookies()
            )
            expect(page.locator("#mitmproxy > *").first).to_be_attached(timeout=30000)
            if args.expected_mitmweb_title is not None:
                expect(page).to_have_title(args.expected_mitmweb_title)
                report["tests"].append("mitmweb_login_and_home_titles_match_gateway_port")
            report["mitmweb_titles"] = {"login": login_title, "home": page.title()}
            expect(page.locator("html")).to_have_attribute(
                "data-bw-socket-open", "1", timeout=30000
            )
            assert page.evaluate("async () => (await fetch('/mitmweb/flows')).status") == 200
            assert page.evaluate(
                "window.__bwSockets.some(socket => new URL(socket.url).pathname === '/mitmweb/updates')"
            )
            assert (
                page.evaluate("""async () => {
                const token = document.cookie.split('; ').find(value => value.startsWith('_mitmproxy_xsrf='))?.split('=')[1];
                return (await fetch('/mitmweb/options', {method: 'PUT', headers: {'Content-Type': 'application/json', 'X-XSRFToken': decodeURIComponent(token)}, body: '{}'})).status;
            }""")
                == 200
            )
            page.screenshot(path="/tmp/oneclick-mitmweb.png")
            report["tests"].append("mitmweb_form_login_cookie_xsrf_api_and_websocket")
            flow = http.HTTPFlow(
                connection.Client(peername=("127.0.0.1", 1234), sockname=("127.0.0.1", 8080)),
                connection.Server(address=("mitmweb-zstd.example", 443)),
            )
            flow.request = http.Request.make("GET", "https://mitmweb-zstd.example/compat")
            flow.response = http.Response.make(
                200, b"", {"content-type": "application/json", "content-encoding": "zstd"}
            )
            flow.response.raw_content = ZSTD_FRAMES
            flow.response.headers["content-length"] = str(len(ZSTD_FRAMES))
            dump = io.BytesIO()
            FlowWriter(dump).add(flow)
            imported = page.evaluate(
                """async ({dump,id}) => {
                const token = document.cookie.split('; ').find(value => value.startsWith('_mitmproxy_xsrf='))?.split('=')[1];
                const bytes = Uint8Array.from(atob(dump), c => c.charCodeAt(0));
                const form = new FormData(); form.append('file', new Blob([bytes]), 'synthetic.mitm');
                const upload = await fetch('/mitmweb/flows/dump', {method:'POST', headers:{'X-XSRFToken':decodeURIComponent(token)}, body:form});
                const response = await fetch('/mitmweb/flows/' + id + '/response/content.data');
                return {upload:upload.status,download:response.status,body:await response.text()};
            }""",
                {"dump": base64.b64encode(dump.getvalue()).decode(), "id": flow.id},
            )
            assert imported == {"upload": 200, "download": 200, "body": ZSTD_BODY.decode()}, (
                imported
            )
            # The table must receive the new flow over its live WebSocket;
            # no page reload or direct DOM injection is used to display it.
            expect(page.get_by_text("mitmweb-zstd.example", exact=False).first).to_be_visible(
                timeout=30000
            )
            assert not page_errors, page_errors
            report["tests"].append("mitmweb_live_zstd_flow_upload_table_and_decoded_download")
            assert page.goto(mitmweb_home).status == 200
            assert page.evaluate("async () => (await fetch('/mitmweb/flows')).status") == 200
            report["tests"].append("mitmweb_cookie_auth_without_token_after_login")
            context.close()
        finally:
            browser.close()
    report["status"] = "passed"
    Path("/tmp/oneclick-browser-report.json").write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
