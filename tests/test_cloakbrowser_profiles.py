"""Check both CloakBrowser entry points without downloading or launching a browser."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

BROWSER = Path(__file__).resolve().parents[1] / "runtime" / "browser"
with patch.object(sys, "path", [str(BROWSER), *sys.path]):
    import cloakbrowser_fingerprint_demo as demo
    import cloakbrowser_mitm_capture as capture


class CloakBrowserProfileTests(unittest.TestCase):
    def test_non_mac_host_marker_keeps_windows_defaults_even_in_a_mac_process(self):
        expected = [
            "--fingerprint=42617",
            "--fingerprint-platform=windows",
            "--fingerprint-brand=Chrome",
            "--fingerprint-hardware-concurrency=8",
            "--fingerprint-device-memory=8",
            "--fingerprint-screen-width=1920",
            "--fingerprint-screen-height=1080",
            "--start-maximized",
        ]
        for launcher in (capture, demo):
            for host in ("Linux", "FreeBSD"):
                with (
                    self.subTest(launcher=launcher.__name__, host=host),
                    patch.dict(os.environ, {"WORKBENCH_HOST_OS": host}, clear=True),
                    patch("platform.system", return_value="Darwin"),
                ):
                    args = launcher.parse_args([])
                    self.assertEqual(
                        (args.seed, args.locale, args.timezone), (42617, "zh-CN", "Asia/Shanghai")
                    )
                    self.assertCountEqual(args.profile.chromium_args(args.seed), expected)

    def test_mac_target_uses_requested_defaults_inside_linux(self):
        expected = [
            "--fingerprint=54321",
            "--fingerprint-platform=macos",
            "--fingerprint-platform-version=27.2.1",
            "--fingerprint-brand=Chrome",
            "--fingerprint-hardware-concurrency=8",
            "--fingerprint-device-memory=16",
            "--fingerprint-screen-width=1470",
            "--fingerprint-screen-height=956",
            "--fingerprint-taskbar-height=25",
            "--fingerprint-noise=false",
            "--fingerprint-storage-quota=10240",
            "--start-maximized",
        ]
        for launcher in (capture, demo):
            with (
                self.subTest(launcher=launcher.__name__),
                patch.dict(os.environ, {"WORKBENCH_HOST_OS": "Darwin"}, clear=True),
                patch("platform.system", return_value="Linux"),
            ):
                args = launcher.parse_args([])
                self.assertEqual(args.profile.name, "mba-m3-13")
                self.assertEqual(
                    (args.seed, args.locale, args.timezone), (54321, "zh-CN", "Asia/Shanghai")
                )
                self.assertCountEqual(args.profile.chromium_args(args.seed), expected)

    def test_direct_launch_without_a_host_marker_uses_the_process_os(self):
        with patch.dict(os.environ, {}, clear=True):
            for system, seed in (("Darwin", 54321), ("Linux", 42617)):
                with self.subTest(system=system), patch("platform.system", return_value=system):
                    self.assertEqual(demo.parse_args([]).seed, seed)

    def test_existing_environment_and_cli_overrides_take_precedence(self):
        env = {
            "WORKBENCH_HOST_OS": "Darwin",
            "CLOAKBROWSER_FINGERPRINT_SEED": "123",
            "CLOAKBROWSER_LOCALE": "fr-FR",
            "CLOAKBROWSER_TIMEZONE": "Europe/Paris",
        }
        with patch.dict(os.environ, env, clear=True):
            for launcher in (capture, demo):
                with self.subTest(launcher=launcher.__name__):
                    args = launcher.parse_args([])
                    self.assertEqual(
                        (args.seed, args.locale, args.timezone), (123, "fr-FR", "Europe/Paris")
                    )
                    args = launcher.parse_args(
                        ["--seed", "456", "--locale", "en-GB", "--timezone", "UTC"]
                    )
                    self.assertEqual((args.seed, args.locale, args.timezone), (456, "en-GB", "UTC"))
                    flags = args.profile.chromium_args(args.seed)
                    self.assertIn("--fingerprint=456", flags)
                    self.assertIn("--fingerprint-platform=macos", flags)
