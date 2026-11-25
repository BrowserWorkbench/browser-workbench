#!/usr/bin/env python3
"""Run the same complete container acceptance locally and before image publication."""

from __future__ import annotations

import argparse
from contextlib import contextmanager, nullcontext
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import tomllib

ROOT = Path(__file__).resolve().parents[1]
CACHE_ENV = "BW_ACCEPTANCE_CLOAK_CACHE"
sys.path.insert(0, str(ROOT / "src"))
from browser_workbench.dependency_audit import read_summary, record_error


STAGES = (
    "audit",
    "base-os",
    "distribution",
    "iv8",
    "dependencies",
    "python-runtime",
    "gateway",
    "recording",
    "runtime",
    "jsrpc",
    "jsrpc-nonroot",
    "curl-cffi",
    "requests-go",
    "go-boundaries",
    "permissions",
    "inventory",
    "summary",
)
ROOT_STAGES = {
    "distribution",
    "gateway",
    "recording",
    "runtime",
    "jsrpc",
    "jsrpc-nonroot",
    "curl-cffi",
    "requests-go",
    "permissions",
}
SMOKES = {
    "distribution": ("distribution_smoke.py", ["--ssh"]),
    "gateway": ("single_port_smoke.py", []),
    "recording": ("recording_smoke.py", []),
    "runtime": ("runtime_smoke.py", ["--ssh"]),
    "jsrpc": ("jsrpc_smoke.py", ["--ssh"]),
    "jsrpc-nonroot": ("jsrpc_smoke.py", ["--nonroot"]),
    "curl-cffi": ("curl_cffi_smoke.py", ["--ssh"]),
    "requests-go": ("requests_go_smoke.py", ["--ssh"]),
    "permissions": ("bind_permissions_smoke.py", []),
}
BASE_OS = """. /etc/os-release
test "$ID:$VERSION_ID:$VERSION_CODENAME" = "debian:13:trixie"
cat /etc/debian_version
node --version
npm --version
uv --version
caddy version
apt-get update > /dev/null
apt-get -s dist-upgrade
"""


@contextmanager
def acceptance_cache(report_dir):
    """Keep the disposable run's browser binaries outside uploaded artifacts."""
    excluded = tuple(
        path.resolve()
        for path in (Path(report_dir).expanduser(), ROOT / "artifacts", ROOT / "dist")
    )
    parent = Path(tempfile.gettempdir()).resolve()
    if any(parent.is_relative_to(path) for path in excluded):
        parent = Path("/tmp").resolve()
    if any(parent.is_relative_to(path) for path in excluded):
        raise ValueError("choose a temporary directory outside the acceptance reports")
    cache = Path(tempfile.mkdtemp(prefix="bw-acceptance-cache-", dir=parent))
    try:
        yield cache
    finally:
        try:
            shutil.rmtree(cache)
        except PermissionError:
            if os.geteuid() == 0:
                raise
            # The sudo smoke stages and their non-root containers can leave
            # mode-0700 directories. Only remove this runner's own mkdtemp tree.
            subprocess.run(
                [
                    "sudo",
                    "--",
                    sys.executable,
                    "-c",
                    "import shutil, sys; shutil.rmtree(sys.argv[1])",
                    str(cache),
                ],
                check=True,
            )


