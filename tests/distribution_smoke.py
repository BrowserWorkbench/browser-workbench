"""Exercise validated contexts with real Docker and optional isolated loopback SSH."""

import argparse
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
from browser_workbench import distribution, images
from browser_workbench.config import WorkbenchError
from browser_workbench.executor import executor
from test_ssh_integration import SSHIntegrationTests


def prepare(root):
    files = {
        "Dockerfile": 'FROM scratch\nCOPY . /inputs/\nCMD ["/not-executed"]\n',
        ".dockerignore": distribution.dockerignore_text(),
        "pyproject.toml": "# synthetic build fixture\n",
        "src/public.py": "# public code\n",
        "runtime/public.txt": "public fixture",
        "skills/iv8/scripts/run_iv8.py": "# public helper\n",
    }
    for name, value in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value)


def inspect_export(ex, tag, name):
    created = False
    try:
        ex.docker("create", "--name", name, tag)
        created = True
        exported = ex.docker("export", name).stdout
        with tarfile.open(fileobj=io.BytesIO(exported)) as archive:
            assert archive.extractfile("inputs/runtime/public.txt").read() == b"public fixture"
            files = {m.name for m in archive if m.isfile()}
            assert "inputs/skills/iv8/scripts/run_iv8.py" in files
            assert not any("private-fixture" in path for path in files)
            for member in archive:
                if member.isfile():
                    assert b"BOUNDARY_PRIVATE_FIXTURE" not in archive.extractfile(member).read()
    finally:
        if created:
            ex.docker("rm", name)
        ex.docker("image", "rm", tag, check=False)


def check(target, label, report):
    unique = uuid.uuid4().hex[:12]
    tag = f"bw-distribution-{unique}:{label}"
    name = "bw-distribution-" + unique
    with tempfile.TemporaryDirectory(prefix="bw-distribution-") as directory:
        root = Path(directory)
        prepare(root)
        # The tar builder must prune dependency caches, including sensitive contents.
        cache = root / "runtime/node_modules/fixture/private-fixture.txt"
        cache.parent.mkdir(parents=True)
        cache.write_text("BOUNDARY_PRIVATE_FIXTURE")
        images.build(target, root, tag)
        inspect_export(executor(target), tag, name)
        report.append(label + "_validated_context_build_and_export")
        for filename in ["runtime/access.json", "src/.env", "runtime/innocent.txt"]:
            path = root / filename
            path.write_text("ghp_" + "X" * 36)
            try:
                with patch.object(images, "executor") as connect:
                    try:
                        images.build(target, root, tag)
                    except WorkbenchError:
                        pass
                    else:
                        raise AssertionError("sensitive input was accepted")
                    connect.assert_not_called()
            finally:
                path.unlink()
        report.append(label + "_private_inputs_rejected_before_connecting")


def direct_docker_filter(report):
    unique = uuid.uuid4().hex[:12]
    tag = "bw-distribution-" + unique + ":direct"
    with tempfile.TemporaryDirectory(prefix="bw-direct-filter-") as directory:
        root = Path(directory)
        prepare(root)
        for name in [
            "runtime/.env",
            "runtime/.ENV.local",
            "runtime/ACCESS.JSON.bak",
            "runtime/secrets.json~",
            "runtime/profiles/a/private-fixture.txt",
            "src/.SSH/private-fixture.txt",
            "runtime/state.SQLite",
            "runtime/Cookies-journal",
            "runtime/state.sqlite-wal",
            "runtime/old.HAR.gz",
            "runtime/node_modules/pkg/private-fixture.txt",
            "runtime/.venv/private-fixture.txt",
        ]:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("BOUNDARY_PRIVATE_FIXTURE")
        subprocess.run(
            ["docker", "--context", "default", "build", "-t", tag, str(root)],
            check=True,
            timeout=120,
        )
        inspect_export(executor({"transport": "local"}), tag, "bw-distribution-" + unique)
        report.append("direct_docker_generated_filename_exclusions")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ssh", action="store_true")
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    report = []
    check({"transport": "local"}, "local", report)
    direct_docker_filter(report)
    if args.ssh:
        SSHIntegrationTests.setUpClass()
        try:
            check(SSHIntegrationTests.ex.target, "ssh", report)
        finally:
            SSHIntegrationTests.tearDownClass()
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps({"tests": report, "status": "passed"}, indent=2) + "\n")
    print(json.dumps({"tests": report, "status": "passed"}))


if __name__ == "__main__":
    main()
