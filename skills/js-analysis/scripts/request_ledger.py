"""Build and annotate request field provenance from an existing HAR capture."""

import argparse
import json
from pathlib import Path
from urllib.parse import parse_qsl, quote
from har_utils import load_har, response_text, sha, write_json


def leaves(value, pointer=""):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from leaves(v, pointer + "/" + str(k).replace("~", "~0").replace("/", "~1"))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from leaves(v, pointer + "/" + str(i))
    else:
        yield pointer or "/", value


def build(path, include_values=False):
    entries = load_har(path)
    requests = []
    fields = []
    candidates = []
    upstream = {}
    for index, entry in enumerate(entries):
        rid = f"e{index:04d}"
        request = entry["request"]
        response = entry["response"]
        requests.append(
            {
                "id": rid,
                "entry": index,
                "time": entry.get("startedDateTime"),
                "method": request.get("method"),
                "url": request.get("url"),
                "status": response.get("status"),
            }
        )
        rows = []

        def add(side, kind, name, value, occurrence=0, metadata=None):
            encoded = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
            field = {
                "id": f"{rid}:{side}:{kind}:{quote(str(name), safe='')}:{occurrence}",
                "request": rid,
                "side": side,
                "kind": kind,
                "name": name,
                "occurrence": occurrence,
                "valueSha256": sha(encoded),
                "valueType": type(value).__name__,
                "evidence": f"har#/log/entries/{index}/{side}",
                "sourceStatus": "unknown" if side == "request" else "observed-response",
            }
            if metadata:
                field["metadata"] = metadata
            if include_values:
                field["value"] = value
            rows.append((field, value))
            fields.append(field)

        for side, message in [("request", request), ("response", response)]:
            for kind, items in [
                ("header", message.get("headers", [])),
                ("cookie", message.get("cookies", [])),
            ]:
                counts = {}
                for item in items:
                    name = item["name"].lower() if kind == "header" else item["name"]
                    occurrence = counts.get(name, 0)
                    counts[name] = occurrence + 1
                    add(
                        side,
                        kind,
                        name,
                        item.get("value", ""),
                        occurrence,
                        {k: v for k, v in item.items() if k not in ("name", "value")}
                        if kind == "cookie"
                        else None,
                    )
        counts = {}
        for item in request.get("queryString", []):
            name = item["name"]
            n = counts.get(name, 0)
            counts[name] = n + 1
            add("request", "query", name, item.get("value", ""), n)
        post = request.get("postData", {})
        if "text" in post:
            add("request", "body", "raw-text", post["text"])
            try:
                for name, value in leaves(json.loads(post["text"])):
                    add("request", "json", name, value)
            except (ValueError, TypeError):
                pass
            if post.get("mimeType", "").split(";")[0] == "application/x-www-form-urlencoded":
                for i, (name, value) in enumerate(parse_qsl(post["text"], keep_blank_values=True)):
                    add("request", "form", name, value, i)
        elif post.get("params"):
            for i, item in enumerate(post["params"]):
                add(
                    "request",
                    "form",
                    item["name"],
                    item.get("value"),
                    i,
                    {k: v for k, v in item.items() if k not in ("name", "value")},
                )
        try:
            for name, value in leaves(json.loads(response_text(entry))):
                add("response", "json", name, value)
        except (ValueError, UnicodeError, LookupError):
            pass
        # Exact repeated strings are search candidates, never automatic provenance proof.
        for field, value in rows:
            if field["side"] == "request" and isinstance(value, str) and len(value) >= 8:
                for source in upstream.get(field["valueSha256"], []):
                    candidates.append(
                        {
                            "from": source,
                            "to": field["id"],
                            "status": "candidate",
                            "reason": "same string in an earlier HAR entry; verify chronology and actual consumption",
                        }
                    )
        for field, value in rows:
            if (
                field["side"] == "response"
                and field["kind"] in ("cookie", "json")
                and isinstance(value, str)
                and len(value) >= 8
            ):
                upstream.setdefault(field["valueSha256"], []).append(field["id"])
    return {
        "schema": 1,
        "harSha256": sha(Path(path).read_bytes()),
        "requests": requests,
        "fields": fields,
        "candidateLinks": candidates,
        "links": [],
        "includesValues": include_values,
        "limits": [
            "HAR order is not proof of causal order",
            "dynamic/fixed and JS writers require runtime evidence",
            "headers/query/cookies retain duplicate occurrences; raw body remains separate from parsed fields",
        ],
    }


