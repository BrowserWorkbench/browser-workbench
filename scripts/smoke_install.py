#!/usr/bin/env python3
"""Exercise an unpacked plugin and optional wheel in clean, temporary directories."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plugin", type=Path)
    parser.add_argument("--wheel", type=Path)
    parser.add_argument(
        "--artifacts", type=Path, help="directory containing exactly one plugin ZIP and one wheel"
    )
    args = parser.parse_args()
    if args.artifacts:
        if args.plugin or args.wheel:
            parser.error("choose --artifacts or explicit --plugin/--wheel")
        plugins = list(args.artifacts.glob("*.zip"))
        wheels = list(args.artifacts.glob("*.whl"))
        if len(plugins) != 1 or len(wheels) != 1:
            parser.error("--artifacts must contain exactly one ZIP and one wheel")
        args.plugin, args.wheel = plugins[0], wheels[0]
    if not args.plugin:
        parser.error("--plugin or --artifacts is required")
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in {"PYTHONPATH", "BROWSER_WORKBENCH_HOME", "VIRTUAL_ENV"}
    }
    checks = []
    with tempfile.TemporaryDirectory(prefix="bw-clean-install-") as directory:
        root = Path(directory)
        extracted = root / "plugin"
        with zipfile.ZipFile(args.plugin.resolve()) as archive:
            for entry in archive.infolist():
                destination = (extracted / entry.filename).resolve()
                if not destination.is_relative_to(extracted.resolve()):
                    raise ValueError("archive path escapes extraction directory")
            archive.extractall(extracted)
        plugin = extracted / "browser-workbench"
        manifest = json.loads((plugin / "plugin.json").read_text())
        version = manifest["version"]

        def check_cli(prefix, label):
            state = root / (label + "-state")

            def run(*arguments, success=True):
                result = subprocess.run(
                    [*prefix, "--home", str(state), *arguments],
                    env=env,
                    cwd=root,
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=30,
                )
                if success and result.returncode:
                    raise RuntimeError(result.stderr)
                return result

            assert run("--version").stdout.strip() == "browserctl " + version
            client = json.loads(run("doctor", "--client").stdout)
            assert client["ok"] is True and not state.exists()
            run("target", "add", "local-test", "--transport", "local")
            run(
                "target",
                "add",
                "server-test",
                "--transport",
                "ssh",
                "--ssh-alias",
                "root@192.168.1.1",
            )
            config = json.loads(run("target", "list").stdout)
            assert config["targets"]["server-test"]["transport"] == "ssh"
            assert config["targets"]["local-test"]["transport"] == "local"
            failure = run("image", "build", "--source", str(root / "missing-source"), success=False)
            assert failure.returncode != 0 and "needs the plugin source" in failure.stderr
            checks.append(
                label + "_version_client_check_both_target_types_and_missing_source_error"
            )

        check_cli([sys.executable, str(plugin / "scripts/browserctl")], "plugin")
        subprocess.run(
            [sys.executable, str(plugin / "scripts/download_cloakbrowser.py"), "--help"],
            env=env,
            cwd=root,
            check=True,
            capture_output=True,
        )
        checks.append("standalone_cloakbrowser_downloader_is_packaged")
        check = subprocess.run(
            [sys.executable, str(plugin / "scripts/release.py"), "check"],
            env=env,
            cwd=root,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        assert check.returncode == 0, check.stdout + check.stderr
        checks.append("plugin_resources_and_manifests_are_self_contained")
        if args.wheel:
            virtualenv = root / "venv"
            subprocess.run(
                ["uv", "venv", "--python", sys.executable, str(virtualenv)],
                env=env,
                check=True,
                capture_output=True,
            )
            python = virtualenv / "bin/python"
            subprocess.run(
                [
                    "uv",
                    "pip",
                    "install",
                    "--python",
                    str(python),
                    "--no-deps",
                    "--no-index",
                    str(args.wheel.resolve()),
                ],
                env=env,
                check=True,
                capture_output=True,
            )
            check_cli([str(virtualenv / "bin/browserctl")], "wheel")
    print(json.dumps({"status": "passed", "tests": checks}, indent=2))


if __name__ == "__main__":
    main()