def write_json(path, data):
    """Replace generated reports atomically, readable across sudo stage boundaries."""
    fd, temporary = tempfile.mkstemp(prefix=".acceptance-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            os.fchmod(stream.fileno(), 0o644)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def dependency_versions():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    versions = {}
    for requirements in project["optional-dependencies"].values():
        for requirement in requirements:
            match = re.fullmatch(r"([\w.-]+)(?:\[[^]]+\])?==([^ ,;*]+)", requirement)
            if not match:
                raise ValueError("runtime dependencies must have exact direct versions")
            name = re.sub(r"[-_.]+", "-", match[1]).lower()
            if name in versions and versions[name] != match[2]:
                raise ValueError("conflicting direct versions: " + name)
            versions[name] = match[2]
    return versions


def validate_inventory(report):
    versions = {
        re.sub(r"[-_.]+", "-", p["name"]).lower(): p["version"] for p in report["python_packages"]
    }
    expected = dependency_versions()
    for name, version in expected.items():
        if versions.get(name) != version:
            raise ValueError("image dependency version differs: " + name)
    if not (
        not report["cloakbrowser_binary_present"]
        and report["iv8_installed"]
        and report["layer_audit"]["layers_checked"] > 0
        and report["layer_audit"]["cloakbrowser_cache_entries"] == 0
        and report["labels"]["io.browser-workbench.cloakbrowser-bundled"] == "0"
        and report["labels"]["io.browser-workbench.iv8-version"] == expected["iv8"]
    ):
        raise ValueError("image distribution checks failed")


def test_count(log):
    counts = re.findall(r"Ran (\d+) tests? in [0-9.]+s", log)
    if len(counts) != 1 or "\nOK" not in log or re.search(r"OK \(skipped=", log):
        raise ValueError("native test suite did not complete without skips")
    return int(counts[0])


class Acceptance:
    def __init__(self, image, report_dir, *, cache_dir=None):
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@-]*", image):
            raise ValueError("invalid image reference")
        self.image = image
        self.folder = Path(report_dir).expanduser().resolve()
        self.cache_dir = cache_dir
        self.folder.mkdir(parents=True, exist_ok=True)
        self.state_path = self.folder / "acceptance-state.json"
        self.identity = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        try:
            revision = subprocess.check_output(
                ["git", "-C", str(ROOT), "rev-parse", "HEAD"],
                stderr=subprocess.DEVNULL,
                text=True,
            ).strip()
        except (OSError, subprocess.CalledProcessError):
            revision = None
        self.state = {
            "image": image,
            "runner_sha256": self.identity,
            "source_commit": revision,
            "stages": {},
        }
        self.reload_state()
        self.environment = {
            **{key: value for key, value in os.environ.items() if key != CACHE_ENV},
            "PYTHONPATH": str(ROOT / "src") + os.pathsep + str(ROOT / "tests"),
        }
        if self.cache_dir is not None:
            self.environment[CACHE_ENV] = str(self.cache_dir)

    def reload_state(self):
        if not self.state_path.exists():
            return
        state = json.loads(self.state_path.read_text())
        if any(
            state.get(key) != self.state.get(key)
            for key in ("image", "runner_sha256", "source_commit")
        ):
            raise ValueError("report directory belongs to a different image, runner or source")
        if self.state.get("image_id", state.get("image_id")) != state.get("image_id"):
            raise ValueError("image changed during acceptance; choose a fresh report directory")
        self.state = state

    def dispatch(self, name):
        if name not in ROOT_STAGES or os.geteuid() == 0:
            return self.stage(name)
        cache_args = ["--cloak-cache", str(self.cache_dir)] if self.cache_dir is not None else []
        try:
            subprocess.run(
                [
                    "sudo",
                    "--",
                    sys.executable,
                    str(Path(__file__).resolve()),
                    "--image",
                    self.image,
                    "--report-dir",
                    str(self.folder),
                    *cache_args,
                    "--stage",
                    name,
                ],
                cwd=ROOT,
                check=True,
            )
        finally:
            # Include child results (including failures) in the ordinary user's summary.
            self.reload_state()

    def verify_image(self):
        metadata = json.loads(
            subprocess.check_output(
                ["docker", "--context", "default", "image", "inspect", self.image], text=True
            )
        )[0]
        if metadata["Os"] != "linux":
            raise ValueError("Linux container image required")
        if self.state.get("image_id", metadata["Id"]) != metadata["Id"]:
            raise ValueError("image changed during acceptance; choose a fresh report directory")
        self.state.update(image_id=metadata["Id"], platform="linux/" + metadata["Architecture"])

    def run(self, command, *, output=None):
        if output is None:
            subprocess.run(
                command,
                cwd=ROOT,
                env=self.environment,
                stdout=self.log,
                stderr=self.log,
                check=True,
            )
        else:
            destination = self.folder / output
            if destination.exists():
                raise ValueError("report already exists: " + str(destination))
            with destination.open("xb") as stream:
                subprocess.run(
                    command,
                    cwd=ROOT,
                    env=self.environment,
                    stdout=stream,
                    stderr=self.log,
                    check=True,
                )

    def docker(self, *arguments, **kwargs):
        self.run(["docker", "--context", "default", *arguments], **kwargs)

    def native(self, *arguments, output=None):
        self.docker(
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,mode=1777",
            "--user",
            "65532:65532",
            "--mount",
            f"type=bind,source={ROOT}/tests,target=/tests,readonly",
            "-e",
            "PYTHONPATH=/tests",
            "--entrypoint",
            "/opt/venv/bin/python",
            self.image,
            *arguments,
            output=output,
        )

    def execute(self, stage):
        if stage in ROOT_STAGES and os.geteuid() != 0:
            raise ValueError(stage + " requires root for isolated SSH/UID fixtures")
        if not (ROOT / "tests/runtime_smoke.py").is_file():
            raise ValueError("container acceptance requires a source checkout containing tests")
        if stage in SMOKES:
            if stage == "distribution":
                self.run(
                    [
                        sys.executable,
                        "-m",
                        "unittest",
                        "discover",
                        "-s",
                        "tests",
                        "-p",
                        "test_ssh_integration.py",
                        "-v",
                    ]
                )
                self.log.flush()
                self.state["ssh_unit_tests"] = test_count(self.log_path.read_text())
            script, flags = SMOKES[stage]
            destination = self.folder / (stage + ".json")
            if destination.exists():
                raise ValueError("report already exists: " + str(destination))
            self.run(
                [
                    sys.executable,
                    str(ROOT / "tests" / script),
                    *([] if stage == "distribution" else ["--image", self.image]),
                    *flags,
                    "--report",
                    str(destination),
                ]
            )
        elif stage == "audit":
            report = self.folder / "python-audit.json"
            try:
                self.docker(
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--entrypoint",
                    "cat",
                    self.image,
                    "/tmp/requirements.txt",
                    output="python-requirements.txt",
                )
                self.run(
                    [
                        sys.executable,
                        str(ROOT / "scripts/dependency_audit.py"),
                        "python",
                        "--requirements",
                        str(self.folder / "python-requirements.txt"),
                        "--report",
                        str(report),
                    ]
                )
            except (OSError, subprocess.CalledProcessError) as exc:
                record_error("python", report, str(exc), exit_code=getattr(exc, "returncode", None))
        elif stage == "base-os":
            self.docker(
                "run",
                "--rm",
                "--entrypoint",
                "sh",
                self.image,
                "-ec",
                BASE_OS,
                output="base-os.txt",
            )
        elif stage == "iv8":
            self.docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--entrypoint",
                "/opt/venv/bin/python",
                self.image,
                "/opt/workbench/run_iv8.py",
                "--eval",
                "({answer:6*7,dom:typeof document})",
                output="iv8.json",
            )
            result = json.loads((self.folder / "iv8.json").read_text())
            if not result["ok"] or result["result"]["answer"] != 42:
                raise ValueError("offline iv8 check failed")
        elif stage == "dependencies":
            self.docker(
                "run",
                "--rm",
                "--network",
                "none",
                "--read-only",
                "--tmpfs",
                "/tmp",
                "-e",
                "UV_CACHE_DIR=/tmp/uv-cache",
                "--entrypoint",
                "uv",
                self.image,
                "pip",
                "check",
                "--python",
                "/opt/venv/bin/python",
            )
            self.native(
                "-m",
                "unittest",
                "test_zstd_compat",
                "test_http_probe",
                "test_curl_websocket",
                "test_websockets_compat",
                "-v",
            )
        elif stage == "python-runtime":
            self.native("/tests/python_runtime_smoke.py", output="python-runtime.json")
        elif stage == "go-boundaries":
            self.native("-m", "unittest", "test_go_probe", "-v")
        elif stage == "inventory":
            self.run(
                [
                    sys.executable,
                    str(ROOT / "scripts/image_inventory.py"),
                    "--image",
                    self.image,
                    "--output",
                    str(self.folder / "image-inventory.json"),
                    "--check-layers",
                ]
            )
            inventory = json.loads((self.folder / "image-inventory.json").read_text())
            if inventory["image_id"] != self.state["image_id"]:
                raise ValueError("inventory image differs from tested image")
            validate_inventory(inventory)

    def summary(self):
        missing = [
            name
            for name in STAGES[:-1]
            if self.state["stages"].get(name, {}).get("status") != "passed"
        ]
        result = {
            **self.state,
            "status": "failed" if missing else "passed",
            "incomplete_stages": missing,
        }
        if not missing:
            counts = {}
            for name in [*SMOKES, "python-runtime"]:
                report = json.loads((self.folder / (name + ".json")).read_text())
                if report.get("status", "passed") != "passed" or not report["tests"]:
                    raise ValueError("incomplete report: " + name)
                counts[name] = len(report["tests"])
            audit = read_summary("python", self.folder / "python-audit.json")
            result.update(
                checks=counts,
                container_checks=sum(counts.values()),
                native_boundary_tests=sum(
                    test_count((self.folder / (name + ".log")).read_text())
                    for name in ("dependencies", "go-boundaries")
                ),
                ssh_unit_tests=self.state["ssh_unit_tests"],
                third_party_packages_audited=audit["packages_audited"],
                known_vulnerabilities=audit["known_vulnerabilities"],
                dependency_audit=audit,
            )
        write_json(self.folder / "acceptance-summary.json", result)
        if missing:
            raise ValueError("acceptance incomplete: " + ", ".join(missing))

    def stage(self, name):
        if name != "summary" and name in self.state["stages"]:
            raise ValueError("stage already recorded; use a fresh report directory: " + name)
        started = time.monotonic()
        print("START " + name, flush=True)
        record = {"status": "failed", "started_at": datetime.now(timezone.utc).isoformat()}
        self.log_path = self.folder / (name + ".log")
        try:
            self.verify_image()
            with self.log_path.open("w") as self.log:
                os.fchmod(self.log.fileno(), 0o644)
                if name == "summary":
                    self.summary()
                else:
                    self.execute(name)
                    self.verify_image()
            record["status"] = "passed"
        except Exception as exc:
            record["error"] = str(exc)
            raise
        finally:
            report = self.folder / (name + ".json")
            if report.exists():
                report.chmod(0o644)
            record["duration_seconds"] = round(time.monotonic() - started, 3)
            self.state["stages"][name] = record
            write_json(self.state_path, self.state)
            if name == "summary":
                path = self.folder / "acceptance-summary.json"
                result = json.loads(path.read_text()) if path.exists() else dict(self.state)
                result.update(status=record["status"], stages=self.state["stages"])
                if "error" in record:
                    result["error"] = record["error"]
                write_json(path, result)
            if self.log_path.exists():
                print(self.log_path.read_text(errors="replace"), end="", flush=True)
            print(record["status"].upper() + " " + name, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--report-dir", type=Path, required=True)
    parser.add_argument("--stage", choices=STAGES)
    parser.add_argument("--cloak-cache", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.cloak_cache is not None and not args.stage:
        parser.error("--cloak-cache is only used for child stages")
    runner = None
    try:
        cache = nullcontext(args.cloak_cache) if args.stage else acceptance_cache(args.report_dir)
        with cache as cache_dir:
            runner = Acceptance(args.image, args.report_dir, cache_dir=cache_dir)
            if args.stage:
                runner.stage(args.stage)
            else:
                for stage in STAGES:
                    runner.dispatch(stage)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        if runner is not None and not args.stage and "summary" not in runner.state["stages"]:
            try:
                runner.stage("summary")
            except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                pass
        parser.exit(1, str(exc) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
