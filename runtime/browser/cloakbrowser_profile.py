"""Desktop profiles shared by the CloakBrowser capture launcher and demo."""

import argparse
from dataclasses import dataclass
import os
import platform


DEFAULT_TEST_URL = "https://www.browserscan.net/zh"


@dataclass(frozen=True)
class DesktopProfile:
    name: str
    platform: str
    seed: int
    memory_gb: int
    width: int
    height: int
    extra_args: tuple[str, ...] = ()

    def chromium_args(self, seed: int) -> list[str]:
        if not 1 <= seed <= 2_147_483_647:
            raise ValueError("--seed must be between 1 and 2147483647")
        return [
            f"--fingerprint={seed}",
            f"--fingerprint-platform={self.platform}",
            "--fingerprint-brand=Chrome",
            "--fingerprint-hardware-concurrency=8",
            f"--fingerprint-device-memory={self.memory_gb}",
            f"--fingerprint-screen-width={self.width}",
            f"--fingerprint-screen-height={self.height}",
            *self.extra_args,
            "--start-maximized",
        ]


WINDOWS = DesktopProfile(
    name="windows", platform="windows", seed=42617, memory_gb=8, width=1920, height=1080
)
MACOS = DesktopProfile(
    name="mba-m3-13",
    platform="macos",
    seed=54321,
    memory_gb=16,
    width=1470,
    height=956,
    extra_args=(
        "--fingerprint-platform-version=27.2.1",
        "--fingerprint-taskbar-height=25",
        "--fingerprint-noise=false",
        "--fingerprint-storage-quota=10240",
    ),
)


def add_fingerprint_options(parser: argparse.ArgumentParser) -> None:
    # Managed containers get the OS of their execution host from browserctl.
    host_os = os.environ.get("WORKBENCH_HOST_OS") or platform.system()
    profile = MACOS if host_os == "Darwin" else WINDOWS
    parser.set_defaults(profile=profile)
    parser.add_argument(
        "--seed",
        type=int,
        default=os.getenv("CLOAKBROWSER_FINGERPRINT_SEED", profile.seed),
        help="deterministic fingerprint seed; reuse it with the same profile",
    )
    parser.add_argument(
        "--locale", default=os.getenv("CLOAKBROWSER_LOCALE", "zh-CN"), help="BCP 47 browser locale"
    )
    parser.add_argument(
        "--timezone",
        default=os.getenv("CLOAKBROWSER_TIMEZONE", "Asia/Shanghai"),
        help="IANA timezone",
    )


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
