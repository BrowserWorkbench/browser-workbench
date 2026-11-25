"""Launch a fingerprinted CloakBrowser through the local mitmproxy.

The browser stays open until SIGINT/SIGTERM by default, uses a persistent
profile, and exposes a loopback-only Chrome DevTools Protocol endpoint for
Codex automation. Network capture itself is handled by the repository's
mitmweb instance at http://127.0.0.1:8080 inside the container.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from cloakbrowser import launch_persistent_context

from cloakbrowser_fingerprint_demo import (
    DEFAULT_SEED,
    DEFAULT_TEST_URL,
    fingerprint_args,
    read_visible_fingerprint,
)


DEFAULT_PROXY = "http://127.0.0.1:8080"
DEFAULT_DEBUG_ADDRESS = "127.0.0.1"
DEFAULT_DEBUG_PORT = 9222
DEFAULT_PID_FILE = Path("/tmp/cloakbrowser-mitm-capture.pid")


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    default_profile = Path("/data/profiles/cloakbrowser")
    parser = argparse.ArgumentParser(
        description=(
            "Open a fingerprinted CloakBrowser through the local mitmproxy "
            "and expose a CDP debugging endpoint."
        )
    )
    parser.add_argument(
        "--url",
        default=os.getenv("CLOAKBROWSER_URL", DEFAULT_TEST_URL),
        help=f"page to open (default: {DEFAULT_TEST_URL})",
    )
    parser.add_argument(
        "--profile-dir",
        type=Path,
        default=Path(os.getenv("CLOAKBROWSER_PROFILE_DIR", default_profile)),
        help="persistent Chromium profile directory",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=int(os.getenv("CLOAKBROWSER_FINGERPRINT_SEED", DEFAULT_SEED)),
        help="deterministic fingerprint seed; reuse it with the same profile",
    )
    parser.add_argument(
        "--locale",
        default=os.getenv("CLOAKBROWSER_LOCALE", "zh-CN"),
        help="BCP 47 browser locale",
    )
    parser.add_argument(
        "--timezone",
        default=os.getenv("CLOAKBROWSER_TIMEZONE", "Asia/Shanghai"),
        help="IANA timezone",
    )
    parser.add_argument(
        "--proxy",
        default=os.getenv("CLOAKBROWSER_PROXY") or DEFAULT_PROXY,
        help=f"HTTP/SOCKS5 proxy (default: {DEFAULT_PROXY})",
    )
    parser.add_argument(
        "--debug-address",
        default=os.getenv("CLOAKBROWSER_DEBUG_ADDRESS", DEFAULT_DEBUG_ADDRESS),
        help=(
            "CDP listen address; keep the default loopback binding unless the "
            "container port is deliberately protected"
        ),
    )
    parser.add_argument(
        "--debug-port",
        type=int,
        default=int(os.getenv("CLOAKBROWSER_DEBUG_PORT", str(DEFAULT_DEBUG_PORT))),
        help=f"CDP port, or 0 to disable it (default: {DEFAULT_DEBUG_PORT})",
    )
    parser.add_argument(
        "--pid-file",
        type=Path,
        default=Path(os.getenv("CLOAKBROWSER_PID_FILE", DEFAULT_PID_FILE)),
        help=f"PID file used for graceful shutdown (default: {DEFAULT_PID_FILE})",
    )
    parser.add_argument(
        "--hold-seconds",
        type=int,
        default=int(os.getenv("CLOAKBROWSER_HOLD_SECONDS", "0")),
        help="seconds to stay open; 0 waits until SIGINT or SIGTERM",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="run without a visible noVNC window",
    )
    args = parser.parse_args(argv)

    if not 0 <= args.debug_port <= 65_535:
        parser.error("--debug-port must be between 0 and 65535")
    if args.hold_seconds < 0:
        parser.error("--hold-seconds must be zero or greater")
    return args


def _safe_proxy_label(proxy: str) -> str:
    """Return a printable proxy URL without credentials."""
    parsed = urlsplit(proxy)
    if not parsed.hostname:
        return "configured"
    host = parsed.hostname
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    if parsed.port is not None:
        host = f"{host}:{parsed.port}"
    return urlunsplit((parsed.scheme, host, parsed.path, parsed.query, ""))


def _debug_probe_host(address: str) -> str:
    if address in {"0.0.0.0", "::", "[::]"}:
        return "127.0.0.1"
    host = address.strip("[]")
    return f"[{host}]" if ":" in host else host


def wait_for_debug_endpoint(address: str, port: int, timeout: float = 10.0) -> dict:
    """Wait for Chromium's CDP discovery endpoint and return its metadata."""
    host = _debug_probe_host(address)
    endpoint = f"http://{host}:{port}/json/version"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + timeout
    last_error: Exception | None = None

    while time.monotonic() < deadline:
        try:
            with opener.open(endpoint, timeout=1) as response:
                return json.load(response)
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            last_error = exc
            time.sleep(0.2)

    raise RuntimeError(f"CDP endpoint did not become ready at {endpoint}: {last_error}")


