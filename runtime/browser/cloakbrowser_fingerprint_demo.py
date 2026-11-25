"""Launch CloakBrowser with a coherent, deterministic desktop fingerprint.

The demo is intended for fingerprint QA against public detection pages. It uses
CloakBrowser's Chromium-level fingerprint flags instead of injecting JavaScript.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

from cloakbrowser import launch_persistent_context


DEFAULT_TEST_URL = "https://www.browserscan.net/zh"
DEFAULT_SEED = 42617
DEFAULT_SCREEN = {"width": 1920, "height": 1080}


def parse_args() -> argparse.Namespace:
    default_profile = Path(__file__).with_name("profiles") / "cloakbrowser-demo"
    parser = argparse.ArgumentParser(
        description="Open a public fingerprint test with a spoofed desktop identity."
    )
    parser.add_argument(
        "--url",
        default=os.getenv("FINGERPRINT_TEST_URL", DEFAULT_TEST_URL),
        help=f"fingerprint test URL (default: {DEFAULT_TEST_URL})",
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
        default=os.getenv("CLOAKBROWSER_PROXY"),
        help="optional HTTP/SOCKS5 proxy; CLOAKBROWSER_PROXY is safer for secrets",
    )
    parser.add_argument(
        "--hold-seconds",
        type=int,
        default=int(os.getenv("CLOAKBROWSER_HOLD_SECONDS", "120")),
        help="seconds to leave the detection page open",
    )
    parser.add_argument(
        "--headless",
        action="store_true",
        help="run without a visible VNC window",
    )
    return parser.parse_args()


def fingerprint_args(seed: int) -> list[str]:
    """Return one internally consistent Windows desktop identity."""
    if not 1 <= seed <= 2_147_483_647:
        raise ValueError("--seed must be between 1 and 2147483647")

    return [
        f"--fingerprint={seed}",
        "--fingerprint-platform=windows",
        "--fingerprint-brand=Chrome",
        "--fingerprint-hardware-concurrency=8",
        "--fingerprint-device-memory=8",
        f"--fingerprint-screen-width={DEFAULT_SCREEN['width']}",
        f"--fingerprint-screen-height={DEFAULT_SCREEN['height']}",
        "--start-maximized",
    ]


def read_visible_fingerprint(page) -> dict:
    """Read the browser-facing values that a detection page can observe."""
    return page.evaluate(
        """() => {
            const canvas = document.createElement('canvas');
            const gl = canvas.getContext('webgl');
            const debug = gl && gl.getExtension('WEBGL_debug_renderer_info');
            return {
                userAgent: navigator.userAgent,
                platform: navigator.platform,
                language: navigator.language,
                languages: navigator.languages,
                hardwareConcurrency: navigator.hardwareConcurrency,
                deviceMemory: navigator.deviceMemory ?? null,
                webdriver: navigator.webdriver,
                plugins: navigator.plugins.length,
                timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
                screen: {
                    width: screen.width,
                    height: screen.height,
                    availWidth: screen.availWidth,
                    availHeight: screen.availHeight,
                    colorDepth: screen.colorDepth,
                },
                viewport: {
                    innerWidth: window.innerWidth,
                    innerHeight: window.innerHeight,
                    outerWidth: window.outerWidth,
                    outerHeight: window.outerHeight,
                    devicePixelRatio: window.devicePixelRatio,
                },
                webgl: debug ? {
                    vendor: gl.getParameter(debug.UNMASKED_VENDOR_WEBGL),
                    renderer: gl.getParameter(debug.UNMASKED_RENDERER_WEBGL),
                } : null,
            };
        }"""
    )


def main() -> None:
    args = parse_args()
    args.profile_dir.mkdir(parents=True, exist_ok=True)

    print(f"profile: {args.profile_dir}")
    print(f"fingerprint seed: {args.seed}")
    print(f"target: {args.url}")
    print(f"locale/timezone: {args.locale} / {args.timezone}")
    print(f"proxy: {'configured' if args.proxy else 'none'}")

    context = launch_persistent_context(
        args.profile_dir,
        headless=args.headless,
        proxy=args.proxy,
        args=fingerprint_args(args.seed),
        locale=args.locale,
        timezone=args.timezone,
        humanize=True,
    )

    try:
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(args.url, wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(5_000)

        print(f"title: {page.title()}")
        print("browser-visible fingerprint:")
        print(json.dumps(read_visible_fingerprint(page), ensure_ascii=False, indent=2))

        if args.hold_seconds > 0:
            print(f"keeping the page open for {args.hold_seconds} seconds...")
            time.sleep(args.hold_seconds)
    finally:
        context.close()


if __name__ == "__main__":
    main()
