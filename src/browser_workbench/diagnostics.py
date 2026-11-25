"""Read-only control-machine diagnostics; optional tools never block SSH-only use."""

from __future__ import annotations

import platform
import shutil
import sys

from . import __version__


def client_report() -> dict:
    tools = {name: shutil.which(name) for name in ("docker", "ssh", "node", "npm", "uv")}
    supported_python = sys.version_info >= (3, 12)
    return {
        "ok": supported_python,
        "version": __version__,
        "execution_host": platform.node(),
        "system": platform.system(),
        "architecture": platform.machine(),
        "python": {
            "version": platform.python_version(),
            "executable": sys.executable,
            "supported": supported_python,
        },
        "tools": tools,
        "capabilities": {
            "local_docker_cli_present": bool(tools["docker"]),
            "ssh_client_present": bool(tools["ssh"]),
            "js_tools_require": "Node.js 22+; npm ci is needed only for the AST tools",
            "iv8_requires": "preinstalled in the default container; host execution uses uv separately",
        },
        "next_step": "Choose a local or SSH target, then run browserctl --target NAME doctor. "
        "Tool presence does not prove a working daemon, connection, or Node version.",
    }
