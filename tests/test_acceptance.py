import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from smoke_cache import CACHE_ENV, NONROOT_OWNER, runtime_home


ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("acceptance_runner", ROOT / "scripts/acceptance.py")
acceptance = importlib.util.module_from_spec(spec)
spec.loader.exec_module(acceptance)


class AcceptanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name) / "reports"

    def runner(self):
        return acceptance.Acceptance("fixture:tested", self.folder)

    def test_image_options_are_rejected_before_any_docker_operation(self):
        with patch.object(acceptance.subprocess, "check_output") as run:
            for image in ["--privileged", "name;touch /tmp/sentinel", "bad\nname"]:
                with self.subTest(image=image), self.assertRaises(ValueError):
                    acceptance.Acceptance(image, self.folder)
            run.assert_not_called()
        self.assertFalse(self.folder.exists())

    def test_retagged_image_cannot_mix_results_in_one_acceptance(self):
        runner = self.runner()
        metadata = {"Id": "sha256:first", "Os": "linux", "Architecture": "amd64"}
        with patch.object(
            acceptance.subprocess, "check_output", return_value=json.dumps([metadata])
        ):
            runner.verify_image()
        metadata["Id"] = "sha256:other"
        with patch.object(
            acceptance.subprocess, "check_output", return_value=json.dumps([metadata])
        ):
            with self.assertRaisesRegex(ValueError, "image changed"):
                runner.verify_image()

    def test_failed_child_is_recorded_and_cannot_be_reused_as_passed(self):
        runner = self.runner()
        report = self.folder / "gateway.json"

        def failed_fixture(stage):
            report.write_text('{"status":"failed"}')
            report.chmod(0o600)
            raise subprocess.CalledProcessError(9, ["fixture"])

        with (
            patch.object(runner, "verify_image"),
            patch.object(runner, "execute", side_effect=failed_fixture),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                runner.stage("gateway")
        state = json.loads((self.folder / "acceptance-state.json").read_text())
        self.assertEqual(state["stages"]["gateway"]["status"], "failed")
        for name in ("gateway.json", "gateway.log", "acceptance-state.json"):
            self.assertEqual((self.folder / name).stat().st_mode & 0o777, 0o644)
        with self.assertRaisesRegex(ValueError, "already recorded"):
            runner.stage("gateway")

    def test_default_entrypoint_dispatches_the_complete_stage_list(self):
        runner = self.runner()
        with (
            patch.object(acceptance, "Acceptance", return_value=runner) as create,
            patch.object(runner, "dispatch") as dispatch,
            patch.object(
                sys,
                "argv",
                ["acceptance.py", "--image", runner.image, "--report-dir", str(self.folder)],
            ),
        ):
            self.assertEqual(acceptance.main(), 0)
        self.assertEqual(
            [call.args[0] for call in dispatch.call_args_list], list(acceptance.STAGES)
        )
        cache = create.call_args.kwargs["cache_dir"]
        self.assertFalse(cache.is_relative_to(self.folder))
        self.assertFalse(cache.exists())

    def test_cache_falls_outside_report_dir_and_cleans_after_failure(self):
        self.folder.mkdir()
        with (
            patch.object(acceptance.tempfile, "gettempdir", return_value=str(self.folder)),
            self.assertRaisesRegex(ValueError, "fixture failure"),
            acceptance.acceptance_cache(self.folder) as cache,
        ):
            self.assertFalse(cache.is_relative_to(self.folder))
            (cache / "binary").write_bytes(b"fixture")
            raise ValueError("fixture failure")
        self.assertFalse(cache.exists())

    def test_unprivileged_cache_cleanup_elevates_only_for_its_temp_tree(self):
        parent = Path(self.temp.name)
        with (
            patch.object(acceptance.tempfile, "gettempdir", return_value=str(parent)),
            patch.object(acceptance.shutil, "rmtree", side_effect=PermissionError) as remove,
            patch.object(acceptance.os, "geteuid", return_value=1000),
            patch.object(acceptance.subprocess, "run") as sudo,
            acceptance.acceptance_cache(self.folder) as cache,
        ):
            self.assertEqual(cache.parent, parent)
        remove.assert_called_once_with(cache)
        args = sudo.call_args.args[0]
        self.assertEqual(args[:3], ["sudo", "--", sys.executable])
        self.assertEqual(args[-1], str(cache))

    def test_standalone_ignores_inherited_batch_cache(self):
        with patch.dict(os.environ, {CACHE_ENV: str(self.folder / "elsewhere")}):
            self.assertNotIn(CACHE_ENV, self.runner().environment)

    def test_smokes_share_the_batch_cache_without_mixing_transports_or_owners(self):
        local, ssh = {"transport": "local"}, {"transport": "ssh"}
        fallback = self.folder / "standalone"
        with patch.dict(os.environ, {CACHE_ENV: ""}):
            self.assertEqual(runtime_home(local, fallback), str(fallback))
        cache = self.folder / "batch"
        with (
            patch.dict(os.environ, {CACHE_ENV: str(cache)}),
            patch("smoke_cache.os.getuid", return_value=123),
            patch("smoke_cache.os.getgid", return_value=456),
            patch("smoke_cache.executor") as connect,
        ):
            connect.return_value.run.return_value.stdout = b"321 654\n"
            self.assertEqual(runtime_home(local, fallback), str(cache / "local-123-456"))
            self.assertEqual(
                runtime_home(local, self.folder / "other"), str(cache / "local-123-456")
            )
            self.assertEqual(runtime_home(ssh, fallback), str(cache / "ssh-321-654"))
            self.assertEqual(
                runtime_home(local, fallback, owner=NONROOT_OWNER), str(cache / "local-65532-65532")
            )

    def test_audit_stage_records_extraction_and_launcher_errors_without_blocking(self):
        for failure in ("extract", "launcher"):
            with self.subTest(failure=failure):
                runner = acceptance.Acceptance("fixture:tested", self.folder / failure)
                error = subprocess.CalledProcessError(7, [failure])
                with (
                    patch.object(runner, "verify_image"),
                    patch.object(
                        runner, "docker", side_effect=error if failure == "extract" else None
                    ) as docker,
                    patch.object(
                        runner, "run", side_effect=error if failure == "launcher" else None
                    ) as run,
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    runner.stage("audit")
                self.assertEqual(runner.state["stages"]["audit"]["status"], "passed")
                report = acceptance.read_summary("python", runner.folder / "python-audit.json")
                self.assertEqual(report["status"], "error")
                self.assertEqual(report["exit_code"], 7)
                self.assertIsNone(report["known_vulnerabilities"])
                self.assertIsNone(report["packages_audited"])
                docker.assert_called_once()
                if failure == "extract":
                    run.assert_not_called()
                else:
                    command = run.call_args.args[0]
                    self.assertEqual(
                        command[:3],
                        [sys.executable, str(ROOT / "scripts/dependency_audit.py"), "python"],
                    )
                    self.assertEqual(
                        command[3:],
                        [
                            "--requirements",
                            str(runner.folder / "python-requirements.txt"),
                            "--report",
                            str(runner.folder / "python-audit.json"),
                        ],
                    )

    def test_dependency_consistency_failure_still_blocks_acceptance(self):
        runner = self.runner()
        with (
            patch.object(runner, "verify_image"),
            patch.object(
                runner,
                "docker",
                side_effect=subprocess.CalledProcessError(9, ["uv", "pip", "check"]),
            ) as docker,
            patch.object(runner, "native") as native,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                runner.stage("dependencies")
        self.assertEqual(runner.state["stages"]["dependencies"]["status"], "failed")
        arguments = docker.call_args.args
        self.assertIn("uv", arguments)
        self.assertEqual(arguments[-4:], ("pip", "check", "--python", "/opt/venv/bin/python"))
        native.assert_not_called()

    def test_base_os_reports_pending_changes_and_propagates_apt_failures(self):
        fixture = Path(self.temp.name) / "base os"
        fixture.mkdir()
        os_release = fixture / "os-release"
        os_release.write_text("ID=debian\nVERSION_ID=13\nVERSION_CODENAME=trixie\n")
        debian_version = fixture / "debian_version"
        debian_version.write_text("13.0\n")
        script = acceptance.BASE_OS.replace("/etc/os-release", shlex.quote(str(os_release)))
        script = script.replace("/etc/debian_version", shlex.quote(str(debian_version)))
        commands = fixture / "bin"
        commands.mkdir()
        for name in ("node", "npm", "uv", "caddy"):
            command = commands / name
            command.write_text("#!/bin/sh\nprintf '%s\\n' 'fixture runtime version'\n")
            command.chmod(0o755)
        apt_get = commands / "apt-get"
        apt_get.write_text(
            """#!/bin/sh
printf '%s\\n' "$*" >> "$APT_CALL_LOG"
case "$#:$*" in
    1:update) exit "$APT_UPDATE_EXIT" ;;
    '2:-s dist-upgrade')
        printf '%s' "$APT_SIMULATION_REPORT"
        exit "$APT_SIMULATE_EXIT"
        ;;
    *) exit 97 ;;
esac
"""
        )
        apt_get.chmod(0o755)
        report = "Reading package lists...\nInst fixture [1.0] (2.0 Debian:13/stable)\nRemv old-package [1.0]\n"
        calls = fixture / "apt-calls.txt"
        for update_exit, simulate_exit in ((0, 0), (23, 0), (0, 29)):
            with self.subTest(update_exit=update_exit, simulate_exit=simulate_exit):
                calls.write_text("")
                result = subprocess.run(
                    ["sh", "-ec", script],
                    env={
                        **os.environ,
                        "PATH": str(commands) + os.pathsep + os.environ.get("PATH", os.defpath),
                        "APT_CALL_LOG": str(calls),
                        "APT_UPDATE_EXIT": str(update_exit),
                        "APT_SIMULATE_EXIT": str(simulate_exit),
                        "APT_SIMULATION_REPORT": report,
                    },
                    capture_output=True,
                    text=True,
                    timeout=5,
                )
                self.assertEqual(result.returncode, update_exit or simulate_exit, result.stderr)
                self.assertEqual(
                    calls.read_text().splitlines(),
                    ["update"] if update_exit else ["update", "-s dist-upgrade"],
                )
                if result.returncode == 0:
                    self.assertIn(report, result.stdout)

    def test_only_root_fixtures_use_sudo_and_reload_child_results(self):
        cache = Path(self.temp.name) / "shared-cache"
        runner = acceptance.Acceptance("fixture:tested", self.folder, cache_dir=cache)
        self.assertEqual(runner.environment[CACHE_ENV], str(cache))
        acceptance.write_json(runner.state_path, runner.state)

        def child(command, **kwargs):
            self.assertEqual(
                command[:4], ["sudo", "--", sys.executable, str(ROOT / "scripts/acceptance.py")]
            )
            self.assertEqual(
                command[4:8], ["--image", runner.image, "--report-dir", str(self.folder)]
            )
            self.assertEqual(command[8:10], ["--cloak-cache", str(cache)])
            self.assertEqual(kwargs, {"cwd": ROOT, "check": True})
            name = command[-1]
            self.assertEqual(command[-2], "--stage")
            state = json.loads(runner.state_path.read_text())
            state["stages"][name] = {"status": "passed"}
            acceptance.write_json(runner.state_path, state)

        with (
            patch.object(acceptance.os, "geteuid", return_value=1000),
            patch.object(acceptance.subprocess, "run", side_effect=child) as sudo,
            patch.object(runner, "stage") as stage,
        ):
            for name in acceptance.STAGES:
                runner.dispatch(name)
        self.assertEqual(sudo.call_count, len(acceptance.ROOT_STAGES))
        self.assertEqual(
            [call.args[0] for call in stage.call_args_list],
            [name for name in acceptance.STAGES if name not in acceptance.ROOT_STAGES],
        )
        self.assertEqual(set(runner.state["stages"]), acceptance.ROOT_STAGES)
        self.assertEqual(runner.state_path.stat().st_mode & 0o777, 0o644)

    def test_failed_sudo_stage_propagates_and_still_generates_summary(self):
        runner = self.runner()

        def child(command, **kwargs):
            state = json.loads(runner.state_path.read_text())
            state["stages"]["distribution"] = {"status": "failed", "error": "fixture failed"}
            acceptance.write_json(runner.state_path, state)
            raise subprocess.CalledProcessError(9, command)

        with (
            patch.object(acceptance, "Acceptance", return_value=runner),
            patch.object(acceptance.os, "geteuid", return_value=1000),
            patch.object(acceptance.subprocess, "run", side_effect=child),
            patch.object(runner, "verify_image"),
            patch.object(runner, "execute"),
            patch.object(
                sys,
                "argv",
                ["acceptance.py", "--image", runner.image, "--report-dir", str(self.folder)],
            ),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            with self.assertRaises(SystemExit) as exited:
                acceptance.main()
        self.assertEqual(exited.exception.code, 1)
        summary = json.loads((self.folder / "acceptance-summary.json").read_text())
        self.assertEqual(summary["status"], "failed")
        self.assertEqual(summary["stages"]["distribution"]["error"], "fixture failed")
        self.assertIn("distribution", summary["incomplete_stages"])
        self.assertEqual(summary["stages"]["audit"]["status"], "passed")

    def test_reloaded_child_state_cannot_change_image_runner_or_source(self):
        runner = self.runner()
        runner.state["image_id"] = "sha256:tested"
        for key in ("image", "runner_sha256", "source_commit", "image_id"):
            with self.subTest(key=key):
                state = {**runner.state, key: "different"}
                acceptance.write_json(runner.state_path, state)
                with self.assertRaisesRegex(ValueError, "different image|image changed"):
                    runner.reload_state()

    def test_summary_cannot_pass_with_missing_stage_or_missing_reports(self):
        runner = self.runner()
        with patch.object(runner, "verify_image"), contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "acceptance incomplete"):
                runner.stage("summary")
            summary = json.loads((self.folder / "acceptance-summary.json").read_text())
            self.assertEqual(summary["status"], "failed")
            self.assertIn("inventory", summary["incomplete_stages"])
            runner.state["stages"] = {
                stage: {"status": "passed"} for stage in acceptance.STAGES[:-1]
            }
            with self.assertRaises(FileNotFoundError):
                runner.stage("summary")
        self.assertEqual(
            json.loads((self.folder / "acceptance-summary.json").read_text())["status"], "failed"
        )

    def test_skipped_native_suites_are_not_successful_boundary_evidence(self):
        self.assertEqual(acceptance.test_count("Ran 5 tests in 1.0s\n\nOK\n"), 5)
        self.assertEqual(acceptance.test_count("Ran 1 test in 0.1s\n\nOK\n"), 1)
        for log in [
            "Ran 5 tests in 1.0s\n\nOK (skipped=1)\n",
            "Ran 5 tests in 1.0s\n\nFAILED\n",
            "",
        ]:
            with self.subTest(log=log), self.assertRaises(ValueError):
                acceptance.test_count(log)

    def complete_reports(self):
        runner = self.runner()
        runner.state["stages"] = {stage: {"status": "passed"} for stage in acceptance.STAGES[:-1]}
        runner.state["ssh_unit_tests"] = 1
        for name in [*acceptance.SMOKES, "python-runtime"]:
            (self.folder / (name + ".json")).write_text(json.dumps({"tests": ["fixture"]}))
        (self.folder / "python-audit.json").write_text(
            json.dumps({"dependencies": [{"name": "fixture", "version": "1.0", "vulns": []}]})
        )
        for name, count in [("dependencies", 5), ("go-boundaries", 15)]:
            (self.folder / (name + ".log")).write_text(f"Ran {count} tests in 0.1s\n\nOK\n")
        return runner

    def test_complete_summary_counts_actual_checks_and_native_boundaries(self):
        runner = self.complete_reports()
        runner.summary()
        report = json.loads((self.folder / "acceptance-summary.json").read_text())
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["container_checks"], 10)
        self.assertEqual(report["native_boundary_tests"], 20)
        self.assertEqual(report["ssh_unit_tests"], 1)
        self.assertEqual(report["third_party_packages_audited"], 1)
        self.assertEqual(report["known_vulnerabilities"], 0)
        self.assertEqual(report["dependency_audit"]["status"], "clean")

    def test_summary_rejects_failed_smoke(self):
        runner = self.complete_reports()
        (self.folder / "gateway.json").write_text(
            json.dumps({"tests": ["fixture"], "status": "failed"})
        )
        with self.assertRaisesRegex(ValueError, "incomplete report: gateway"):
            runner.summary()

    def test_summary_preserves_vulnerabilities_without_blocking_functional_success(self):
        runner = self.complete_reports()
        (self.folder / "python-audit.json").write_text(
            json.dumps(
                {
                    "dependencies": [
                        {
                            "name": "fixture",
                            "version": "1.0",
                            "vulns": [{"id": "CVE-fixture-a"}, {"id": "CVE-fixture-b"}],
                        },
                        {
                            "name": "other",
                            "version": "2.0",
                            "vulns": [{"id": "CVE-fixture-c"}],
                        },
                    ]
                }
            )
        )
        runner.summary()
        report = json.loads((self.folder / "acceptance-summary.json").read_text())
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["known_vulnerabilities"], 3)
        self.assertEqual(report["third_party_packages_audited"], 2)
        self.assertEqual(report["dependency_audit"]["status"], "vulnerable")
        self.assertEqual(report["dependency_audit"]["vulnerable_packages"], 2)

    def test_summary_reports_missing_or_malformed_audit_as_unknown(self):
        for contents in (None, "not JSON", '{"error":"unavailable"}'):
            with self.subTest(contents=contents):
                runner = self.complete_reports()
                path = self.folder / "python-audit.json"
                if contents is None:
                    path.unlink()
                else:
                    path.write_text(contents)
                runner.summary()
                report = json.loads((self.folder / "acceptance-summary.json").read_text())
                self.assertEqual(report["status"], "passed")
                self.assertEqual(report["dependency_audit"]["status"], "error")
                self.assertIsNone(report["known_vulnerabilities"])
                self.assertIsNone(report["third_party_packages_audited"])

    def test_summary_preserves_reported_audit_tool_failure(self):
        runner = self.complete_reports()
        acceptance.record_error(
            "python", self.folder / "python-audit.json", "fixture audit unavailable", exit_code=4
        )
        runner.summary()
        report = json.loads((self.folder / "acceptance-summary.json").read_text())
        self.assertEqual(report["status"], "passed")
        self.assertEqual(report["dependency_audit"]["status"], "error")
        self.assertEqual(report["dependency_audit"]["exit_code"], 4)
        self.assertIn("fixture audit unavailable", report["dependency_audit"]["error"])
        self.assertIsNone(report["known_vulnerabilities"])

    def test_incomplete_audit_does_not_bypass_failed_functional_report(self):
        runner = self.complete_reports()
        (self.folder / "python-audit.json").unlink()
        (self.folder / "gateway.json").write_text(
            json.dumps({"tests": ["fixture"], "status": "failed"})
        )
        with self.assertRaisesRegex(ValueError, "incomplete report: gateway"):
            runner.summary()

    def test_inventory_rejects_dependency_and_layer_regressions(self):
        versions = acceptance.dependency_versions()
        report = {
            "python_packages": [{"name": name, "version": v} for name, v in versions.items()],
            "cloakbrowser_binary_present": False,
            "iv8_installed": True,
            "layer_audit": {"layers_checked": 35, "cloakbrowser_cache_entries": 0},
            "labels": {
                "io.browser-workbench.cloakbrowser-bundled": "0",
                "io.browser-workbench.iv8-version": versions["iv8"],
            },
        }
        acceptance.validate_inventory(report)
        for field, key, value in [
            ("labels", "io.browser-workbench.cloakbrowser-bundled", "1"),
            ("layer_audit", "cloakbrowser_cache_entries", 1),
            ("labels", "io.browser-workbench.iv8-version", "wrong"),
        ]:
            with self.subTest(field=field, key=key):
                broken = copy.deepcopy(report)
                broken[field][key] = value
                with self.assertRaises(ValueError):
                    acceptance.validate_inventory(broken)
        report["python_packages"][0]["version"] = "0.0.0"
        with self.assertRaisesRegex(ValueError, "dependency version"):
            acceptance.validate_inventory(report)

    def test_explicit_image_and_report_directory_are_separate_arguments(self):
        runner = self.runner()
        runner.log_path = self.folder / "gateway.log"
        with (
            runner.log_path.open("w") as runner.log,
            patch.object(acceptance.os, "geteuid", return_value=0),
            patch.object(runner, "run") as run,
        ):
            runner.execute("gateway")
        command = run.call_args.args[0]
        self.assertEqual(command[command.index("--image") + 1], "fixture:tested")
        self.assertEqual(command[command.index("--report") + 1], str(self.folder / "gateway.json"))


if __name__ == "__main__":
    unittest.main()