def annotate(ledger, annotations):
    fields = {f["id"] for f in ledger["fields"]}
    tags = {
        "known",
        "unknown",
        "fixed",
        "dynamic",
        "plaintext",
        "encrypted",
        "local-computation",
        "response-derived",
        "environment-derived",
        "session-bound",
        "risk-related",
        "time-related",
        "one-time",
        "reusable",
        "HttpOnly",
    }
    for item in annotations.get("fields", []):
        if item.get("id") not in fields:
            raise ValueError("Annotation references an unknown field ID")
        if not isinstance(item.get("tags"), list) or not set(item["tags"]).issubset(tags):
            raise ValueError("Unknown field tags")
        if not isinstance(item.get("evidence"), str) or not item["evidence"].strip():
            raise ValueError("Field tags require evidence")
        target = next(f for f in ledger["fields"] if f["id"] == item["id"])
        target["tags"] = item["tags"]
        target["tagEvidence"] = item["evidence"]
    for link in annotations.get("links", []):
        if link.get("from") not in fields or link.get("to") not in fields:
            raise ValueError("Link references an unknown field ID")
        if link.get("status") not in ("confirmed", "rejected", "unproven"):
            raise ValueError("Link status: confirmed|rejected|unproven")
        if not isinstance(link.get("evidence"), str) or not link["evidence"].strip():
            raise ValueError("An evidence reference/explanation is required")
        if link["from"] == link["to"]:
            raise ValueError("A field cannot source itself")
        ledger["links"] = [
            x for x in ledger["links"] if (x["from"], x["to"]) != (link["from"], link["to"])
        ]
        ledger["links"].append({k: link[k] for k in ("from", "to", "status", "evidence")})
    for field in ledger["fields"]:
        if field["side"] == "request":
            field["sourceStatus"] = (
                "confirmed"
                if any(
                    x["to"] == field["id"] and x["status"] == "confirmed" for x in ledger["links"]
                )
                else "unknown"
            )
    return ledger


def render(ledger):
    def cell(value):
        return str(value).replace("|", "\\|").replace("\r", " ").replace("\n", " ")

    out = [
        "# 请求字段来源与依赖",
        "",
        f"HAR SHA-256: `{ledger['harSha256']}`",
        "",
        "相同值只产生候选；confirmed 是附带证据的分析记录，不是工具自动证明。",
        "",
    ]
    for request in ledger["requests"]:
        out += [
            f"## {request['id']} {cell(request['method'])} {cell(request['url'])}",
            "",
            "| 字段 ID | 位置 | 名称 | 值摘要 | 来源状态 |",
            "| --- | --- | --- | --- | --- |",
        ]
        for f in ledger["fields"]:
            if f["request"] == request["id"]:
                out.append(
                    "| "
                    + " | ".join(
                        cell(x)
                        for x in [
                            f["id"],
                            f["side"] + "/" + f["kind"],
                            f["name"],
                            f["valueSha256"][:12],
                            f["sourceStatus"] + " " + ",".join(f.get("tags", [])),
                        ]
                    )
                    + " |"
                )
        out.append("")
    out += ["## 依赖记录", "", "| 来源 | 去向 | 状态 | 证据 |", "| --- | --- | --- | --- |"]
    annotated = {(x["from"], x["to"]) for x in ledger["links"]}
    for link in ledger["links"] + [
        x for x in ledger["candidateLinks"] if (x["from"], x["to"]) not in annotated
    ]:
        out.append(
            "| "
            + " | ".join(cell(link.get(k, "")) for k in ("from", "to", "status"))
            + " | "
            + cell(link.get("evidence", link.get("reason", "")))
            + " |"
        )
    return "\n".join(out) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    create = sub.add_parser("create")
    create.add_argument("--har", type=Path, required=True)
    create.add_argument("--include-values", action="store_true")
    edit = sub.add_parser("annotate")
    edit.add_argument("--ledger", type=Path, required=True)
    edit.add_argument("--annotations", type=Path, required=True)
    view = sub.add_parser("render")
    view.add_argument("--ledger", type=Path, required=True)
    for parser in (create, edit, view):
        parser.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    try:
        if a.action == "create":
            data = build(a.har, a.include_values)
        else:
            data = json.loads(a.ledger.read_text())
            if data.get("schema") != 1:
                raise ValueError("Unknown ledger schema")
            if a.action == "annotate":
                data = annotate(data, json.loads(a.annotations.read_text()))
        if a.action == "render":
            a.output.parent.mkdir(parents=True, exist_ok=True)
            with a.output.open("x", encoding="utf-8") as f:
                f.write(render(data))
        else:
            write_json(a.output, data)
        print(json.dumps({"ok": True, "output": str(a.output)}))
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
