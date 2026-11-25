"""Small command-line client for the mitmweb instance exposed by this project."""

from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import contextlib
import datetime as dt
import difflib
import hashlib
import json
import os
import re
import shlex
import sys
import time
import urllib.parse
from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

from mitmproxy import flowfilter, http
from mitmproxy import io as mitm_io
from mitmproxy.flow import Flow
from websockets.asyncio.client import connect as websocket_connect

DEFAULT_URL = os.environ.get("MITMCTL_URL", "http://127.0.0.1:7070/mitmweb")
REPO_ROOT = Path(os.environ.get("BROWSER_CAPTURE_ROOT", "/data"))
DEFAULT_ARCHIVE_DIR = REPO_ROOT / "captures"
DEFAULT_TIMEOUT = 10.0
DEFAULT_PREVIEW_BYTES = 64 * 1024


def eprint(*values: object) -> None:
    print(*values, file=sys.stderr)


def json_print(value: Any, *, compact: bool = False) -> None:
    if compact:
        print(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
    else:
        print(json.dumps(value, ensure_ascii=False, indent=2))


def human_size(value: int | None) -> str:
    if value is None:
        return "-"
    size = float(value)
    for unit in ("B", "K", "M", "G", "T"):
        if abs(size) < 1024 or unit == "T":
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return str(value)


def format_time(timestamp: float | None, *, full: bool = False) -> str:
    if timestamp is None:
        return "-"
    value = dt.datetime.fromtimestamp(float(timestamp)).astimezone()
    return value.isoformat(timespec="seconds") if full else value.strftime("%H:%M:%S")


def truncate(value: str, width: int) -> str:
    value = value.replace("\r", "\\r").replace("\n", "\\n")
    if len(value) <= width:
        return value
    return value[: max(1, width - 1)] + "…"


def print_table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> None:
    rendered = [[str(cell) for cell in row] for row in rows]
    widths = [len(header) for header in headers]
    for row in rendered:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], len(cell))
    print("  ".join(header.ljust(widths[index]) for index, header in enumerate(headers)))
    for row in rendered:
        print("  ".join(cell.ljust(widths[index]) for index, cell in enumerate(row)))


def quoted_filter_regex(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def combine_filters(*expressions: str | None) -> str | None:
    present = [f"({item})" for item in expressions if item]
    return " & ".join(present) if present else None


def parse_duration(value: str) -> float:
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*([smh]?)\s*", value)
    if not match:
        raise argparse.ArgumentTypeError(f"invalid duration: {value}")
    amount = float(match.group(1))
    return amount * {"": 1, "s": 1, "m": 60, "h": 3600}[match.group(2)]


def flow_url_from_dict(flow: dict[str, Any]) -> str:
    request = flow.get("request") or {}
    scheme = request.get("scheme", "http")
    host = request.get("pretty_host") or request.get("host") or ""
    port = request.get("port")
    path = request.get("path") or "/"
    default_port = 443 if scheme == "https" else 80
    authority = host if not port or port == default_port else f"{host}:{port}"
    return f"{scheme}://{authority}{path}"


def headers_to_pairs(headers: Any) -> list[tuple[str, str]]:
    if not headers:
        return []
    return [(str(name), str(value)) for name, value in headers]


def flow_dict_from_object(flow: Flow) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": flow.id,
        "type": flow.type,
        "timestamp_created": flow.timestamp_created,
        "intercepted": flow.intercepted,
        "is_replay": flow.is_replay,
        "marked": flow.marked or "",
        "comment": flow.comment,
    }
    if isinstance(flow, http.HTTPFlow):
        request = flow.request
        result["request"] = {
            "method": request.method,
            "scheme": request.scheme,
            "host": request.host,
            "pretty_host": request.pretty_host,
            "port": request.port,
            "path": request.path,
            "http_version": request.http_version,
            "headers": list(request.headers.items(multi=True)),
            "contentLength": len(request.raw_content) if request.raw_content is not None else None,
            "contentHash": hashlib.sha256(request.raw_content).hexdigest()
            if request.raw_content is not None
            else None,
            "timestamp_start": request.timestamp_start,
            "timestamp_end": request.timestamp_end,
        }
        if flow.response:
            response = flow.response
            result["response"] = {
                "status_code": response.status_code,
                "reason": response.reason,
                "http_version": response.http_version,
                "headers": list(response.headers.items(multi=True)),
                "contentLength": len(response.raw_content)
                if response.raw_content is not None
                else None,
                "contentHash": hashlib.sha256(response.raw_content).hexdigest()
                if response.raw_content is not None
                else None,
                "timestamp_start": response.timestamp_start,
                "timestamp_end": response.timestamp_end,
            }
        if flow.websocket:
            result["websocket"] = {
                "messages_meta": {
                    "count": len(flow.websocket.messages),
                    "contentLength": sum(
                        len(message.content) for message in flow.websocket.messages
                    ),
                },
                "closed_by_client": flow.websocket.closed_by_client,
                "close_code": flow.websocket.close_code,
                "close_reason": flow.websocket.close_reason,
                "timestamp_end": flow.websocket.timestamp_end,
            }
    if flow.error:
        result["error"] = flow.error.get_state()
    return result


