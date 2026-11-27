"""Argument-safe local and SSH execution; no global Docker context changes."""

from __future__ import annotations

import json
import shlex
import subprocess
from typing import Sequence

from .config import WorkbenchError, validate_target


class Executor:
    def __init__(self, target: dict):
        self.target = validate_target(target)

    def command(self, argv: Sequence[str]) -> list[str]:
        if self.target["transport"] == "local":
            return list(argv)
        return [*self.ssh_args(), "--", self.target["ssh_alias"], shlex.join(argv)]

    def ssh_args(self):
        args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15"]
        if self.target.get("ssh_config"):
            args.extend(["-F", self.target["ssh_config"]])
        return args

    def run(self, argv, *, input=None, stdout=None, timeout=60, check=True, stream_stderr=False):
        try:
            result = subprocess.run(
                self.command(argv),
                input=input,
                stdout=stdout if stdout is not None else subprocess.PIPE,
                stderr=None if stream_stderr else subprocess.PIPE,
                timeout=timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise WorkbenchError(
                f"execution failed on {self.target.get('ssh_alias', 'local')}: {exc}"
            ) from exc
        if check and result.returncode:
            raise WorkbenchError(
                (result.stderr or b"").decode(errors="replace").strip()
                or f"command failed ({result.returncode})"
            )
        return result

    def docker_args(self, *args):
        return [
            self.target.get("docker_bin", "docker"),
            "--context",
            self.target.get("docker_context", "default"),
            *args,
        ]

    def docker(self, *args, **kwargs):
        return self.run(self.docker_args(*args), **kwargs)

    def inspect_host(self) -> dict:
        context = json.loads(self.docker("context", "inspect").stdout)[0]
        endpoint = context["Endpoints"]["docker"]["Host"]
        if not endpoint.startswith(("unix://", "npipe://")):
            raise WorkbenchError(
                "target Docker context is remote; select a local-socket context on the execution host"
            )
        info = json.loads(self.docker("info", "--format", "{{json .}}").stdout)
        if info.get("OSType") != "linux":
            raise WorkbenchError("Linux containers are required")
        # Docker Desktop and other macOS engines report Linux from their VM.
        system, hostname = self.run(["uname", "-sn"]).stdout.decode().strip().split(maxsplit=1)
        return {
            "hostname": hostname,
            "os": system,
            "docker_name": info.get("Name"),
            "docker_id": info.get("ID"),
            "architecture": info.get("Architecture"),
            "endpoint": endpoint,
            "rootless": any("rootless" in item for item in info.get("SecurityOptions", [])),
            "server_version": info.get("ServerVersion"),
        }


class LocalExecutor(Executor):
    pass


class SSHExecutor(Executor):
    pass


def executor(target: dict) -> Executor:
    return (SSHExecutor if target["transport"] == "ssh" else LocalExecutor)(target)
