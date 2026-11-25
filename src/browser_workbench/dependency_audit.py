"""Run dependency scanners as reports, retaining findings and audit failures."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


STATUSES = {"clean", "vulnerable", "incomplete", "error"}
COUNTS = ("packages_audited", "vulnerable_packages", "known_vulnerabilities")


def summary_path(report):
    report = Path(report)
    return report.with_name(report.stem + "-summary.json")


def _error(message, exit_code=None):
    return {
        "status": "error",
        **dict.fromkeys(COUNTS),
        "exit_code": exit_code,
        "error": str(message),
    }


def _write_summary(report, summary):
    destination = summary_path(report)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".audit-summary-", dir=destination.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(summary, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            os.fchmod(stream.fileno(), 0o644)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def record_error(kind, report, error, exit_code=None):
    """Record unavailable results without replacing the scanner's raw output."""
    summary = _error(f"{kind} audit: {error}", exit_code)
    _write_summary(report, summary)
    return summary


def _integer(value):
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _python_summary(data):
    dependencies = data["dependencies"]
    if not isinstance(dependencies, list):
        raise ValueError("Python dependencies must be a list")
    audited = vulnerable = findings = skipped = 0
    for package in dependencies:
        if not isinstance(package, dict) or not isinstance(package.get("name"), str):
            raise ValueError("invalid Python package report")
        if package.get("skip_reason"):
            skipped += 1
            continue
        vulnerabilities = package.get("vulns")
        if not isinstance(vulnerabilities, list) or any(
            not isinstance(item, dict) or not isinstance(item.get("id"), str)
            for item in vulnerabilities
        ):
            raise ValueError("invalid Python vulnerability report")
        audited += 1
        vulnerable += bool(vulnerabilities)
        findings += len(vulnerabilities)
    summary = {
        "status": "incomplete" if skipped else "vulnerable" if findings else "clean",
        "packages_audited": audited,
        "vulnerable_packages": vulnerable if findings or not skipped else None,
        "known_vulnerabilities": findings if findings or not skipped else None,
        "exit_code": None,
    }
    if skipped:
        summary["error"] = f"{skipped} package(s) were not audited"
    return summary


def _npm_summary(data):
    if data.get("error"):
        raise ValueError("npm reported an audit error: " + str(data["error"]))
    metadata = data["metadata"]
    packages = metadata["dependencies"]["total"]
    findings = metadata["vulnerabilities"]["total"]
    vulnerabilities = data["vulnerabilities"]
    if not _integer(packages) or not _integer(findings) or not isinstance(vulnerabilities, dict):
        raise ValueError("invalid npm audit counts")
    if bool(findings) != bool(vulnerabilities):
        raise ValueError("inconsistent npm audit counts")
    return {
        "status": "vulnerable" if findings else "clean",
        "packages_audited": packages,
        "vulnerable_packages": len(vulnerabilities),
        "known_vulnerabilities": findings,
        "exit_code": None,
    }


def _read_report(kind, report):
    try:
        data = json.loads(Path(report).read_text())
        if not isinstance(data, dict) or data.get("error"):
            raise ValueError("scanner report is invalid or contains an error")
        if kind == "python":
            return _python_summary(data)
        if kind == "npm":
            return _npm_summary(data)
        raise ValueError("unknown audit kind: " + str(kind))
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        return _error(f"{kind} audit report: {error}")


def read_summary(kind, report):
    """Read scanner results; missing or malformed evidence has unknown counts."""
    path = summary_path(report)
    if not path.exists():
        return _read_report(kind, report)
    try:
        summary = json.loads(path.read_text())
        if not isinstance(summary, dict) or summary.get("status") not in STATUSES:
            raise ValueError("invalid audit status")
        for key in COUNTS:
            if key not in summary or (summary[key] is not None and not _integer(summary[key])):
                raise ValueError("invalid audit count: " + key)
        code = summary["exit_code"]
        if code is not None and (not isinstance(code, int) or isinstance(code, bool)):
            raise ValueError("invalid scanner exit code")
        if summary["status"] == "clean" and (
            summary["packages_audited"] is None
            or summary["vulnerable_packages"] != 0
            or summary["known_vulnerabilities"] != 0
        ):
            raise ValueError("clean audit must have complete zero-finding counts")
        if summary["status"] == "vulnerable" and not (
            summary["known_vulnerabilities"] and summary["vulnerable_packages"]
        ):
            raise ValueError("vulnerable audit must retain its findings")
        if summary["status"] != "error" or any(summary[key] is not None for key in COUNTS):
            raw = _read_report(kind, report)
            if raw["status"] == "error":
                raise ValueError("summary has no valid raw audit report")
            if any(summary[key] != raw[key] for key in COUNTS):
                raise ValueError("summary counts differ from the raw audit report")
            if summary["status"] != "error" and summary["status"] != raw["status"]:
                raise ValueError("summary status differs from the raw audit report")
        return summary
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as error:
        return _error(f"{kind} audit summary: {error}")


def run_audit(kind, report, *, requirements=None, prefix=None):
    """Save raw output and a summary, without failing for scanner findings/errors."""
    report = Path(report)
    report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".dependency-audit-", dir=report.parent) as folder:
        raw = Path(folder) / report.name
        if kind == "python":
            command = [
                "uvx",
                "--no-build",
                "--python",
                sys.executable,
                "--from",
                "pip-audit==2.10.1",
                "pip-audit",
                "--disable-pip",
                "--require-hashes",
                "--strict",
                "--progress-spinner",
                "off",
                "--format",
                "json",
                "--output",
                str(raw),
                "-r",
                str(requirements),
            ]
        else:
            command = ["npm", "audit", "--prefix", str(prefix), "--audit-level=low", "--json"]
        try:
            if kind == "npm":
                with raw.open("wb") as output:
                    result = subprocess.run(command, stdout=output, check=False)
            else:
                result = subprocess.run(command, check=False)
        except OSError as error:
            summary = _error(f"{kind} audit could not run: {error}")
        else:
            summary = _read_report(kind, raw)
            summary["exit_code"] = result.returncode
            if result.returncode not in (0, 1) or (
                result.returncode == 1 and summary["status"] == "clean"
            ):
                summary["status"] = "error"
                summary["error"] = f"{kind} audit exited with code {result.returncode}"
                if not summary["known_vulnerabilities"]:
                    summary.update(dict.fromkeys(COUNTS))
        if raw.exists():
            os.replace(raw, report)
    _write_summary(report, summary)
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="kind", required=True)
    python = commands.add_parser("python", help="audit a resolved Python requirements file")
    python.add_argument("--requirements", type=Path, required=True)
    npm = commands.add_parser("npm", help="audit an installed npm dependency tree")
    npm.add_argument("--prefix", type=Path, required=True)
    for command in (python, npm):
        command.add_argument("--report", type=Path, required=True)
    args = parser.parse_args(argv)
    summary = run_audit(
        args.kind,
        args.report,
        requirements=getattr(args, "requirements", None),
        prefix=getattr(args, "prefix", None),
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0