def flow_summary(flow: dict[str, Any]) -> dict[str, Any]:
    request = flow.get("request") or {}
    response = flow.get("response") or {}
    websocket = flow.get("websocket") or {}
    request_size = request.get("contentLength") or 0
    response_size = response.get("contentLength") or 0
    return {
        "id": flow.get("id"),
        "type": flow.get("type"),
        "time": format_time(
            request.get("timestamp_start") or flow.get("timestamp_created"), full=True
        ),
        "timestamp": request.get("timestamp_start") or flow.get("timestamp_created"),
        "method": request.get("method", "-"),
        "url": flow_url_from_dict(flow) if request else "-",
        "host": request.get("pretty_host") or request.get("host") or "-",
        "path": request.get("path") or "-",
        "status": response.get("status_code"),
        "size": request_size + response_size,
        "request_size": request.get("contentLength"),
        "response_size": response.get("contentLength"),
        "websocket_messages": (websocket.get("messages_meta") or {}).get("count"),
        "intercepted": bool(flow.get("intercepted")),
        "error": flow.get("error"),
        "marked": flow.get("marked") or "",
        "comment": flow.get("comment") or "",
    }


from .mitmclient import MitmwebClient, MitmctlError


def validate_filter(expression: str | None) -> None:
    if not expression:
        return
    try:
        flowfilter.parse(expression)
    except ValueError as exc:
        raise MitmctlError(f"invalid flow filter: {exc}") from exc


def read_flow_file(path: Path, expression: str | None = None) -> list[Flow]:
    validate_filter(expression)
    if not path.exists():
        raise MitmctlError(f"flow file not found: {path}")
    matcher = flowfilter.parse(expression) if expression else None
    flows: list[Flow] = []
    try:
        with path.open("rb") as stream:
            for flow in mitm_io.FlowReader(stream).stream():
                if matcher is None or matcher(flow):
                    flows.append(flow)
    except Exception as exc:
        raise MitmctlError(f"cannot read {path}: {exc}") from exc
    return flows


def get_live_flows(client: MitmwebClient, expression: str | None) -> list[dict[str, Any]]:
    validate_filter(expression)
    return [flow_dict_from_object(flow) for flow in client.parsed_flows(expression)]


def sort_flows(flows: list[dict[str, Any]], key: str, reverse: bool) -> list[dict[str, Any]]:
    summaries = [(flow, flow_summary(flow)) for flow in flows]
    if key == "time":
        sort_key = lambda item: item[1].get("timestamp") or 0
    elif key == "host":
        sort_key = lambda item: item[1].get("host") or ""
    elif key == "status":
        sort_key = lambda item: item[1].get("status") or 0
    else:
        sort_key = lambda item: item[1].get("size") or 0
    return [item[0] for item in sorted(summaries, key=sort_key, reverse=reverse)]


def emit_flow_list(
    flows: list[dict[str, Any]],
    *,
    as_json: bool,
    ids_only: bool,
    limit: int | None,
    sort: str,
    reverse: bool,
) -> None:
    flows = sort_flows(flows, sort, reverse)
    if limit is not None:
        flows = flows[:limit]
    summaries = [flow_summary(flow) for flow in flows]
    if ids_only:
        for summary in summaries:
            print(summary["id"])
        return
    if as_json:
        json_print(summaries)
        return
    rows = []
    for summary in summaries:
        status = summary["status"] if summary["status"] is not None else "…"
        rows.append(
            (
                format_time(summary["timestamp"]),
                summary["method"],
                status,
                truncate(summary["host"], 28),
                truncate(summary["path"], 58),
                human_size(summary["size"]),
                str(summary["id"])[:8],
            )
        )
    print_table(("TIME", "METHOD", "STATUS", "HOST", "PATH", "SIZE", "ID"), rows)


def output_content(
    content: bytes | dict[str, Any] | list[dict[str, Any]],
    *,
    output: Path | None,
    as_json: bool,
    max_bytes: int,
) -> None:
    if isinstance(content, bytes):
        if output:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(content)
            print(output)
            return
        sys.stdout.buffer.write(content[:max_bytes])
        if len(content) > max_bytes:
            eprint(f"\n[truncated {len(content) - max_bytes} bytes; use -o to save everything]")
        return
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        print(output)
        return
    if as_json or isinstance(content, list):
        json_print(content)
        return
    text = content.get("text", "")
    if not isinstance(text, str):
        json_print(content)
        return
    encoded = text.encode("utf-8", "replace")
    sys.stdout.buffer.write(encoded[:max_bytes])
    if text and not text.endswith("\n"):
        print()
    if len(encoded) > max_bytes:
        eprint(f"[truncated {len(encoded) - max_bytes} bytes; use --max-bytes or -o]")