def _write_pid_file(path: Path) -> None:
    path = path.expanduser()
    if path.exists():
        try:
            existing_pid = int(path.read_text(encoding="utf-8").strip())
            os.kill(existing_pid, 0)
        except (OSError, ValueError):
            pass
        else:
            raise RuntimeError(f"capture process {existing_pid} is already using PID file {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{os.getpid()}\n", encoding="utf-8")


def _remove_owned_pid_file(path: Path) -> None:
    try:
        if path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink()
    except (FileNotFoundError, OSError):
        pass


def main() -> None:
    args = parse_args()
    profile_dir = args.profile_dir.expanduser().resolve()
    pid_file = args.pid_file.expanduser()
    profile_dir.mkdir(parents=True, exist_ok=True)
    _write_pid_file(pid_file)

    stop_event = threading.Event()

    def request_shutdown(signum: int, _frame: object) -> None:
        print(f"received signal {signum}; closing CloakBrowser...", flush=True)
        stop_event.set()

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)

    browser_args = [*fingerprint_args(args.seed), "--disable-quic"]
    if args.debug_port:
        browser_args.extend(
            [
                f"--remote-debugging-address={args.debug_address}",
                f"--remote-debugging-port={args.debug_port}",
                "--remote-allow-origins=*",
            ]
        )

    print(f"pid: {os.getpid()} ({pid_file})")
    print(f"profile: {profile_dir}")
    print(f"fingerprint seed: {args.seed}")
    print(f"target: {args.url}")
    print(f"locale/timezone: {args.locale} / {args.timezone}")
    print(f"proxy: {_safe_proxy_label(args.proxy)}")

    context = None
    try:
        context = launch_persistent_context(
            profile_dir,
            headless=args.headless,
            proxy=args.proxy,
            args=browser_args,
            locale=args.locale,
            timezone=args.timezone,
            humanize=True,
        )

        if args.debug_port:
            debug_state = wait_for_debug_endpoint(args.debug_address, args.debug_port)
            probe_host = _debug_probe_host(args.debug_address)
            print(
                f"CDP ready: http://{probe_host}:{args.debug_port} "
                f"({debug_state.get('Browser', 'unknown browser')})"
            )
        else:
            print("CDP: disabled")

        page = context.pages[0] if context.pages else context.new_page()
        page.goto(args.url, wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(2_000)

        print(f"title: {page.title()}")
        print("browser-visible fingerprint:")
        print(json.dumps(read_visible_fingerprint(page), ensure_ascii=False, indent=2))
        print("capture is running; send SIGINT or SIGTERM to stop", flush=True)

        timeout = args.hold_seconds if args.hold_seconds else None
        stop_event.wait(timeout=timeout)
    finally:
        try:
            if context is not None:
                context.close()
        finally:
            _remove_owned_pid_file(pid_file)


if __name__ == "__main__":
    main()
