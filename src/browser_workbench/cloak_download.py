"""Prepare the target host's CloakBrowser cache using a disposable container."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import uuid

from . import storage
from .config import Store, WorkbenchError
from .executor import executor

LABEL = "io.browser-workbench.cloak-download"


def ensure(ex, image, host, layout):
    """Check/install under the existing shared lock without starting a desktop."""
    identity = uuid.uuid4().hex
    name = "bw-cloak-download-" + identity
    uid, gid = (0, 0) if host.get("rootless") else (layout["uid"], layout["gid"])
    try:
        result = ex.docker(
            "run",
            "--rm",
            "--name",
            name,
            "--label",
            f"{LABEL}={identity}",
            "--pull=never",
            "--no-healthcheck",
            "--user",
            f"{uid}:{gid}",
            "-e",
            "HOME=/tmp",
            "-e",
            "CLOAKBROWSER_CACHE_DIR=/cache/cloakbrowser",
            "-e",
            "CLOAKBROWSER_AUTO_UPDATE=false",
            "--mount",
            storage.mount(layout["cloakbrowser_cache"], "/cache/cloakbrowser"),
            "--entrypoint",
            "/opt/venv/bin/python",
            image,
            "-m",
            "browser_workbench.cloak_runtime",
            "install",
            timeout=None,
            stream_stderr=True,
            check=False,
        )
        if result.returncode:
            raise WorkbenchError(
                f"CloakBrowser download container failed ({result.returncode}); see the download log and retry"
            )
        record = json.loads(result.stdout)
        if (
            not isinstance(record, dict)
            or record.get("status") != "ready"
            or not record.get("binary")
        ):
            raise WorkbenchError("CloakBrowser download did not produce a ready browser")
        return record
    except BaseException:
        # A lost SSH connection or interruption can leave the foreground container
        # running. Only remove the container carrying this invocation's identity.
        try:
            result = ex.docker("inspect", name, check=False, timeout=30)
            if result.returncode == 0:
                data = json.loads(result.stdout)[0]
                if (data.get("Config", {}).get("Labels") or {}).get(LABEL) == identity:
                    ex.docker("rm", "-f", data["Id"], check=False, timeout=30)
        except (WorkbenchError, OSError, ValueError, KeyError, IndexError):
            pass
        raise


def download(store, target_name, image):
    from .sessions import require_image

    name, target = store.target(target_name)
    ex = executor(target)
    host = ex.inspect_host()
    require_image(ex, image, project_storage=True, host=host)
    layout = storage.prepare_runtime(ex, host)
    record = ensure(ex, image, host, layout)
    return {
        "target": name,
        "host": host["hostname"],
        "platform": "linux/" + storage.runtime_architecture(host),
        "cache": layout["cloakbrowser_cache"],
        "cloakbrowser": record,
    }


def main(argv=None):
    from .sessions import IMAGE

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, help="control state directory")
    parser.add_argument(
        "--target", help="saved local or SSH target; defaults to the selected target"
    )
    parser.add_argument("--image", default=IMAGE, help="image already available on the target host")
    args = parser.parse_args(argv)
    try:
        result = download(Store(args.home), args.target, args.image)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except (WorkbenchError, OSError, ValueError) as exc:
        print(f"CloakBrowser download failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "CloakBrowser download interrupted; rerun the same command to retry.", file=sys.stderr
        )
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