def cmd_status(client: MitmwebClient, args: argparse.Namespace) -> int:
    state = client.state()
    options = client.options()
    flows = client.metadata()
    capture_value = (options.get("save_stream_file") or {}).get("value")
    capture_path = None
    capture_size = None
    if isinstance(capture_value, str):
        normalized = capture_value.removeprefix("+")
        if normalized.startswith("/cloak/"):
            capture_path = REPO_ROOT / "app-cloak" / normalized.removeprefix("/cloak/")
        else:
            capture_path = Path(normalized)
        with contextlib.suppress(OSError):
            capture_size = capture_path.stat().st_size
    payload = {
        "url": client.base_url,
        "version": state.get("version"),
        "platform": state.get("platform"),
        "servers": state.get("servers"),
        "flows": len(flows),
        "completed": sum(1 for flow in flows if flow.get("response")),
        "pending": sum(1 for flow in flows if flow.get("request") and not flow.get("response")),
        "websockets": sum(1 for flow in flows if flow.get("websocket")),
        "errors": sum(1 for flow in flows if flow.get("error")),
        "view_filter": (options.get("view_filter") or {}).get("value"),
        "save_stream_file": capture_value,
        "host_capture_path": str(capture_path) if capture_path else None,
        "capture_size": capture_size,
    }
    if args.json:
        json_print(payload)
    else:
        for key, value in payload.items():
            if key == "capture_size":
                value = human_size(value)
            elif isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            print(f"{key}: {value}")
    return 0


def cmd_doctor(client: MitmwebClient, args: argparse.Namespace) -> int:
    checks: list[dict[str, Any]] = []

    def check(name: str, action: Any) -> None:
        try:
            detail = action()
        except Exception as exc:  # noqa: BLE001 - doctor must report every failed check.
            checks.append({"name": name, "ok": False, "detail": str(exc)})
        else:
            checks.append({"name": name, "ok": True, "detail": detail or "ok"})

    check("state API", lambda: f"mitmproxy {client.state().get('version')}")
    check("flows API", lambda: f"{len(client.metadata())} flows")
    check(
        "XSRF session",
        lambda: "issued" if client.xsrf_headers().get("X-XSRFToken") else "missing",
    )

    async def websocket_check() -> str:
        async with websocket_connect(
            websocket_url(client.base_url),
            proxy=None,
            open_timeout=client.timeout,
            close_timeout=client.timeout,
            additional_headers=client.headers,
        ) as connection:
            await asyncio.wait_for(await connection.ping(), client.timeout)
            return "connected"

    check("WebSocket", lambda: asyncio.run(websocket_check()))

    def archive_check() -> str:
        options = client.options()
        value = str((options.get("save_stream_file") or {}).get("value") or "")
        path = value.removeprefix("+")
        if path.startswith("/cloak/"):
            host_path = REPO_ROOT / "app-cloak" / path.removeprefix("/cloak/")
        else:
            host_path = Path(path)
        if not host_path.exists():
            raise MitmctlError(f"capture file does not exist: {host_path}")
        with host_path.open("rb") as stream:
            first = next(mitm_io.FlowReader(stream).stream(), None)
        return f"readable: {host_path} ({human_size(host_path.stat().st_size)}), first={getattr(first, 'id', None)}"

    check("capture file", archive_check)
    if args.json:
        json_print(checks)
    else:
        for item in checks:
            mark = "OK" if item["ok"] else "FAIL"
            print(f"{mark:<4} {item['name']}: {item['detail']}")
    return 0 if all(item["ok"] for item in checks) else 2


def cmd_list(client: MitmwebClient, args: argparse.Namespace) -> int:
    flows = get_live_flows(client, args.filter)
    emit_flow_list(
        flows,
        as_json=args.json,
        ids_only=args.ids,
        limit=args.limit,
        sort=args.sort,
        reverse=args.reverse,
    )
    return 0 if flows else 1


