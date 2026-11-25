"""Control-side history for Workbench environments, tasks and troubleshooting."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
import stat
import time
import unicodedata
from contextlib import contextmanager
from heapq import nlargest
from pathlib import Path
from uuid import uuid4

from .config import WorkbenchError
from .distribution import CONTENT_RULES

_SCHEMA = """
CREATE TABLE IF NOT EXISTS history_records (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    project TEXT,
    status TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    details TEXT NOT NULL
)
"""
_KINDS = {"environment", "task", "note"}
_ENVIRONMENT_STATUSES = {"creating", "running", "failed"}
_IMPORTED_STATUSES = _ENVIRONMENT_STATUSES | {"starting", "recreating", "stopped"}
_TASK_RESULTS = {"completed", "blocked"}
_WORD = re.compile(r"[^\W_]+")
_PRIVATE_KEY = re.compile(
    r"-----BEGIN ([A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?)-----.*?(?:-----END \1-----|$)",
    re.DOTALL | re.IGNORECASE,
)
_URL = re.compile(r"\b(?:https?|wss?|ssh)://[^\s<>`\"')]+", re.IGNORECASE)
_AUTH_HEADER = re.compile(
    r"\b(?:proxy-authorization|authorization|set-cookie|cookie)[\"']?[ \t]*[:=]"
    r"[^\r\n]*(?:\r?\n[ \t]+[^\r\n]*)*",
    re.IGNORECASE,
)
_SECRET_ASSIGNMENT = re.compile(
    r"""\b(password|passwd|credentials?|token|secret|authorization|cookie|api[-_ ]?key|
    (?:access|auth|refresh|session)[-_ ]?token|(?:client|api)[-_ ]?secret|
    [\w-]+_(?:PASSWORD|PASSWD|TOKEN|SECRET|API_KEY))
    ["']?[ \t]*(?:[:=]|%3[dD])[ \t]*
    (?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\s&,;\]}]+)""",
    re.IGNORECASE | re.VERBOSE,
)
_AUTH_TOKEN = re.compile(r"\b(?:bearer|basic)[ \t]+[a-z0-9._~+/=-]{6,}", re.IGNORECASE)


def _clean(value: str, limit: int) -> str:
    value = _PRIVATE_KEY.sub("[redacted private key]", value)
    value = _URL.sub("[redacted URL]", value)
    value = _AUTH_HEADER.sub("[redacted auth header]", value)
    value = _SECRET_ASSIGNMENT.sub(r"\1=[redacted]", value)
    value = _AUTH_TOKEN.sub("[redacted auth token]", value).replace("\x00", "")
    data = value.encode("utf-8", "replace")
    for _, pattern in CONTENT_RULES:
        data = pattern.sub(b"[redacted secret]", data)
    return data.decode("utf-8")[:limit]


def _text(value: str, name: str, limit: int, *, required: bool = False) -> str:
    if not isinstance(value, str):
        raise WorkbenchError(f"history {name} must be text")
    value = _clean(value.strip(), limit)
    if required and not value:
        raise WorkbenchError(f"history {name} is required")
    return value


def _path(value: str | Path | None, *, local: bool = True) -> str | None:
    if not value:
        return None
    if local:
        try:
            value = Path(value).expanduser().resolve()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise WorkbenchError("cannot resolve the Workbench history path") from exc
    return _clean(os.fspath(value), 4096)


def _id(value: str, prefix: str = "[etn]") -> str:
    if not isinstance(value, str) or not re.fullmatch(rf"{prefix}-[a-z0-9-]{{1,46}}", value):
        raise WorkbenchError("invalid Workbench history or session ID")
    return value


def _texts(values, *, name: str, limit: int) -> list[str]:
    return list(dict.fromkeys(_text(value, name, limit) for value in values if value))[:12]


def _record(kind, record_id, project, status=None, *, timestamp=None, **details) -> dict:
    timestamp = time.time() if timestamp is None else timestamp
    return {
        "id": record_id,
        "kind": kind,
        "project": project,
        "status": status,
        "created_at": timestamp,
        "updated_at": timestamp,
        **details,
    }


def _unpack(row: sqlite3.Row) -> dict:
    record = dict(row)
    details = json.loads(record.pop("details"))
    return {**record, **details}


def _insert(connection: sqlite3.Connection, record: dict, *, ignore=False) -> int:
    fields = record.copy()
    values = [
        fields.pop(key) for key in ("id", "kind", "project", "status", "created_at", "updated_at")
    ]
    statement = "INSERT INTO history_records VALUES (?, ?, ?, ?, ?, ?, ?)"
    if ignore:
        statement += " ON CONFLICT(id) DO NOTHING"
    return connection.execute(statement, [*values, json.dumps(fields, ensure_ascii=False)]).rowcount


def _find(connection: sqlite3.Connection | None, record_id: str) -> dict | None:
    if connection is None:
        return None
    row = connection.execute("SELECT * FROM history_records WHERE id = ?", (record_id,)).fetchone()
    return _unpack(row) if row is not None else None


def _normalize(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


class History:
    def __init__(self, root: Path):
        self.path = root / "history.sqlite3"

    @contextmanager
    def _connect(self, *, write=False):
        connection = None
        try:
            if write:
                self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                try:
                    fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    pass
                else:
                    os.close(fd)
            try:
                info = self.path.lstat()
            except FileNotFoundError:
                if write:
                    raise
                yield None
                return
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_mode & 0o077
                or info.st_uid != os.geteuid()
                or info.st_nlink != 1
            ):
                raise WorkbenchError("Workbench history must be a private file owned by this user")
            mode = "rw" if write else "ro"
            connection = sqlite3.connect(f"{self.path.absolute().as_uri()}?mode={mode}", uri=True)
            connection.row_factory = sqlite3.Row
            with connection:
                if write:
                    connection.execute("BEGIN IMMEDIATE")
                    connection.execute(_SCHEMA)
                elif not connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'history_records'"
                ).fetchone():
                    # The file can exist before its first writer commits the schema.
                    yield None
                    return
                yield connection
        except (OSError, sqlite3.Error, json.JSONDecodeError) as exc:
            raise WorkbenchError("cannot access the Workbench history database") from exc
        finally:
            if connection is not None:
                connection.close()

    def search(self, query: str, *, project=None, kind=None, limit=5) -> list[dict]:
        if kind is not None and kind not in _KINDS:
            raise WorkbenchError("history kind must be environment, task or note")
        if not isinstance(limit, int) or not 1 <= limit <= 20:
            raise WorkbenchError("history search limit must be between 1 and 20")
        project = _path(project)
        query = _normalize(query[:1024])
        words = set(_WORD.findall(query))
        reference = re.fullmatch(r"[etns]-[a-z0-9-]{1,46}", query)

        def matches(rows):
            for row in rows:
                record = _unpack(row)
                if reference and query not in (
                    record["id"],
                    record.get("session_id"),
                    record.get("task_id"),
                    *record.get("sessions", ()),
                ):
                    continue
                searchable = _normalize(
                    " ".join(
                        str(value) for value in record.values() if isinstance(value, (str, list))
                    )
                )
                full_match = bool(query and query in searchable)
                matched_words = sum(word in searchable for word in words)
                if query and not (full_match or matched_words):
                    continue
                score = (
                    bool(project and record["project"] == project),
                    full_match,
                    matched_words,
                    record["updated_at"],
                )
                yield score, record

        with self._connect() as connection:
            if connection is None:
                return []
            rows = connection.execute(
                "SELECT * FROM history_records WHERE ? IS NULL OR kind = ?", (kind, kind)
            )
            return [record for _, record in nlargest(limit, matches(rows), key=lambda hit: hit[0])]

    def show(self, record_id: str) -> dict:
        _id(record_id)
        with self._connect() as connection:
            record = _find(connection, record_id)
            if record is None:
                raise WorkbenchError(f"unknown Workbench history record: {record_id}")
            return record

    def start_task(self, title: str, *, project=None, cwd=None, tags=()) -> dict:
        record = _record(
            "task",
            f"t-{uuid4().hex}",
            _path(project),
            "active",
            title=_text(title, "title", 240, required=True),
            cwd=_path(cwd),
            tags=_texts(tags, name="tag", limit=64),
        )
        with self._connect(write=True) as connection:
            _insert(connection, record)
        return record

    def finish_task(self, record_id, *, status, summary, sessions=(), artifacts=()) -> dict:
        _id(record_id, "t")
        if status not in _TASK_RESULTS:
            raise WorkbenchError("history task status must be completed or blocked")
        summary = _text(summary, "summary", 2400, required=True)
        sessions = list(dict.fromkeys(_id(session, "s") for session in sessions))[:12]
        artifacts = _texts(artifacts, name="artifact path", limit=512)
        with self._connect(write=True) as connection:
            record = _find(connection, record_id)
            if record is None:
                raise WorkbenchError(f"unknown Workbench history task: {record_id}")
            # Replace the task snapshot atomically, preserving its original identity and context.
            connection.execute("DELETE FROM history_records WHERE id = ?", (record_id,))
            record.update(
                status=status,
                summary=summary,
                sessions=sessions,
                artifacts=artifacts,
                updated_at=time.time(),
            )
            _insert(connection, record)
        return record

    def add_note(
        self, title, *, symptom, solution="", task_id=None, project=None, cwd=None, tags=()
    ):
        with self._connect(write=True) as connection:
            task = None
            if task_id is not None:
                task = _find(connection, _id(task_id, "t"))
                if task is None:
                    raise WorkbenchError(f"unknown Workbench history task: {task_id}")
            record = _record(
                "note",
                f"n-{uuid4().hex}",
                _path(project) if project is not None else (task or {}).get("project"),
                cwd=_path(cwd),
                title=_text(title, "title", 240, required=True),
                symptom=_text(symptom, "symptom", 1200, required=True),
                solution=_text(solution, "solution", 2400),
                task_id=task_id,
                tags=_texts(tags, name="tag", limit=64),
            )
            _insert(connection, record)
        return record

    def _environment(self, session, *, cwd, action, status, event_id=None) -> dict:
        session_id = _id(session.get("id"), "s")
        event_id = _id(event_id or f"e-{session_id.removeprefix('s-')}", "e")
        target = session.get("target") or {}
        storage = session.get("storage") or {}
        timestamp = session.get("created_at") if action in {"start", "import"} else None
        if (
            not isinstance(timestamp, (int, float))
            or not math.isfinite(timestamp)
            or timestamp <= 0
        ):
            timestamp = None
        return _record(
            "environment",
            event_id,
            _path(session.get("project")),
            status,
            timestamp=timestamp,
            cwd=_path(cwd),
            session_id=session_id,
            action=action,
            target_name=_text(session.get("target_name") or "", "target name", 128) or None,
            transport=target.get("transport")
            if target.get("transport") in {"local", "ssh"}
            else None,
            data_path=_path(storage.get("data"), local=False),
            image=_text(session.get("image") or "", "image", 256) or None,
        )

    def record_environment(self, session, *, cwd, action, status, event_id=None) -> dict:
        if action not in {"start", "recreate"} or status not in _ENVIRONMENT_STATUSES:
            raise WorkbenchError("invalid Workbench environment history event")
        if action == "recreate" and event_id is None:
            raise WorkbenchError("environment recreation requires a history event ID")
        record = self._environment(
            session, cwd=cwd, action=action, status=status, event_id=event_id
        )
        record["updated_at"] = time.time()
        with self._connect(write=True) as connection:
            previous = _find(connection, record["id"])
            if previous is None or previous["action"] == "import":
                if previous is not None:
                    connection.execute("DELETE FROM history_records WHERE id = ?", (record["id"],))
                _insert(connection, record)
                return record
            if previous["session_id"] != record["session_id"] or previous["action"] != action:
                raise WorkbenchError("Workbench history event belongs to a different environment")
            if previous["status"] == "creating" and status != "creating":
                previous.update(status=status, updated_at=time.time())
                connection.execute(
                    "UPDATE history_records SET status = ?, updated_at = ? WHERE id = ?",
                    (status, previous["updated_at"], previous["id"]),
                )
            return previous

    def import_sessions(self, sessions) -> int:
        records = []
        for session in sessions:
            status = session.get("status")
            records.append(
                self._environment(
                    session,
                    cwd=None,
                    action="import",
                    status=status if status in _IMPORTED_STATUSES else "unknown",
                )
            )
        if not records:
            return 0
        with self._connect(write=True) as connection:
            return sum(_insert(connection, record, ignore=True) for record in records)
