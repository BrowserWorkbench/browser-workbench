"""Package and verify a single captured dynamic-cookie round without issuing requests."""

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import json
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlsplit
from har_utils import sha, write_json
from compare_checkpoints import difference

MAX_FILE = 32 * 1024 * 1024


def read_json(path):
    if path.stat().st_size > MAX_FILE:
        raise ValueError("JSON evidence exceeds 32 MiB")
    return json.loads(
        path.read_text(),
        parse_constant=lambda x: (_ for _ in ()).throw(ValueError("Non-finite JSON")),
    )


def headers(values, name):
    return [str(v) for k, v in (values or {}).items() if k.lower() == name.lower()]


def cookie_pairs(value):
    result = []
    for item in value.split(";"):
        if "=" in item:
            name, text = item.strip().split("=", 1)
            result.append((name, text))
    return result


def pointer(value, text):
    if text == "":
        return value
    if not isinstance(text, str) or not text.startswith("/"):
        raise ValueError("JSON pointer must be empty or start with /")
    for part in text[1:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if isinstance(value, list):
            if not re.fullmatch(r"0|[1-9][0-9]*", key):
                raise ValueError("Invalid array pointer")
            value = value[int(key)]
        else:
            value = value[key]
    return value


def resolve_file(root, relative):
    root = root.resolve()
    p = (root / relative).resolve()
    if Path(relative).is_absolute() or not p.is_relative_to(root):
        raise ValueError("Evidence path escapes capture directory")
    if not p.is_file() or p.stat().st_size > MAX_FILE:
        raise ValueError("Missing or oversized evidence file")
    return p


def requests(capture):
    groups = defaultdict(list)
    reqextras = defaultdict(list)
    respextras = defaultdict(list)
    for event in capture.get("events", []):
        method = event.get("method")
        p = event.get("data", {})
        rid = p.get("requestId")
        if method == "Network.requestWillBeSent":
            rows = groups[rid]
            if rows and "redirectResponse" in p:
                rows[-1]["response"] = p["redirectResponse"]
                rows[-1]["hasExtra"] = p.get("redirectHasExtraInfo")
                rows[-1]["responseTimestamp"] = p["timestamp"]
            rows.append(
                {
                    "requestId": rid,
                    "hop": len(rows),
                    "request": p["request"],
                    "wallTime": p.get("wallTime"),
                    "timestamp": p.get("timestamp"),
                    "frameId": p.get("frameId"),
                    "loaderId": p.get("loaderId"),
                    "documentURL": p.get("documentURL"),
                    "type": p.get("type"),
                    "eventIndex": event["index"],
                }
            )
        elif method == "Network.requestWillBeSentExtraInfo":
            reqextras[rid].append(p)
        elif method == "Network.responseReceivedExtraInfo":
            respextras[rid].append(p)
        elif method == "Network.responseReceived" and groups[rid]:
            groups[rid][-1].update(
                response=p["response"],
                hasExtra=p.get("hasExtraInfo"),
                responseTimestamp=p.get("timestamp"),
            )
        elif method == "Network.loadingFailed" and groups[rid]:
            groups[rid][-1]["loadingFailed"] = p
    for rid, rows in groups.items():
        expected = [r for r in rows if r.get("hasExtra") is True]
        # Redirect hops share a requestId. Only pair complete extra-info sequences.
        if len(expected) == len(reqextras[rid]) == len(respextras[rid]):
            for row, q, r in zip(expected, reqextras[rid], respextras[rid]):
                row.update(requestExtra=q, responseExtra=r)
        else:
            for row in rows:
                row["extraInfoGap"] = {
                    "expected": len(expected),
                    "requestEvents": len(reqextras[rid]),
                    "responseEvents": len(respextras[rid]),
                }
    bodymap = defaultdict(list)
    for body in capture.get("networkEvidence", {}).get("bodies", []):
        bodymap[(body["requestId"], body["hop"])].append(body)
    result = {}
    for rows in groups.values():
        for row in rows:
            row["bodies"] = bodymap[(row["requestId"], row["hop"])]
            result[(row["requestId"], row["hop"])] = row
    return result


def parse_set_cookie(text, document_url, at):
    parts = text.split(";")
    first = parts.pop(0).strip()
    if "=" not in first:
        raise ValueError("Cookie setter has no name=value")
    name, value = first.split("=", 1)
    if not name or not re.fullmatch(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", name):
        raise ValueError("Unsupported cookie name")
    attrs = {}
    for part in parts:
        key, sep, val = part.strip().partition("=")
        key = key.lower()
        if key in attrs:
            raise ValueError("Duplicate cookie attribute is ambiguous")
        attrs[key] = val if sep else True
    url = urlsplit(document_url)
    default_path = url.path.rsplit("/", 1)[0] or "/"
    domain = attrs.get("domain", url.hostname or "")
    if not isinstance(domain, str):
        raise ValueError("Invalid cookie domain")
    domain = domain.lstrip(".").lower()
    host = (url.hostname or "").lower()
    path = attrs.get("path", default_path)
    if not isinstance(path, str) or not path.startswith("/"):
        path = default_path
    result = {
        "name": name,
        "value": value,
        "domain": domain,
        "hostOnly": "domain" not in attrs,
        "path": path,
        "secure": "secure" in attrs,
        "httpOnly": "httponly" in attrs,
        "sameSite": attrs.get("samesite"),
        "partitioned": "partitioned" in attrs,
        "attributes": attrs,
        "setterURL": document_url,
    }
    result["domainMatchesSetter"] = host == domain or (
        not result["hostOnly"] and host.endswith("." + domain)
    )
    if "max-age" in attrs:
        if not isinstance(attrs["max-age"], str) or not re.fullmatch(r"-?\d+", attrs["max-age"]):
            raise ValueError("Unsupported Max-Age")
        result["expiresAt"] = at + int(attrs["max-age"])
    elif isinstance(attrs.get("expires"), str):
        try:
            result["expiresAt"] = parsedate_to_datetime(attrs["expires"]).timestamp()
        except (ValueError, TypeError, OverflowError):
            result["expiryUnknown"] = True
    return result


def path_matches(request_path, cookie_path):
    return request_path == cookie_path or (
        request_path.startswith(cookie_path)
        and (cookie_path.endswith("/") or request_path[len(cookie_path) :].startswith("/"))
    )


def analyze(capture, root, spec):
    if spec.get("schema") != 1 or not isinstance(spec.get("cookie"), dict):
        raise ValueError("Spec requires schema=1 and cookie")
    allowed = {
        "schema",
        "runId",
        "target",
        "navigation",
        "resources",
        "seeds",
        "cookie",
        "consumption",
        "business",
    }
    if set(spec) - allowed:
        raise ValueError("Unknown spec field")
    rows = requests(capture)
    issues = []
    stages = []
    resources = []
    seed_values = {}

    def issue(stage, reason, severity="unproven", **detail):
        issues.append({"stage": stage, "reason": reason, "severity": severity, **detail})

    def select(ref):
        if (
            not isinstance(ref, dict)
            or set(ref) != {"requestId", "hop"}
            or type(ref["hop"]) is not int
        ):
            raise ValueError("Request reference requires requestId and integer hop")
        return rows[(ref["requestId"], ref["hop"])]

    def body(row):
        if len(row["bodies"]) != 1:
            raise ValueError("Selected response body missing or ambiguous")
        record = row["bodies"][0]
        p = resolve_file(root, record["file"])
        data = p.read_bytes()
        if sha(data) != record["sha256"]:
            raise ValueError("Response body hash mismatch")
        return data, record

    if spec.get("runId") != capture.get("runId") or spec.get("target") != capture.get("target"):
        issue("round", "capture runId/target does not match spec")
    if (
        capture.get("kind") != "workbench-hook-capture"
        or not capture.get("ok")
        or capture.get("lossDetected")
        or not capture.get("cleanup", {}).get("ok")
    ):
        issue("round", "capture failed, lost events, or cleanup is unconfirmed")
    nav = select(spec["navigation"])
    sent = select(spec["consumption"])
    business = select(spec["business"]["source"])
    if nav["type"] != "Document":
        issue("round", "navigation is not a Document request")
    if business is not sent:
        issue(
            "business",
            "business response must belong to the selected consumption request; package later requests as separate steps",
        )
    start = nav.get("wallTime")
    end = sent.get("wallTime")
    if not isinstance(start, (int, float)) or not isinstance(end, (int, float)) or start > end:
        issue("round", "missing or reversed network wall times")
    if sent.get("frameId") != nav.get("frameId") or (
        sent.get("type") != "Document" and sent.get("loaderId") != nav.get("loaderId")
    ):
        issue("round", "consumption belongs to a different frame/navigation")
    if start is not None and end is not None:
        if any(
            r is not nav
            and r is not sent
            and r.get("type") == "Document"
            and r.get("frameId") == nav.get("frameId")
            and start < r.get("wallTime", -1) < end
            for r in rows.values()
        ):
            issue("round", "intervening root navigation mixes sampling rounds")
    for ref in [spec["navigation"], *spec.get("resources", [])]:
        row = select(ref)
        try:
            raw, record = body(row)
            resources.append(
                {
                    "requestId": row["requestId"],
                    "hop": row["hop"],
                    "url": row["request"]["url"],
                    **record,
                }
            )
        except (ValueError, OSError) as e:
            issue("resources", str(e), requestId=row["requestId"], hop=row["hop"])
        if row.get("frameId") != nav.get("frameId") or row.get("loaderId") != nav.get("loaderId"):
            issue(
                "round", "resource frame/loader differs from navigation", requestId=row["requestId"]
            )
        if start is not None and end is not None and not start <= row.get("wallTime", -1) <= end:
            issue(
                "round",
                "resource request outside selected navigation/consumption interval",
                requestId=row["requestId"],
            )
    resource_ids = {(r["requestId"], r["hop"]) for r in resources}
    for seed in spec.get("seeds", []):
        name = seed["name"]
        row = select(seed["source"])
        if name in seed_values:
            raise ValueError("Duplicate seed name")
        if (row["requestId"], row["hop"]) not in resource_ids:
            issue("seeds", "seed is not from a selected same-round resource", name=name)
        try:
            raw, _ = body(row)
            text = raw.decode("utf8")
            if seed["kind"] == "json-pointer":
                value = pointer(json.loads(text), seed["pointer"])
            elif seed["kind"] == "between":
                prefix, suffix = seed["prefix"], seed["suffix"]
                if not prefix or not suffix or text.count(prefix) != 1:
                    raise ValueError("Seed delimiters do not select exactly one value")
                tail = text.split(prefix, 1)[1]
                if suffix not in tail:
                    raise ValueError("Seed suffix missing")
                value = tail.split(suffix, 1)[0]
            else:
                raise ValueError("Seed kind: json-pointer or between")
            seed_values[name] = value
        except (ValueError, UnicodeError, KeyError, IndexError) as e:
            issue("seeds", str(e), name=name)
    writer = spec["cookie"].get("writer", {})
    cookie = None
    written_at = None
    writer_evidence = {}
    try:
        if writer.get("kind") == "js":
            event = next(e for e in capture["events"] if e["index"] == writer["eventIndex"])
            data = event["data"]
            if (
                event["method"] != "Workbench.hook"
                or data.get("kind") != "call"
                or data.get("name") != "document.cookie"
            ):
                raise ValueError("Selected writer is not a document.cookie call")
            text = data["args"][0]
            if not isinstance(text, str):
                raise ValueError("Cookie setter value is truncated or not an observed string")
            outcomes = [
                e["data"]
                for e in capture["events"]
                if e["method"] == "Workbench.hook"
                and e["data"].get("realm") == data["realm"]
                and e["data"].get("callId") == data["callId"]
                and e["data"].get("name") == "document.cookie"
                and e["data"].get("kind") in ["return", "throw"]
            ]
            if len(outcomes) != 1 or outcomes[0]["kind"] != "return":
                raise ValueError("Cookie setter did not have one successful return")
            written_at = data["at"] / 1000
            cookie = parse_set_cookie(text, data["documentURL"], written_at)
            writer_evidence = {
                "kind": "js",
                "eventIndex": event["index"],
                "realm": data["realm"],
                "callId": data["callId"],
                "stack": data.get("stack"),
            }
            if cookie["httpOnly"]:
                issue("write", "JavaScript cannot set HttpOnly", severity="rejected")
        elif writer.get("kind") == "response":
            row = select(writer["source"])
            values = headers(row.get("responseExtra", {}).get("headers"), "set-cookie")
            lines = [line for value in values for line in value.split("\n") if line]
            text = lines[writer["occurrence"]]
            written_at = row["wallTime"] + (row["responseTimestamp"] - row["timestamp"])
            cookie = parse_set_cookie(text, row["request"]["url"], written_at)
            writer_evidence = {
                "kind": "response",
                "source": writer["source"],
                "occurrence": writer["occurrence"],
                "blockedCookies": row.get("responseExtra", {}).get("blockedCookies", []),
            }
            if row is not nav and (row["requestId"], row["hop"]) not in resource_ids:
                issue("round", "Set-Cookie source outside selected resources")
            if any(b.get("cookieLine") == text for b in writer_evidence["blockedCookies"]):
                issue("write", "browser reports Set-Cookie blocked", severity="rejected")
        else:
            raise ValueError("writer kind must be js or response")
    except (ValueError, KeyError, IndexError, StopIteration, TypeError) as e:
        issue("write", str(e))
    if cookie:
        if cookie["name"] != spec["cookie"]["name"]:
            issue("write", "cookie name differs from selection")
        if not cookie["domainMatchesSetter"]:
            issue("scope", "cookie domain does not match setter URL", severity="rejected")
        if start is not None and end is not None and not start - 0.005 <= written_at <= end + 0.005:
            issue(
                "round",
                "writer time outside navigation/consumption interval; JS wall clock must be trustworthy",
            )
        u = urlsplit(sent["request"]["url"])
        host = (u.hostname or "").lower()
        if not (
            host == cookie["domain"]
            or (not cookie["hostOnly"] and host.endswith("." + cookie["domain"]))
        ):
            issue("scope", "request host does not match cookie domain", severity="rejected")
        if not path_matches(u.path or "/", cookie["path"]):
            issue("scope", "request path does not match cookie Path", severity="rejected")
        if cookie["secure"] and u.scheme != "https":
            issue("scope", "Secure cookie over non-HTTPS requires browser-specific trust handling")
        if cookie.get("expiresAt", float("inf")) <= end:
            issue("scope", "cookie was expired/deleted by consumption time", severity="rejected")
        if cookie.get("expiryUnknown"):
            issue("scope", "cookie expiry could not be parsed")
        if not sent.get("requestExtra"):
            issue("send", "actual request extra-info missing or redirect pairing ambiguous")
        actual = headers(sent.get("requestExtra", {}).get("headers"), "cookie")
        pairs = [p for h in actual for p in cookie_pairs(h)]
        same = [v for n, v in pairs if n == cookie["name"]]
        if not same:
            issue(
                "send",
                "cookie absent from actual outgoing Cookie header",
                severity="rejected" if sent.get("requestExtra") else "unproven",
            )
        elif len(same) > 1:
            issue(
                "send",
                "multiple same-name cookies in outgoing header; server precedence is unknown",
            )
        elif same[0] != cookie["value"]:
            issue("send", "outgoing cookie differs from selected write", severity="rejected")
        matching = [
            a
            for a in sent.get("requestExtra", {}).get("associatedCookies", [])
            if a.get("cookie", {}).get("name") == cookie["name"]
            and a["cookie"].get("value") == cookie["value"]
            and a["cookie"].get("domain", "").lstrip(".").lower() == cookie["domain"]
            and a["cookie"].get("path") == cookie["path"]
        ]
        if len(same) == 1 and same[0] == cookie["value"] and len(matching) != 1:
            issue("scope", "associated cookie cannot uniquely bind value to domain/path")
        if len(matching) == 1:
            observed = matching[0]["cookie"]
            if writer.get("kind") == "js" and observed.get("httpOnly"):
                issue(
                    "write",
                    "matching sent value belongs to HttpOnly cookie; JavaScript write does not prove replacement",
                    severity="rejected",
                )
            if bool(observed.get("secure")) != cookie["secure"]:
                issue(
                    "scope",
                    "observed Secure flag differs from selected writer",
                    severity="rejected",
                )
            if (
                writer.get("kind") == "response"
                and bool(observed.get("httpOnly")) != cookie["httpOnly"]
            ):
                issue(
                    "scope",
                    "observed HttpOnly flag differs from selected writer",
                    severity="rejected",
                )
            if (
                cookie["sameSite"]
                and str(observed.get("sameSite", "")).lower() != str(cookie["sameSite"]).lower()
            ):
                issue(
                    "scope", "observed SameSite differs from selected writer", severity="rejected"
                )
        if len(matching) == 1 and matching[0].get("blockedReasons"):
            issue(
                "scope",
                "browser blocked selected associated cookie",
                severity="rejected",
                blockedReasons=matching[0]["blockedReasons"],
            )
        elif (
            len(matching) == 1
            and cookie["partitioned"]
            and not matching[0]["cookie"].get("partitionKey")
        ):
            issue("scope", "partitioned cookie lacks observed partition key")
        writer_evidence["associatedCookies"] = matching
        writer_evidence["outgoingHeaderCookieCount"] = len(same)
        # A later same-name writer is a competing cause even when the bytes happen to match.
        for event in capture["events"]:
            d = event.get("data", {})
            if (
                event.get("method") == "Workbench.hook"
                and d.get("kind") == "call"
                and d.get("name") == "document.cookie"
                and isinstance(d.get("args", [None])[0], str)
                and written_at <= d.get("at", 0) / 1000 <= end
                and event["index"] != writer.get("eventIndex")
                and (
                    d.get("at", 0) / 1000 > written_at
                    or event["index"] > writer.get("eventIndex", -1)
                )
                and d["args"][0].split("=", 1)[0].strip() == cookie["name"]
            ):
                issue(
                    "write",
                    "later same-name JS write competes with selected writer",
                    eventIndex=event["index"],
                )
                break
        for row in rows.values():
            if row.get("responseTimestamp") is None:
                continue
            if writer.get("kind") == "response" and writer.get("source") == {
                "requestId": row["requestId"],
                "hop": row["hop"],
            }:
                continue
            at = row["wallTime"] + row["responseTimestamp"] - row["timestamp"]
            if written_at < at <= end:
                for header in headers(row.get("responseExtra", {}).get("headers"), "set-cookie"):
                    if any(
                        line.split("=", 1)[0].strip() == cookie["name"]
                        for line in header.split("\n")
                    ):
                        issue(
                            "write",
                            "later same-name Set-Cookie competes with selected writer",
                            requestId=row["requestId"],
                        )
    checks = spec["business"].get("checks", [])
    business_checks = []
    if not checks or len(checks) > 32:
        issue(
            "business", "provide 1..32 exact JSON field checks; HTTP status alone is insufficient"
        )
    actual_status = business.get("responseExtra", {}).get(
        "statusCode", business.get("response", {}).get("status")
    )
    if actual_status != spec["business"].get("status"):
        issue(
            "business",
            "response status differs from expected",
            severity="rejected",
            actual=actual_status,
        )
    try:
        raw, record = body(business)
        value = json.loads(raw.decode("utf8"))
        for check in checks:
            actual = pointer(value, check["pointer"])
            diff = difference(check["equals"], actual)
            business_checks.append(
                {"pointer": check["pointer"], "match": diff is None, "difference": diff}
            )
            if diff:
                issue(
                    "business",
                    "business field differs from expected",
                    severity="rejected",
                    pointer=check["pointer"],
                )
    except (ValueError, KeyError, IndexError, UnicodeError, TypeError) as e:
        issue("business", "business JSON field/body unavailable: " + str(e))
    for stage in ["round", "resources", "seeds", "write", "scope", "send", "business"]:
        stages.append(
            {
                "stage": stage,
                "status": "unproven"
                if any(i["severity"] == "unproven" for i in issues if i["stage"] == stage)
                else "rejected"
                if any(i["stage"] == stage for i in issues)
                else "observed",
            }
        )
    status = (
        "unproven"
        if any(i["severity"] == "unproven" for i in issues)
        else "rejected"
        if issues
        else "chain-observed"
    )
    return {
        "schema": 1,
        "kind": "workbench-cookie-round",
        "status": status,
        "runId": capture.get("runId"),
        "target": capture.get("target"),
        "stages": stages,
        "issues": issues,
        "firstIssue": issues[0] if issues else None,
        "resources": resources,
        "seeds": seed_values,
        "cookie": cookie,
        "writer": writer_evidence,
        "consumption": sent,
        "businessChecks": business_checks,
        "generationDependency": "unproven: saved seeds and scripts are evidence inputs; algorithm consumption requires trace or replay comparison",
        "causality": "observed write, scoped outgoing cookie and selected business response; acceptance causality/general validity is not established",
        "baseline": {
            "input": {"seeds": seed_values, "cookieName": spec["cookie"]["name"]},
            "checkpoints": [{"name": "cookie-value", "value": cookie["value"]}],
        }
        if cookie
        else None,
    }


def pack(capture_path, spec_path, out):
    capture = read_json(capture_path)
    spec = read_json(spec_path)
    root = capture_path.parent
    report = analyze(capture, root, spec)
    out.mkdir(mode=0o700)
    shutil.copyfile(capture_path, out / "capture.json")
    shutil.copyfile(spec_path, out / "spec.json")
    for item in capture.get("networkEvidence", {}).get("bodies", []):
        source = resolve_file(root, item["file"])
        target = out / item["file"]
        target.parent.mkdir(parents=True, exist_ok=True)
        if sha(source.read_bytes()) != item["sha256"]:
            raise ValueError("Body hash mismatch before packing")
        if not target.exists():
            shutil.copyfile(source, target)
    write_json(out / "report.json", report)
    if report["baseline"]:
        write_json(out / "browser.json", report["baseline"])
    files = {str(p.relative_to(out)): sha(p.read_bytes()) for p in out.rglob("*") if p.is_file()}
    write_json(
        out / "manifest.json",
        {"schema": 1, "kind": "workbench-cookie-round", "files": files, "status": report["status"]},
    )
    return report


def verify(root):
    manifest = read_json(root / "manifest.json")
    if manifest.get("kind") != "workbench-cookie-round" or not {
        "capture.json",
        "spec.json",
        "report.json",
    }.issubset(manifest.get("files", {})):
        raise ValueError("Invalid cookie round manifest")
    for name, digest in manifest["files"].items():
        if sha(resolve_file(root, name).read_bytes()) != digest:
            raise ValueError("Package hash mismatch: " + name)
    result = analyze(read_json(root / "capture.json"), root, read_json(root / "spec.json"))
    if difference(read_json(root / "report.json"), result):
        raise ValueError("Stored report does not match re-evaluated evidence")
    if result["baseline"] and (
        "browser.json" not in manifest["files"]
        or difference(read_json(root / "browser.json"), result["baseline"])
    ):
        raise ValueError("Browser baseline does not match observed writer")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    inspect = sub.add_parser("inspect")
    inspect.add_argument("--capture", type=Path, required=True)
    inspect.add_argument("--output", type=Path, required=True)
    create = sub.add_parser("pack")
    create.add_argument("--capture", type=Path, required=True)
    create.add_argument("--spec", type=Path, required=True)
    create.add_argument("--out", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("package", type=Path)
    suite = sub.add_parser("suite")
    suite.add_argument("package", type=Path)
    suite.add_argument("--script", type=Path, action="append", required=True)
    suite.add_argument("--result", required=True)
    suite.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.action == "inspect":
            c = read_json(args.capture)
            result = {
                "runId": c["runId"],
                "target": c["target"],
                "requests": list(requests(c).values()),
                "writers": [
                    e
                    for e in c["events"]
                    if e.get("method") == "Workbench.hook"
                    and e.get("data", {}).get("name") == "document.cookie"
                    and e["data"].get("kind") == "call"
                ],
            }
            write_json(args.output, result)
            return 0
        if args.action == "pack":
            result = pack(args.capture, args.spec, args.out)
        else:
            result = verify(args.package)
        if args.action == "suite":
            if not result["baseline"]:
                raise ValueError("No observed cookie value baseline")
            write_json(
                args.output,
                {
                    "schema": 1,
                    "cases": [
                        {
                            "id": "cookie-round",
                            "baseline": str((args.package / "browser.json").resolve()),
                            "repeat": 2,
                            "replay": {
                                "kind": "scripts",
                                "scripts": [str(p.resolve()) for p in args.script],
                                "input": result["baseline"]["input"],
                                "result": args.result,
                                "timeout": 20,
                            },
                        }
                    ],
                },
            )
        print(
            json.dumps(
                {"status": result["status"], "firstIssue": result["firstIssue"]}, ensure_ascii=False
            )
        )
        return {"chain-observed": 0, "rejected": 1, "unproven": 2}[result["status"]]
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        print(json.dumps({"status": "unproven", "error": str(error)}, ensure_ascii=False))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