def cmd_show(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    if args.json:
        json_print(flow)
        return 0
    summary = flow_summary(flow)
    fields = (
        ("id", flow.get("id")),
        ("type", flow.get("type")),
        ("time", summary["time"]),
        ("method", summary["method"]),
        ("url", summary["url"]),
        ("status", summary["status"]),
        ("request_size", human_size(summary["request_size"])),
        ("response_size", human_size(summary["response_size"])),
        ("intercepted", summary["intercepted"]),
        ("marked", summary["marked"]),
        ("comment", summary["comment"]),
        ("websocket_messages", summary["websocket_messages"]),
        ("error", summary["error"]),
    )
    for name, value in fields:
        if value not in (None, "", False):
            print(f"{name}: {value}")
    for message_name in ("request", "response"):
        message = flow.get(message_name)
        if not message:
            continue
        print(f"\n{message_name} headers:")
        for name, value in headers_to_pairs(message.get("headers")):
            print(f"{name}: {value}")
    return 0


def cmd_body(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    if args.message == "response" and not flow.get("response"):
        raise MitmctlError(f"flow {flow['id']} has no response")
    content = client.content(
        str(flow["id"]),
        args.message,
        raw=args.raw,
        view=args.view,
        lines=args.lines,
    )
    output_content(
        content,
        output=args.output,
        as_json=args.json,
        max_bytes=args.max_bytes,
    )
    return 0


def cmd_headers(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    messages = (args.message,) if args.message else ("request", "response")
    payload: dict[str, list[tuple[str, str]]] = {}
    for message_name in messages:
        message = flow.get(message_name)
        if message:
            payload[message_name] = headers_to_pairs(message.get("headers"))
    if args.json:
        json_print(payload)
    else:
        for index, (message_name, pairs) in enumerate(payload.items()):
            if index:
                print()
            print(f"[{message_name}]")
            for name, value in pairs:
                print(f"{name}: {value}")
    return 0


def cmd_cookies(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    rows: list[tuple[str, str, str]] = []
    for name, value in headers_to_pairs((flow.get("request") or {}).get("headers")):
        if name.lower() == "cookie":
            for item in value.split(";"):
                key, separator, item_value = item.strip().partition("=")
                rows.append(("request", key, item_value if separator else ""))
    for name, value in headers_to_pairs((flow.get("response") or {}).get("headers")):
        if name.lower() == "set-cookie":
            key, separator, item_value = value.partition("=")
            rows.append(("response", key.strip(), item_value if separator else ""))
    if args.json:
        json_print(
            [{"source": source, "name": name, "value": value} for source, name, value in rows]
        )
    else:
        print_table(("SOURCE", "NAME", "VALUE"), rows)
    return 0 if rows else 1


def cmd_query(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    pairs = urllib.parse.parse_qsl(
        urllib.parse.urlsplit(flow_url_from_dict(flow)).query, keep_blank_values=True
    )
    if args.json:
        json_print([{"name": name, "value": value} for name, value in pairs])
    else:
        print_table(("NAME", "VALUE"), pairs)
    return 0 if pairs else 1


def cmd_form(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    raw = client.content(str(flow["id"]), "request", raw=True)
    assert isinstance(raw, bytes)
    content_type = ""
    for name, value in headers_to_pairs((flow.get("request") or {}).get("headers")):
        if name.lower() == "content-type":
            content_type = value.lower()
            break
    text = raw.decode("utf-8", "replace")
    if "application/json" in content_type:
        try:
            json_print(json.loads(text))
        except json.JSONDecodeError:
            print(text)
    elif "application/x-www-form-urlencoded" in content_type:
        pairs = urllib.parse.parse_qsl(text, keep_blank_values=True)
        if args.json:
            json_print([{"name": name, "value": value} for name, value in pairs])
        else:
            print_table(("NAME", "VALUE"), pairs)
    else:
        output_content(raw, output=None, as_json=False, max_bytes=args.max_bytes)
    return 0


def searchable_parts(flow: Flow, where: str) -> Iterator[tuple[str, str]]:
    if not isinstance(flow, http.HTTPFlow):
        return
    if where in {"all", "url"}:
        yield "url", flow.request.pretty_url
    if where in {"all", "headers"}:
        yield (
            "request.headers",
            "\n".join(f"{k}: {v}" for k, v in flow.request.headers.items(multi=True)),
        )
        if flow.response:
            yield (
                "response.headers",
                "\n".join(f"{k}: {v}" for k, v in flow.response.headers.items(multi=True)),
            )
    if where in {"all", "request"}:
        yield "request.body", flow.request.get_text(strict=False) or ""
    if where in {"all", "response"} and flow.response:
        yield "response.body", flow.response.get_text(strict=False) or ""


def search_filter(term: str, where: str, regex: bool) -> str:
    pattern = term if regex else re.escape(term)
    quoted = quoted_filter_regex(pattern)
    if where == "url":
        return f"~u {quoted}"
    if where == "headers":
        return f"~h {quoted}"
    if where == "request":
        return f"~bq {quoted}"
    if where == "response":
        return f"~bs {quoted}"
    return f"(~u {quoted} | ~h {quoted} | ~b {quoted})"


def cmd_search(client: MitmwebClient, args: argparse.Namespace) -> int:
    expression = combine_filters(args.filter, search_filter(args.term, args.where, args.regex))
    validate_filter(expression)
    flows = client.parsed_flows(expression)
    flags = 0 if args.case_sensitive else re.IGNORECASE
    pattern = re.compile(args.term if args.regex else re.escape(args.term), flags)
    results: list[dict[str, Any]] = []
    for flow in flows:
        if not isinstance(flow, http.HTTPFlow):
            continue
        matches: list[dict[str, Any]] = []
        for location, text in searchable_parts(flow, args.where):
            for match in pattern.finditer(text):
                start = max(0, match.start() - args.context)
                end = min(len(text), match.end() + args.context)
                matches.append(
                    {
                        "location": location,
                        "start": match.start(),
                        "match": match.group(0),
                        "context": text[start:end],
                    }
                )
                if len(matches) >= args.matches_per_flow:
                    break
            if len(matches) >= args.matches_per_flow:
                break
        if matches:
            metadata = flow_dict_from_object(flow)
            results.append({"flow": flow_summary(metadata), "matches": matches})
        if args.limit is not None and len(results) >= args.limit:
            break
    if args.json:
        json_print(results)
    else:
        for result in results:
            flow = result["flow"]
            print(f"{flow['id']}  {flow['method']}  {flow['status'] or '…'}  {flow['url']}")
            for match in result["matches"]:
                print(f"  [{match['location']}] {match['context'].replace(chr(10), ' ')}")
    return 0 if results else 1


def websocket_url(base_url: str) -> str:
    parts = urllib.parse.urlsplit(base_url)
    scheme = "wss" if parts.scheme == "https" else "ws"
    return urllib.parse.urlunsplit(
        (scheme, parts.netloc, parts.path.rstrip("/") + "/updates", "", "")
    )


def emit_watch_flow(client: MitmwebClient, flow: dict[str, Any], args: argparse.Namespace) -> None:
    if args.jsonl:
        json_print(flow, compact=True)
    else:
        summary = flow_summary(flow)
        event = "RESPONSE" if flow.get("response") else "REQUEST"
        status = summary["status"] if summary["status"] is not None else "…"
        print(
            f"{format_time(summary['timestamp'])}  {event:<8}  {summary['method']:<7} "
            f"{status!s:<6} {summary['url']}  {str(summary['id'])[:8]}",
            flush=True,
        )
    if args.body:
        message = "response" if flow.get("response") else "request"
        with contextlib.suppress(MitmctlError):
            content = client.content(str(flow["id"]), message, view="auto", lines=20)
            output_content(content, output=None, as_json=False, max_bytes=8192)


def watch_flows(client: MitmwebClient, args: argparse.Namespace, *, once: bool) -> int:
    """Poll the complete store: mitmweb WebSocket events omit UI-hidden flows."""
    expression = args.filter or "~all"
    validate_filter(expression)
    started = time.monotonic()
    seen: set[str] = set()
    while True:
        for flow in get_live_flows(client, expression):
            flow_id = str(flow.get("id", ""))
            response = flow.get("response") or {}
            complete = bool(response) and response.get("timestamp_end") is not None
            if flow_id in seen or (not args.request and not complete and not flow.get("error")):
                continue
            seen.add(flow_id)
            emit_watch_flow(client, flow, args)
            if once or (args.count is not None and len(seen) >= args.count):
                return 0
        if args.timeout is not None:
            remaining = args.timeout - (time.monotonic() - started)
            if remaining <= 0:
                return 4
            time.sleep(min(0.5, remaining))
        else:
            time.sleep(0.5)


def cmd_watch(client: MitmwebClient, args: argparse.Namespace) -> int:
    return watch_flows(client, args, once=False)


def cmd_wait(client: MitmwebClient, args: argparse.Namespace) -> int:
    return watch_flows(client, args, once=True)


def cmd_clear(client: MitmwebClient, args: argparse.Namespace) -> int:
    client.clear()
    print("cleared")
    return 0


def cmd_delete(client: MitmwebClient, args: argparse.Namespace) -> int:
    if bool(args.filter) == bool(args.flow_id):
        raise MitmctlError("provide either a flow ID or --filter")
    if args.filter:
        validate_filter(args.filter)
        ids = [str(flow["id"]) for flow in get_live_flows(client, args.filter)]
    else:
        ids = [str(client.resolve(args.flow_id)["id"])]
    for flow_id in ids:
        client.delete(flow_id)
        print(flow_id)
    return 0 if ids else 1


def cmd_mark(client: MitmwebClient, args: argparse.Namespace) -> int:
    client.update_flow(args.flow_id, {"marked": args.value})
    print(client.resolve(args.flow_id)["id"])
    return 0


def cmd_comment(client: MitmwebClient, args: argparse.Namespace) -> int:
    client.update_flow(args.flow_id, {"comment": args.text})
    print(client.resolve(args.flow_id)["id"])
    return 0


def cmd_action(client: MitmwebClient, args: argparse.Namespace) -> int:
    result = client.action(args.flow_id, args.action)
    print(result or client.resolve(args.flow_id)["id"])
    return 0


def cmd_curl(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    request = flow.get("request") or {}
    command = ["curl", "-X", str(request.get("method") or "GET")]
    for name, value in headers_to_pairs(request.get("headers")):
        if name.lower().startswith(":"):
            continue
        command.extend(["-H", f"{name}: {value}"])
    body = client.content(str(flow["id"]), "request", raw=True)
    assert isinstance(body, bytes)
    if body:
        try:
            body_text = body.decode("utf-8")
        except UnicodeDecodeError:
            encoded = base64.b64encode(body).decode("ascii")
            shell = " ".join(shlex.quote(part) for part in command)
            print(
                f"printf %s {shlex.quote(encoded)} | base64 -d | {shell} --data-binary @- {shlex.quote(flow_url_from_dict(flow))}"
            )
            return 0
        command.extend(["--data-binary", body_text])
    command.append(flow_url_from_dict(flow))
    print(" ".join(shlex.quote(part) for part in command))
    return 0


def cmd_ws(client: MitmwebClient, args: argparse.Namespace) -> int:
    flow = client.resolve(args.flow_id)
    if not flow.get("websocket"):
        raise MitmctlError(f"flow {flow['id']} is not a WebSocket flow")
    messages = client.content(str(flow["id"]), "messages", view=args.view, lines=args.lines)
    assert isinstance(messages, list)
    if args.client:
        messages = [message for message in messages if message.get("from_client")]
    elif args.server:
        messages = [message for message in messages if not message.get("from_client")]
    if args.search:
        pattern = re.compile(args.search, re.IGNORECASE)
        messages = [message for message in messages if pattern.search(str(message.get("text", "")))]
    if args.json:
        json_print(messages)
    else:
        for index, message in enumerate(messages):
            direction = "client -> server" if message.get("from_client") else "server -> client"
            print(f"[{index}] {format_time(message.get('timestamp'), full=True)} {direction}")
            print(message.get("text", ""))
    return 0 if messages else 1


def cmd_stats(client: MitmwebClient, args: argparse.Namespace) -> int:
    flows = get_live_flows(client, args.filter)
    summaries = [flow_summary(flow) for flow in flows]
    methods = collections.Counter(str(item["method"]) for item in summaries)
    statuses = collections.Counter(str(item["status"] or "pending") for item in summaries)
    hosts = collections.Counter(str(item["host"]) for item in summaries)
    payload = {
        "flows": len(summaries),
        "bytes": sum(int(item["size"] or 0) for item in summaries),
        "methods": dict(methods.most_common()),
        "statuses": dict(statuses.most_common()),
        "hosts": dict(hosts.most_common(args.top)),
    }
    if args.json:
        json_print(payload)
    else:
        print(f"flows: {payload['flows']}")
        print(f"bytes: {human_size(payload['bytes'])}")
        print("methods: " + ", ".join(f"{k}={v}" for k, v in methods.most_common()))
        print("statuses: " + ", ".join(f"{k}={v}" for k, v in statuses.most_common()))
        print("hosts:")
        for host, count in hosts.most_common(args.top):
            print(f"  {count:>6}  {host}")
    return 0


def flow_for_diff(client: MitmwebClient, flow_id: str) -> dict[str, Any]:
    flow = client.resolve(flow_id)
    result = {"metadata": flow}
    for message in ("request", "response"):
        if message == "response" and not flow.get("response"):
            continue
        data = client.content(str(flow["id"]), message, raw=True)
        assert isinstance(data, bytes)
        try:
            result[f"{message}_body"] = json.loads(data)
        except (json.JSONDecodeError, UnicodeDecodeError):
            result[f"{message}_body"] = data.decode("utf-8", "replace")
    return result


def cmd_diff(client: MitmwebClient, args: argparse.Namespace) -> int:
    left = json.dumps(
        flow_for_diff(client, args.left), ensure_ascii=False, indent=2, sort_keys=True
    ).splitlines()
    right = json.dumps(
        flow_for_diff(client, args.right), ensure_ascii=False, indent=2, sort_keys=True
    ).splitlines()
    for line in difflib.unified_diff(
        left, right, fromfile=args.left, tofile=args.right, lineterm=""
    ):
        print(line)
    return 0


def cmd_save(client: MitmwebClient, args: argparse.Namespace) -> int:
    validate_filter(args.filter)
    data = client.dump(args.filter)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(f"{args.output} ({human_size(len(data))})")
    return 0


def slugify(value: str) -> str:
    value = re.sub(r"[^0-9A-Za-z._-]+", "-", value.strip())
    return value.strip("-._") or "session"


def cmd_new(client: MitmwebClient, args: argparse.Namespace) -> int:
    stamp = dt.datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    suffix = f"-{slugify(args.name)}" if args.name else ""
    container_path = f"/data/captures/{stamp}{suffix}-{__import__('uuid').uuid4().hex[:8]}.mitm"
    client.set_options({"save_stream_file": f"+{container_path}"})
    client.clear()
    print(container_path)
    return 0


def cmd_files(client: MitmwebClient, args: argparse.Namespace) -> int:
    paths = sorted(
        DEFAULT_ARCHIVE_DIR.glob("*.mitm"),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    if args.json:
        json_print(
            [
                {
                    "path": str(path),
                    "size": path.stat().st_size,
                    "modified": format_time(path.stat().st_mtime, full=True),
                }
                for path in paths
            ]
        )
    else:
        print_table(
            ("MODIFIED", "SIZE", "PATH"),
            [
                (
                    format_time(path.stat().st_mtime, full=True),
                    human_size(path.stat().st_size),
                    path,
                )
                for path in paths
            ],
        )
    return 0 if paths else 1


def cmd_offline(client: MitmwebClient, args: argparse.Namespace) -> int:
    flows = [flow_dict_from_object(flow) for flow in read_flow_file(args.path, args.filter)]
    emit_flow_list(
        flows,
        as_json=args.json,
        ids_only=args.ids,
        limit=args.limit,
        sort=args.sort,
        reverse=args.reverse,
    )
    return 0 if flows else 1


def cmd_offline_search(client: MitmwebClient, args: argparse.Namespace) -> int:
    native = search_filter(args.term, args.where, args.regex)
    expression = combine_filters(args.filter, native)
    flows = read_flow_file(args.path, expression)
    flags = 0 if args.case_sensitive else re.IGNORECASE
    pattern = re.compile(args.term if args.regex else re.escape(args.term), flags)
    results = []
    for flow in flows:
        for location, text in searchable_parts(flow, args.where):
            match = pattern.search(text)
            if match:
                start = max(0, match.start() - args.context)
                end = min(len(text), match.end() + args.context)
                results.append(
                    {
                        "flow": flow_summary(flow_dict_from_object(flow)),
                        "location": location,
                        "context": text[start:end],
                    }
                )
                break
        if args.limit is not None and len(results) >= args.limit:
            break
    if args.json:
        json_print(results)
    else:
        for result in results:
            item = result["flow"]
            print(f"{item['id']}  {item['method']}  {item['status'] or '…'}  {item['url']}")
            print(f"  [{result['location']}] {result['context'].replace(chr(10), ' ')}")
    return 0 if results else 1


def cmd_filter(client: MitmwebClient, args: argparse.Namespace) -> int:
    if args.expression is None:
        print((client.options().get("view_filter") or {}).get("value") or "")
        return 0
    validate_filter(args.expression)
    client.set_options({"view_filter": args.expression or None})
    print(args.expression)
    return 0


def parse_option_value(spec: dict[str, Any], raw: str) -> Any:
    option_type = str(spec.get("type", ""))
    if raw.lower() in {"none", "null"} and option_type.startswith("optional"):
        return None
    if option_type == "bool":
        if raw.lower() in {"true", "1", "yes", "on"}:
            return True
        if raw.lower() in {"false", "0", "no", "off"}:
            return False
        raise MitmctlError(f"expected boolean value, got {raw}")
    if option_type in {"int", "optional int"}:
        return int(raw)
    if option_type.startswith("sequence"):
        parsed = json.loads(raw)
        if not isinstance(parsed, list):
            raise MitmctlError("sequence option requires a JSON array")
        return parsed
    return raw


def cmd_get(client: MitmwebClient, args: argparse.Namespace) -> int:
    options = client.options()
    if args.name not in options:
        raise MitmctlError(f"unknown option: {args.name}")
    if args.json:
        json_print(options[args.name])
    else:
        value = options[args.name].get("value")
        print(json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value)
    return 0


def cmd_set(client: MitmwebClient, args: argparse.Namespace) -> int:
    options = client.options()
    if args.name not in options:
        raise MitmctlError(f"unknown option: {args.name}")
    value = parse_option_value(options[args.name], args.value)
    client.set_options({args.name: value})
    print(f"{args.name}={value}")
    return 0


def cmd_options(client: MitmwebClient, args: argparse.Namespace) -> int:
    options = client.options()
    if args.json:
        json_print(options)
    else:
        rows = []
        for name, spec in sorted(options.items()):
            value = spec.get("value")
            rows.append((name, spec.get("type"), json.dumps(value, ensure_ascii=False)))
        print_table(("NAME", "TYPE", "VALUE"), rows)
    return 0


def cmd_events(client: MitmwebClient, args: argparse.Namespace) -> int:
    events = client.events()
    if args.limit is not None:
        events = events[-args.limit :]
    if args.json:
        json_print(events)
    else:
        for event in events:
            print(f"{str(event.get('level', '')).upper():<7} {event.get('message', '')}")
    return 0 if events else 1


def add_json_flag(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--json", action="store_true", help="emit JSON")


def add_list_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("filter", nargs="?", help="mitmproxy flow filter")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--ids", action="store_true", help="print flow IDs only")
    parser.add_argument("--sort", choices=("time", "host", "status", "size"), default="time")
    parser.add_argument("--reverse", action="store_true")
    add_json_flag(parser)


def add_search_flags(parser: argparse.ArgumentParser, *, include_path: bool = False) -> None:
    if include_path:
        parser.add_argument("path", type=Path)
    parser.add_argument("term")
    parser.add_argument("filter", nargs="?", help="additional mitmproxy flow filter")
    parser.add_argument(
        "--where",
        choices=("all", "url", "headers", "request", "response"),
        default="all",
    )
    parser.add_argument("--regex", action="store_true")
    parser.add_argument("--case-sensitive", action="store_true")
    parser.add_argument("--context", type=int, default=80)
    parser.add_argument("--limit", type=int, default=50)
    add_json_flag(parser)


def add_watch_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("filter", nargs="?", help="mitmproxy flow filter")
    parser.add_argument("--timeout", type=parse_duration)
    parser.add_argument("--count", type=int)
    parser.add_argument(
        "--request",
        action="store_true",
        help="emit on request instead of waiting for response",
    )
    parser.add_argument("--body", action="store_true", help="print a short body preview")
    parser.add_argument("--jsonl", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mitmctl", description=__doc__)
    parser.add_argument(
        "--url", default=DEFAULT_URL, help=f"mitmweb base URL (default: {DEFAULT_URL})"
    )
    parser.add_argument("--http-timeout", type=float, default=DEFAULT_TIMEOUT)
    subparsers = parser.add_subparsers(dest="command", required=True)

    status = subparsers.add_parser("status")
    add_json_flag(status)
    status.set_defaults(handler=cmd_status)

    doctor = subparsers.add_parser("doctor")
    add_json_flag(doctor)
    doctor.set_defaults(handler=cmd_doctor)

    list_parser = subparsers.add_parser("ls", aliases=["list"])
    add_list_flags(list_parser)
    list_parser.set_defaults(handler=cmd_list)

    show = subparsers.add_parser("show")
    show.add_argument("flow_id")
    add_json_flag(show)
    show.set_defaults(handler=cmd_show)

    for command, message in (("req", "request"), ("resp", "response")):
        body = subparsers.add_parser(command)
        body.add_argument("flow_id")
        body.add_argument("--raw", action="store_true")
        body.add_argument("--view", default="auto")
        body.add_argument("--lines", type=int)
        body.add_argument("--max-bytes", type=int, default=DEFAULT_PREVIEW_BYTES)
        body.add_argument("-o", "--output", type=Path)
        add_json_flag(body)
        body.set_defaults(handler=cmd_body, message=message)

    headers = subparsers.add_parser("headers")
    headers.add_argument("flow_id")
    headers.add_argument("message", nargs="?", choices=("request", "response"))
    add_json_flag(headers)
    headers.set_defaults(handler=cmd_headers)

    cookies = subparsers.add_parser("cookies")
    cookies.add_argument("flow_id")
    add_json_flag(cookies)
    cookies.set_defaults(handler=cmd_cookies)

    query = subparsers.add_parser("query")
    query.add_argument("flow_id")
    add_json_flag(query)
    query.set_defaults(handler=cmd_query)

    form = subparsers.add_parser("form")
    form.add_argument("flow_id")
    form.add_argument("--max-bytes", type=int, default=DEFAULT_PREVIEW_BYTES)
    add_json_flag(form)
    form.set_defaults(handler=cmd_form)

    search = subparsers.add_parser("search")
    add_search_flags(search)
    search.add_argument("--matches-per-flow", type=int, default=5)
    search.set_defaults(handler=cmd_search)

    watch = subparsers.add_parser("watch")
    add_watch_flags(watch)
    watch.set_defaults(handler=cmd_watch)

    wait = subparsers.add_parser("wait")
    add_watch_flags(wait)
    wait.set_defaults(handler=cmd_wait)

    clear = subparsers.add_parser("clear")
    clear.set_defaults(handler=cmd_clear)

    delete = subparsers.add_parser("delete")
    delete.add_argument("flow_id", nargs="?")
    delete.add_argument("--filter")
    delete.set_defaults(handler=cmd_delete)

    mark = subparsers.add_parser("mark")
    mark.add_argument("flow_id")
    mark.set_defaults(handler=cmd_mark, value="🔴")

    unmark = subparsers.add_parser("unmark")
    unmark.add_argument("flow_id")
    unmark.set_defaults(handler=cmd_mark, value="")

    comment = subparsers.add_parser("comment")
    comment.add_argument("flow_id")
    comment.add_argument("text")
    comment.set_defaults(handler=cmd_comment)

    for action in ("replay", "resume", "kill", "duplicate"):
        action_parser = subparsers.add_parser(action)
        action_parser.add_argument("flow_id")
        action_parser.set_defaults(handler=cmd_action, action=action)

    curl_parser = subparsers.add_parser("curl")
    curl_parser.add_argument("flow_id")
    curl_parser.set_defaults(handler=cmd_curl)

    ws = subparsers.add_parser("ws")
    ws.add_argument("flow_id")
    direction = ws.add_mutually_exclusive_group()
    direction.add_argument("--client", action="store_true")
    direction.add_argument("--server", action="store_true")
    ws.add_argument("--search")
    ws.add_argument("--view", default="auto")
    ws.add_argument("--lines", type=int)
    add_json_flag(ws)
    ws.set_defaults(handler=cmd_ws)

    stats = subparsers.add_parser("stats")
    stats.add_argument("filter", nargs="?")
    stats.add_argument("--top", type=int, default=20)
    add_json_flag(stats)
    stats.set_defaults(handler=cmd_stats)

    diff = subparsers.add_parser("diff")
    diff.add_argument("left")
    diff.add_argument("right")
    diff.set_defaults(handler=cmd_diff)

    save = subparsers.add_parser("save")
    save.add_argument("filter", nargs="?")
    save.add_argument("output", type=Path)
    save.set_defaults(handler=cmd_save)

    new = subparsers.add_parser("new")
    new.add_argument("name", nargs="?")
    new.set_defaults(handler=cmd_new)

    files = subparsers.add_parser("files")
    add_json_flag(files)
    files.set_defaults(handler=cmd_files)

    offline = subparsers.add_parser("offline")
    offline.add_argument("path", type=Path)
    offline.add_argument("filter", nargs="?")
    offline.add_argument("--limit", type=int)
    offline.add_argument("--ids", action="store_true")
    offline.add_argument("--sort", choices=("time", "host", "status", "size"), default="time")
    offline.add_argument("--reverse", action="store_true")
    add_json_flag(offline)
    offline.set_defaults(handler=cmd_offline)

    offline_search = subparsers.add_parser("offline-search")
    add_search_flags(offline_search, include_path=True)
    offline_search.set_defaults(handler=cmd_offline_search)

    filter_parser = subparsers.add_parser("filter")
    filter_parser.add_argument("expression", nargs="?")
    filter_parser.set_defaults(handler=cmd_filter)

    filter_clear = subparsers.add_parser("filter-clear")
    filter_clear.set_defaults(handler=cmd_filter, expression="")

    get = subparsers.add_parser("get")
    get.add_argument("name")
    add_json_flag(get)
    get.set_defaults(handler=cmd_get)

    set_parser = subparsers.add_parser("set")
    set_parser.add_argument("name")
    set_parser.add_argument("value")
    set_parser.set_defaults(handler=cmd_set)

    options = subparsers.add_parser("options")
    add_json_flag(options)
    options.set_defaults(handler=cmd_options)

    events = subparsers.add_parser("events")
    events.add_argument("--limit", type=int, default=100)
    add_json_flag(events)
    events.set_defaults(handler=cmd_events)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        with MitmwebClient(args.url, timeout=args.http_timeout) as client:
            return int(args.handler(client, args))
    except MitmctlError as exc:
        eprint(f"mitmctl: {exc}")
        return 2
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
