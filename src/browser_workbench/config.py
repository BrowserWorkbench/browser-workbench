"""Target configuration and immutable session bindings."""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path

MACOS_SYSTEM_FONTS = "/System/Library/Fonts"


class WorkbenchError(RuntimeError):
    pass


def identifier(value: str) -> str:
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,47}", value):
        raise WorkbenchError("name must match [a-z][a-z0-9-]{0,47}")
    return value


def validate_target(target: dict) -> dict:
    if target.get("transport") not in {"local", "ssh"}:
        raise WorkbenchError("transport must be local or ssh")
    if target.get("mirror", "global") not in {"global", "cn-ustc"}:
        raise WorkbenchError("mirror must be global or cn-ustc")
    font_dir = target.get("macos_font_dir")
    if font_dir is not None and (
        not isinstance(font_dir, str)
        or not font_dir.startswith("/")
        or any(c in font_dir for c in "\x00\r\n")
    ):
        raise WorkbenchError("macOS font directory must be an absolute path on the target")
    binary = target.get("docker_bin", "docker")
    if not isinstance(binary, str) or not binary or "\x00" in binary or binary.startswith("-"):
        raise WorkbenchError("docker_bin must be an executable name or absolute path")
    if target["transport"] == "ssh":
        alias = target.get("ssh_alias", "")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.@-]*", alias):
            raise WorkbenchError("use an SSH config alias or user@hostname (no SSH options)")
    # Bind filesystem/session operations to the selected host, not an inherited context.
    context = target.get("docker_context", "default")
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", context):
        raise WorkbenchError("invalid Docker context name")
    return target


def write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".write-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Store:
    def __init__(self, root: Path | None = None):
        self.root = (
            (root or Path(os.environ.get("BROWSER_WORKBENCH_HOME", "~/.BrowserWorkbench")))
            .expanduser()
            .resolve()
        )
        self.legacy_root = (
            Path("~/.local/share/browser-workbench").expanduser()
            if root is None and "BROWSER_WORKBENCH_HOME" not in os.environ
            else None
        )

    def config(self) -> dict:
        path = self.root / "config.json"
        if not path.exists() and self.legacy_root and (self.legacy_root / "config.json").exists():
            path = self.legacy_root / "config.json"
        if not path.exists():
            return {"version": 1, "default_target": None, "targets": {}}
        return json.loads(path.read_text())

    def target(self, name: str | None) -> tuple[str, dict]:
        config = self.config()
        name = name or config.get("default_target")
        if not name or name not in config["targets"]:
            raise WorkbenchError(
                "select a target: browserctl target add NAME --transport local|ssh, then target use NAME"
            )
        return name, validate_target(config["targets"][name].copy())

    def add_target(self, name: str, target: dict) -> None:
        identifier(name)
        validate_target(target)
        config = self.config()
        if name in config["targets"]:
            raise WorkbenchError(
                f"target already exists: {name}; use a new name for a different host"
            )
        config["targets"][name] = target
        if not config["default_target"]:
            config["default_target"] = name
        write_json(self.root / "config.json", config)

    def session(self, session_id: str) -> dict:
        path = self.root / "sessions" / (identifier(session_id) + ".json")
        if not path.exists() and self.legacy_root:
            path = self.legacy_root / "sessions" / (session_id + ".json")
        if not path.exists():
            raise WorkbenchError(f"unknown session: {session_id}")
        return json.loads(path.read_text())

    def save_session(self, session: dict) -> None:
        if session.get("project"):
            write_json(
                Path(session["project"]) / "sessions" / identifier(session["id"]) / "session.json",
                session,
            )
        write_json(self.root / "sessions" / (identifier(session["id"]) + ".json"), session)

    def list_sessions(self):
        records = {}
        for root in [self.legacy_root, self.root]:
            if root:
                for path in sorted((root / "sessions").glob("*.json")):
                    records[path.stem] = json.loads(path.read_text())
        return list(records.values())
