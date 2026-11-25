#!/usr/bin/env python3
"""Format tracked first-party source with pinned upstream development tools."""

import argparse
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
RUFF_VERSION = "0.17.1"
PRETTIER_VERSION = "3.9.10"
TAPLO_VERSION = "0.7.0"
PYTHON_LAUNCHERS = {
    "scripts/browserctl",
    "runtime/close-browser",
    "runtime/healthcheck",
    "runtime/mitmctl",
    "runtime/open-browser",
}
WEB_EXTENSIONS = {".js", ".cjs", ".mjs", ".html", ".css", ".json", ".yaml", ".yml"}
EXCLUDED_PREFIXES = ("runtime/jsrpc/vendor/", "legal/")
EXCLUDED_FILES = {".codex-plugin/plugin.json"}


def sources():
    paths = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT).decode().split("\0")
    groups = {"python": [], "web": [], "toml": []}
    for name in sorted(filter(None, paths)):
        path = ROOT / name
        if name.startswith(EXCLUDED_PREFIXES) or name in EXCLUDED_FILES:
            continue
        if path.is_symlink() or not path.is_file() or path.name == "package-lock.json":
            continue
        if path.suffix == ".py" or name in PYTHON_LAUNCHERS:
            groups["python"].append(name)
        elif path.suffix in WEB_EXTENSIONS:
            groups["web"].append(name)
        elif path.suffix == ".toml":
            groups["toml"].append(name)
    return groups


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="check without changing files")
    mode.add_argument("--write", action="store_true", help="apply formatting")
    args = parser.parse_args()
    groups = sources()
    commands = [
        [
            "uvx",
            "--no-build",
            "--from",
            f"ruff=={RUFF_VERSION}",
            "ruff",
            "format",
            *(["--check"] if args.check else []),
            *groups["python"],
        ],
        [
            "npm",
            "exec",
            "--yes",
            f"--package=prettier@{PRETTIER_VERSION}",
            "--",
            "prettier",
            "--check" if args.check else "--write",
            *groups["web"],
        ],
        [
            "npm",
            "exec",
            "--yes",
            f"--package=@taplo/cli@{TAPLO_VERSION}",
            "--",
            "taplo",
            "format",
            *(["--check"] if args.check else []),
            *groups["toml"],
        ],
    ]
    failed = False
    for command in commands:
        print("Running:", " ".join(command[:7]), flush=True)
        failed |= subprocess.run(command, cwd=ROOT).returncode != 0
    parser.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
