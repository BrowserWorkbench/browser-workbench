"""Download the pinned upstream JsRpc release binary without compiling."""

import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

VERSION = "1.099"
REPOSITORY = "https://github.com/jxhczhl/JsRpc"


def release_url(architecture):
    if architecture not in {"amd64", "arm64"}:
        raise ValueError("JsRpc supports linux/amd64 and linux/arm64")
    return f"{REPOSITORY}/releases/download/v{VERSION}/linux_{architecture}"


def install(root, architecture):
    architecture = architecture or {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine())
    url = release_url(architecture)
    fd, temporary = tempfile.mkstemp(prefix=".jsrpc-download-", dir=root)
    os.close(fd)
    partial = Path(temporary)
    try:
        subprocess.run(
            [
                "curl",
                "--fail",
                "--location",
                "--silent",
                "--show-error",
                "--retry",
                "3",
                "--connect-timeout",
                "20",
                "--max-time",
                "120",
                "--proto",
                "=https",
                "--proto-redir",
                "=https",
                "--output",
                str(partial),
                url,
            ],
            check=True,
            timeout=540,
        )
        partial.chmod(0o755)
        partial.replace(root / "jsrpc")
    finally:
        partial.unlink(missing_ok=True)
    return root / "jsrpc"


if __name__ == "__main__":
    install(Path(__file__).resolve().parent, sys.argv[1] if len(sys.argv) > 1 else "")
