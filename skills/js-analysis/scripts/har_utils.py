"""HAR evidence helpers. Keep raw response bytes distinct from decoded text."""

import base64
import hashlib
import json
import re
from pathlib import Path


def load_har(path):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    entries = data.get("log", {}).get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError("HAR has no entries")
    for i, e in enumerate(entries):
        if not isinstance(e.get("request"), dict) or not isinstance(e.get("response"), dict):
            raise ValueError(f"Invalid HAR entry {i}")
    return entries


def response_bytes(entry):
    content = entry["response"].get("content", {})
    if "text" not in content:
        raise ValueError("Response body was not captured")
    if content.get("encoding") == "base64":
        return base64.b64decode(content["text"], validate=True)
    if content.get("encoding") not in (None, ""):
        raise ValueError("Unsupported HAR content encoding")
    # Plain HAR text is already decoded; encode it for artifact storage, not wire identity.
    return content["text"].encode("utf-8")


def response_text(entry):
    content = entry["response"].get("content", {})
    if "text" not in content:
        raise ValueError("Response body was not captured")
    if not content.get("encoding"):
        return content["text"]
    raw = response_bytes(entry)
    mime = content.get("mimeType", "")
    header = next(
        (
            h["value"]
            for h in entry["response"].get("headers", [])
            if h["name"].lower() == "content-type"
        ),
        mime,
    )
    charset = re.search(r'charset\s*=\s*["\']?([\w.-]+)', header, re.I)
    return raw.decode(charset.group(1) if charset else "utf-8", errors="strict")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("x", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False, indent=2, allow_nan=False)
        f.write("\n")
