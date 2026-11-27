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

from cloakbrowser_profile import DEFAULT_TEST_URL, add_fingerprint_options, read_visible_fingerprint


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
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
    add_fingerprint_options(parser)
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
    return parser.parse_args(argv)


def main() -> None:
    args = parse_args()
    from cloakbrowser import launch_persistent_context

    args.profile_dir.mkdir(parents=True, exist_ok=True)

    print(f"profile: {args.profile_dir}")
    print(f"fingerprint profile: {args.profile.name}")
    print(f"fingerprint seed: {args.seed}")
    print(f"target: {args.url}")
    print(f"locale/timezone: {args.locale} / {args.timezone}")
    print(f"proxy: {'configured' if args.proxy else 'none'}")

    context = launch_persistent_context(
        args.profile_dir,
        headless=args.headless,
        proxy=args.proxy,
        args=args.profile.chromium_args(args.seed),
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
