import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from browser_workbench import dependency_audit as audit


class DependencyAuditTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.report = self.root / "audit.json"

    def save(self, data):
        self.report.write_text(json.dumps(data))

    def scanner(self, data, code):
        def execute(command, **kwargs):
            encoded = json.dumps(data).encode()
            if command[0] == "npm":
                kwargs["stdout"].write(encoded)
            else:
                Path(command[command.index("--output") + 1]).write_bytes(encoded)
            return subprocess.CompletedProcess(command, code)

        return execute

    def test_python_findings_keep_raw_report_counts_and_nonblocking_cli_exit(self):
        data = {
            "dependencies": [
                {"name": "first", "vulns": [{"id": "CVE-1"}, {"id": "CVE-2"}]},
                {"name": "second", "vulns": [{"id": "CVE-1"}]},
                {"name": "third", "vulns": []},
            ]
        }
        with patch.object(audit.subprocess, "run", side_effect=self.scanner(data, 1)) as run:
            with contextlib.redirect_stdout(io.StringIO()):
                code = audit.main(
                    [
                        "python",
                        "--requirements",
                        str(self.root / "resolved.txt"),
                        "--report",
                        str(self.report),
                    ]
                )
        self.assertEqual(code, 0)
        self.assertEqual(self.report.read_bytes(), json.dumps(data).encode())
        self.assertEqual(
            audit.read_summary("python", self.report),
            {
                "status": "vulnerable",
                "packages_audited": 3,
                "vulnerable_packages": 2,
                "known_vulnerabilities": 3,
                "exit_code": 1,
            },
        )
        command = run.call_args.args[0]
        self.assertIn("pip-audit==2.10.1", command)
        self.assertIn("--require-hashes", command)
        self.assertNotIn("--fix", command)
        self.assertNotIn("--ignore-vuln", command)

    def test_successful_empty_findings_are_reported_as_zero(self):
        reports = {
            "python": {"dependencies": [{"name": "fixture", "vulns": []}]},
            "npm": {
                "metadata": {"dependencies": {"total": 1}, "vulnerabilities": {"total": 0}},
                "vulnerabilities": {},
            },
        }
        for kind, data in reports.items():
            with (
                self.subTest(kind=kind),
                patch.object(audit.subprocess, "run", side_effect=self.scanner(data, 0)),
            ):
                result = audit.run_audit(kind, self.report, requirements="input", prefix="ast")
            self.assertEqual(
                result,
                {
                    "status": "clean",
                    "packages_audited": 1,
                    "vulnerable_packages": 0,
                    "known_vulnerabilities": 0,
                    "exit_code": 0,
                },
            )

    def test_npm_findings_use_native_totals_without_failing(self):
        data = {
            "metadata": {"dependencies": {"total": 39}, "vulnerabilities": {"total": 2}},
            "vulnerabilities": {"first": {}, "second": {}},
        }
        with patch.object(audit.subprocess, "run", side_effect=self.scanner(data, 1)) as run:
            result = audit.run_audit("npm", self.report, prefix="ast")
        self.assertEqual(result["status"], "vulnerable")
        self.assertEqual(result["known_vulnerabilities"], 2)
        self.assertEqual(result["vulnerable_packages"], 2)
        self.assertEqual(result["packages_audited"], 39)
        self.assertEqual(
            run.call_args.args[0],
            ["npm", "audit", "--prefix", "ast", "--audit-level=low", "--json"],
        )

    def test_tool_start_failure_is_unknown_and_preserves_existing_raw_evidence(self):
        self.report.write_text('{"old": "evidence"}')
        with patch.object(audit.subprocess, "run", side_effect=FileNotFoundError("uvx")):
            result = audit.run_audit("python", self.report, requirements="input")
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["known_vulnerabilities"])
        self.assertIsNone(result["packages_audited"])
        self.assertEqual(self.report.read_text(), '{"old": "evidence"}')
        self.assertEqual(audit.read_summary("python", self.report), result)

    def test_abnormal_exit_retains_findings_and_records_error(self):
        data = {"dependencies": [{"name": "fixture", "vulns": [{"id": "CVE-1"}]}]}
        with patch.object(audit.subprocess, "run", side_effect=self.scanner(data, 2)):
            result = audit.run_audit("python", self.report, requirements="input")
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["known_vulnerabilities"], 1)
        self.assertEqual(result["exit_code"], 2)

    def test_missing_bad_and_error_reports_never_become_clean_zero_findings(self):
        for body in [
            None,
            "{",
            "[]",
            "{}",
            '{"dependencies": null}',
            '{"error": "scanner failed", "dependencies": []}',
        ]:
            with self.subTest(body=body):
                if body is not None:
                    self.report.write_text(body)
                result = audit.read_summary("python", self.report)
                self.assertEqual(result["status"], "error")
                self.assertIsNone(result["known_vulnerabilities"])

    def test_missing_scanner_output_is_an_observable_nonblocking_error(self):
        with patch.object(audit.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)):
            with contextlib.redirect_stdout(io.StringIO()):
                code = audit.main(
                    ["python", "--requirements", "input", "--report", str(self.report)]
                )
        self.assertEqual(code, 0)
        result = audit.read_summary("python", self.report)
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["known_vulnerabilities"])

    def test_skipped_packages_leave_scope_incomplete_and_keep_observed_findings(self):
        data = {
            "dependencies": [
                {"name": "skipped", "skip_reason": "not in index"},
                {"name": "checked", "vulns": [{"id": "CVE-1"}]},
            ]
        }
        self.save(data)
        result = audit.read_summary("python", self.report)
        self.assertEqual(result["status"], "incomplete")
        self.assertEqual(result["packages_audited"], 1)
        self.assertEqual(result["known_vulnerabilities"], 1)
        data["dependencies"][1]["vulns"] = []
        self.save(data)
        self.assertIsNone(audit.read_summary("python", self.report)["known_vulnerabilities"])

    def test_npm_error_payload_and_inconsistent_totals_have_unknown_counts(self):
        for data in [
            {"error": {"code": "ENOAUDIT", "summary": "registry unavailable"}},
            {
                "metadata": {"dependencies": {"total": 39}, "vulnerabilities": {"total": 2}},
                "vulnerabilities": {},
            },
        ]:
            with self.subTest(data=data):
                self.save(data)
                result = audit.read_summary("npm", self.report)
                self.assertEqual(result["status"], "error")
                self.assertIsNone(result["known_vulnerabilities"])

    def test_saved_summary_is_preferred_but_invalid_summary_is_not_trusted(self):
        self.save({"dependencies": [{"name": "fixture", "vulns": []}]})
        result = audit.record_error("python", self.report, "network unavailable", exit_code=7)
        self.assertEqual(audit.read_summary("python", self.report), result)
        self.assertIn('"dependencies"', self.report.read_text())
        audit.summary_path(self.report).write_text('{"status": "clean"}')
        result = audit.read_summary("python", self.report)
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["known_vulnerabilities"])

    def test_exit_one_without_findings_is_unknown_error_not_zero_vulnerabilities(self):
        with patch.object(
            audit.subprocess, "run", side_effect=self.scanner({"dependencies": []}, 1)
        ):
            result = audit.run_audit("python", self.report, requirements="input")
        self.assertEqual(result["status"], "error")
        self.assertIsNone(result["known_vulnerabilities"])

    def test_clean_sidecar_without_matching_raw_evidence_has_unknown_counts(self):
        summary = {
            "status": "clean",
            "packages_audited": 1,
            "vulnerable_packages": 0,
            "known_vulnerabilities": 0,
            "exit_code": 0,
        }
        audit.summary_path(self.report).write_text(json.dumps(summary))
        for raw in [
            None,
            "{",
            json.dumps({"dependencies": [{"name": "fixture", "vulns": [{"id": "CVE-1"}]}]}),
        ]:
            with self.subTest(raw=raw):
                if raw is not None:
                    self.report.write_text(raw)
                result = audit.read_summary("python", self.report)
                self.assertEqual(result["status"], "error")
                self.assertIsNone(result["known_vulnerabilities"])


if __name__ == "__main__":
    unittest.main()
