"""Install CloakBrowser into an external cache, never into an image layer."""

from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

from .config import write_json


def cache_dir():
    return Path(os.environ.get("CLOAKBROWSER_CACHE_DIR", "/cache/cloakbrowser"))


def status():
    root = cache_dir()
    result = {
        "status": "not_installed",
        "cache": str(root),
        "source": "official",
        "version": None,
        "binary": None,
    }
    try:
        record = json.loads((root / "installation.json").read_text())
        result.update(
            {
                key: record[key]
                for key in ("status", "version", "platform", "installed_at")
                if key in record
            }
        )
        relative = record.get("binary")
        path = (root / relative).resolve() if relative else None
        if record["status"] == "ready":
            if (
                path
                and path.is_relative_to(root.resolve())
                and path.is_file()
                and os.access(path, os.X_OK)
            ):
                result["binary"] = str(path)
            else:
                result["status"] = "not_installed"
        elif record["status"] == "installing":
            # A crashed installer must not leave the card showing "downloading" forever.
            with (root / ".install.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    result["status"] = "interrupted"
                except BlockingIOError:
                    pass
    except (OSError, ValueError, KeyError):
        pass
    return result


def install():
    root = cache_dir()
    if not root.is_mount():
        raise RuntimeError(
            "CloakBrowser cache must be a mounted host directory; rebuild the image and recreate this session"
        )
    if (
        os.environ.get("CLOAKBROWSER_DOWNLOAD_URL")
        or os.environ.get("CLOAKBROWSER_SKIP_CHECKSUM", "").lower() == "true"
    ):
        raise RuntimeError(
            "Workbench runtime installation requires official downloads and signature/checksum verification"
        )
    root.mkdir(parents=True, exist_ok=True)
    print(
        "Preparing CloakBrowser from official sources; waiting for the shared cache lock…",
        file=sys.stderr,
        flush=True,
    )
    with (root / ".install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = status()
        if current["status"] == "ready":
            return {**current, "reused": True}
        # Only an abandoned installer can own these directories while we hold
        # the global lock. Recover disk space after SIGKILL or host power loss.
        for abandoned in root.glob(".install-*"):
            if abandoned.is_dir() and not abandoned.is_symlink():
                shutil.rmtree(abandoned)
        from cloakbrowser.config import get_platform_tag, get_chromium_version

        record = {
            "status": "installing",
            "source": "official",
            "platform": get_platform_tag(),
            "version": get_chromium_version(),
        }
        write_json(root / "installation.json", record)
        original = os.environ.get("CLOAKBROWSER_CACHE_DIR")
        try:
            with tempfile.TemporaryDirectory(prefix=".install-", dir=root) as temporary:
                os.environ["CLOAKBROWSER_CACHE_DIR"] = temporary
                os.environ["CLOAKBROWSER_AUTO_UPDATE"] = "false"
                from cloakbrowser.download import ensure_binary
                import logging

                logging.basicConfig(level=logging.INFO, format="%(message)s")
                binary = Path(ensure_binary()).resolve()
                relative = binary.relative_to(temporary)
                # Publish a complete, verified directory only after upstream verification.
                destination = root / relative.parts[0]
                if destination.exists():
                    shutil.rmtree(destination)
                (Path(temporary) / relative.parts[0]).rename(destination)
                record.update(
                    status="ready",
                    binary=str(relative),
                    installed_at=time.time(),
                    version=relative.parts[0].removeprefix("chromium-"),
                )
                write_json(root / "installation.json", record)
        except BaseException:
            write_json(root / "installation.json", {**record, "status": "failed"})
            raise
        finally:
            if original is None:
                os.environ.pop("CLOAKBROWSER_CACHE_DIR", None)
            else:
                os.environ["CLOAKBROWSER_CACHE_DIR"] = original
    return {**status(), "reused": False}


def main():
    try:
        action = sys.argv[1]
        if action not in {"install", "status"}:
            raise ValueError("expected install or status")
        print(json.dumps(install() if action == "install" else status()))
        return 0
    except Exception as exc:
        print(f"CloakBrowser: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
