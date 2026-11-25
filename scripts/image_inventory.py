#!/usr/bin/env python3
"""Collect an image's package and license inventory without using session data."""

import argparse
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from browser_workbench.image_audit import audit_archive

PROBE = r"""
import gzip, importlib.metadata, json, pathlib, pyexpat, subprocess, sys, zlib
def run(args):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    return {"exit_code": p.returncode, "output": p.stdout}
licenses = {}
for path in pathlib.Path('/usr/share/doc').glob('*/copyright*'):
    resolved = path.resolve()
    if not resolved.is_relative_to('/usr/share/doc') or not resolved.is_file():
        continue
    try:
        data = gzip.decompress(path.read_bytes()) if path.suffix == '.gz' else path.read_bytes()
        licenses[str(path)] = data.decode('utf-8', errors='replace')
    except OSError:
        pass
extra = list(pathlib.Path('/usr/share/doc/browser-workbench').rglob('*'))
extra += [pathlib.Path('/usr/local/LICENSE'), pathlib.Path('/usr/local/share/doc/node/LICENSE')]
for path in extra:
    if path.is_file():
        licenses[str(path)] = path.read_text(errors='replace')
packages = []
for distribution in importlib.metadata.distributions():
    packages.append({"name": distribution.metadata['Name'], "version": distribution.version,
                     "license": distribution.metadata.get('License-Expression') or distribution.metadata.get('License')})
    for name in distribution.files or []:
        if '.dist-info/' in str(name) and any(part.lower().startswith(('license', 'copying', 'notice')) for part in name.parts):
            path = distribution.locate_file(name)
            if path.is_file():
                licenses[str(name)] = path.read_text(errors='replace')
desktop_services = {}
for command, package in [('supervisord', 'supervisor'), ('supervisorctl', 'supervisor'), ('websockify', 'websockify')]:
    path = pathlib.Path('/opt/venv/bin', command)
    desktop_services[command] = ({'version': importlib.metadata.version(package),
                                  'executable': str(path), 'shebang': path.read_text().splitlines()[0]}
                                 if path.is_file() else None)
from cloakbrowser.config import get_binary_path
print(json.dumps({
    "debian_packages": run(['dpkg-query','-W','-f=${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n']),
    "python_packages": sorted(packages, key=lambda p:p['name'].lower()),
    "ffmpeg": run(['ffmpeg','-hide_banner','-buildconf']),
    "caddy": run(['caddy','version']), "uv": run(['uv','--version']), "node": run(['node','--version']),
    "python": {"executable": sys.executable, "base_prefix": sys.base_prefix, "version": sys.version.split()[0],
               "build": sys.version, "stdlib_libraries": {"zlib": zlib.ZLIB_VERSION, "expat": pyexpat.EXPAT_VERSION}},
    "system_python": run(['/usr/bin/python3', '--version']), "desktop_services": desktop_services,
    "cloakbrowser_binary_present": get_binary_path().is_file(),
    "iv8_installed": any(p['name'].lower() == 'iv8' for p in packages),
    "licenses": licenses,
    "note": "Inventory only. Provide corresponding sources and review copied-binary licenses before redistribution."
}))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--check-layers",
        action="store_true",
        help="reject CloakBrowser binaries/caches in any saved image layer",
    )
    args = parser.parse_args()
    if args.output.exists():
        parser.error("output exists; choose a new path")
    metadata = json.loads(
        subprocess.check_output(["docker", "--context", "default", "image", "inspect", args.image])
    )[0]
    result = subprocess.check_output(
        [
            "docker",
            "--context",
            "default",
            "run",
            "--rm",
            "--network",
            "none",
            "--read-only",
            "--entrypoint",
            "/opt/venv/bin/python",
            metadata["Id"],
            "-c",
            PROBE,
        ],
        timeout=120,
    )
    inventory = json.loads(result)
    if args.check_layers:
        with tempfile.TemporaryDirectory(prefix="bw-image-audit-") as directory:
            archive = Path(directory) / "image.tar"
            subprocess.run(
                [
                    "docker",
                    "--context",
                    "default",
                    "image",
                    "save",
                    "-o",
                    str(archive),
                    metadata["Id"],
                ],
                check=True,
            )
            inventory["layer_audit"] = audit_archive(archive)
    inventory.update(
        image_id=metadata["Id"],
        platform=metadata["Os"] + "/" + metadata["Architecture"],
        labels=metadata["Config"].get("Labels", {}),
    )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as stream:
        json.dump(inventory, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                "output": str(args.output.resolve()),
                "platform": inventory["platform"],
                "license_files": len(inventory["licenses"]),
                "cloakbrowser_binary_present": inventory["cloakbrowser_binary_present"],
                "iv8_installed": inventory["iv8_installed"],
            }
        )
    )


if __name__ == "__main__":
    main()
