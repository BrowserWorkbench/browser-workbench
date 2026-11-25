"""Build, verify and execute an iv8 replay package from a selected HAR navigation."""

import argparse
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from urllib.parse import urlsplit
from har_utils import load_har, response_bytes, response_text, sha, write_json


def environment_from_probe(probe, url):
    facts = probe.get("facts", {})
    env = {}
    allowed = {
        "navigator": [
            "userAgent",
            "appVersion",
            "platform",
            "vendor",
            "language",
            "languages",
            "hardwareConcurrency",
            "deviceMemory",
            "maxTouchPoints",
            "webdriver",
            "cookieEnabled",
        ],
        "screen": ["width", "height", "availWidth", "availHeight", "colorDepth", "pixelDepth"],
        "window": [
            "innerWidth",
            "innerHeight",
            "outerWidth",
            "outerHeight",
            "devicePixelRatio",
            "isSecureContext",
        ],
    }
    for section, keys in allowed.items():
        env[section] = {
            key: value
            for key, value in facts.get(section, {}).items()
            if key in keys and not isinstance(value, dict) and value is not None
        }
    u = urlsplit(url)
    env["location"] = {
        "href": url,
        "protocol": u.scheme + ":",
        "hostname": u.hostname or "",
        "port": str(u.port or ""),
        "pathname": u.path or "/",
        "search": ("?" + u.query) if u.query else "",
        "hash": ("#" + u.fragment) if u.fragment else "",
        "origin": u.scheme + "://" + u.netloc,
    }
    return env


def build_package(
    har, entry_index, output, environment=None, state=None, state_phase=None, selection=None
):
    entries = load_har(har)
    if entry_index < 0 or entry_index >= len(entries):
        raise ValueError("Main entry index is out of range")
    main = entries[entry_index]
    url = main["request"]["url"]
    if main["request"].get("method") != "GET":
        raise ValueError("page.load requires an observed GET navigation")
    if urlsplit(url).scheme not in ("http", "https"):
        raise ValueError("Navigation must use http/https")
    html = response_text(main)
    if (
        "html" not in main["response"].get("content", {}).get("mimeType", "").lower()
        and "<" not in html
    ):
        raise ValueError("Selected entry is not an HTML document")
    probe = json.loads(environment.read_text()) if environment else {}
    saved_state = json.loads(state.read_text()) if state else None
    if saved_state is not None:
        saved_state = saved_state.get("state", saved_state)
        if state_phase not in ("before-load", "after-load"):
            raise ValueError("--state requires explicit --state-phase before-load|after-load")
        origin = urlsplit(url).scheme + "://" + urlsplit(url).netloc
        if saved_state.get("origin") != origin:
            raise ValueError("State origin does not match selected navigation")
    selections = json.loads(selection.read_text()) if selection else {}
    if not isinstance(selections, dict):
        raise ValueError("Selection must map resource URL to HAR entry index")
    if any(type(v) is not int for v in selections.values()):
        raise ValueError("Selection values must be integer HAR entry indexes")
    resources = {}
    excluded = []
    groups = {}
    selected = []
    raw = {}
    for i, e in enumerate(entries):
        if i == entry_index:
            continue
        request = e["request"]
        resource_url = request.get("url")
        if main.get("pageref") and e.get("pageref") != main["pageref"]:
            excluded.append({"entry": i, "reason": "different/missing HAR pageref"})
            continue
        if resource_url == url:
            excluded.append(
                {
                    "entry": i,
                    "reason": "another request at navigation URL; build a separate step package",
                }
            )
            continue
        if request.get("method") != "GET":
            excluded.append(
                {
                    "entry": i,
                    "reason": "method-sensitive response cannot be represented by URL-only bundle",
                }
            )
            continue
        try:
            body = response_bytes(e)
            raw[i] = body
            text = response_text(e)
            mime = e["response"].get("content", {}).get("mimeType", "").lower()
            if not (
                mime.startswith("text/") or any(k in mime for k in ("javascript", "json", "xml"))
            ):
                excluded.append(
                    {"entry": i, "reason": "binary/non-text resource retained as evidence only"}
                )
                continue
        except (ValueError, UnicodeError, LookupError) as exc:
            excluded.append({"entry": i, "reason": str(exc)})
            continue
        value = {
            "body": text,
            "status": e["response"].get("status", 200),
            "headers": [[h["name"], h["value"]] for h in e["response"].get("headers", [])],
        }
        groups.setdefault(resource_url, []).append((i, value))
    unknown = set(selections) - set(groups)
    if unknown:
        raise ValueError(
            "Selection contains unavailable resource URL(s): " + ", ".join(sorted(unknown))
        )
    for resource_url, choices in groups.items():
        if resource_url in selections:
            choice = next((c for c in choices if c[0] == selections[resource_url]), None)
            if choice is None:
                raise ValueError("Selected entry does not belong to resource URL")
        else:
            fingerprints = {json.dumps(v, sort_keys=True, ensure_ascii=False) for _, v in choices}
            if len(fingerprints) > 1:
                raise ValueError(
                    f"Ambiguous URL {resource_url}; use --select with one of {[i for i, _ in choices]}"
                )
            choice = choices[0]
        resources[resource_url] = choice[1]
        selected.append({"url": resource_url, "entry": choice[0]})
    snapshot = {
        "baseURL": url,
        "html": html,
        "headers": [[h["name"], h["value"]] for h in main["response"].get("headers", [])],
        "resources": resources,
    }
    report = {
        "mainEntry": entry_index,
        "selected": selected,
        "excluded": excluded,
        "statePhase": state_phase if saved_state else None,
        "stateScope": saved_state.get("cookieScope") if saved_state else None,
        "limits": [
            "URL-only offline responses do not prove HTTP method/body/session equivalence",
            "Captured DOM after script execution is not substituted for original response HTML",
            "Environment mapping includes selected supported scalar fields; native descriptors and fingerprints are not emulated",
            "Cookie restoration is JS-visible only; HttpOnly/partitioned cookies remain evidence, not a complete HTTP cookie jar",
            "This package represents one selected navigation, not all requests or browser lifecycle behavior",
        ],
    }
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    shutil.copyfile(har, output / "capture.har")
    write_json(output / "snapshot.json", snapshot)
    write_json(output / "environment.json", environment_from_probe(probe, url))
    write_json(output / "report.json", report)
    if probe:
        write_json(output / "environment-evidence.json", probe)
    if saved_state is not None:
        write_json(output / "state.json", saved_state)
    (output / "responses").mkdir()
    for index, body in {entry_index: response_bytes(main), **raw}.items():
        (output / "responses" / f"{index:04}.bin").write_bytes(body)
    files = {
        str(p.relative_to(output)): sha(p.read_bytes())
        for p in sorted(output.rglob("*"))
        if p.is_file()
    }
    manifest = {
        "schema": 1,
        "status": "assembled",
        "mainEntry": entry_index,
        "statePhase": report["statePhase"],
        "sourceHarSha256": sha(Path(har).read_bytes()),
        "files": files,
    }
    write_json(output / "manifest.json", manifest)
    return manifest


def verify_package(root):
    root = root.resolve()
    manifest = json.loads((root / "manifest.json").read_text())
    if manifest.get("schema") != 1 or not isinstance(manifest.get("files"), dict):
        raise ValueError("Invalid package manifest")
    required = {"capture.har", "snapshot.json", "environment.json", "report.json"}
    if not required.issubset(manifest["files"]):
        raise ValueError("Manifest is missing required files")
    if manifest.get("statePhase") not in (None, "before-load", "after-load"):
        raise ValueError("Invalid state phase")
    if manifest.get("statePhase") and "state.json" not in manifest["files"]:
        raise ValueError("State phase has no state file")
    for relative, digest in manifest["files"].items():
        p = (root / relative).resolve()
        if not p.is_relative_to(root) or Path(relative).is_absolute():
            raise ValueError("Unsafe package path")
        if not p.is_file() or sha(p.read_bytes()) != digest:
            raise ValueError("Package hash mismatch: " + relative)
    if sha((root / "capture.har").read_bytes()) != manifest["sourceHarSha256"]:
        raise ValueError("HAR identity mismatch")
    return manifest


def js_json(value):
    # Parse data as JSON: object-literal __proto__ has different semantics.
    return "JSON.parse(" + json.dumps(json.dumps(value, ensure_ascii=True)) + ")"


def state_script(state):
    # Preserve the evidence separately; do not flatten cookies into a name-only dict.
    return (
        """((state) => {
      if (location.origin !== state.origin) throw Error('State origin mismatch during replay');
      for (const kind of ['localStorage','sessionStorage']) {
        const values=state[kind]; if (!values || values.unavailable) continue;
        for (const [key,value] of Object.entries(values)) window[kind].setItem(key,value);
      }
      if (Array.isArray(state.cookies)) {
        for (const c of state.cookies) {
          if (c.httpOnly || c.partitionKey || c.partitionKeyOpaque) continue;
          let text=c.name+'='+c.value+'; Path='+(c.path||'/');
          if (c.domain?.startsWith('.')) text+='; Domain='+c.domain;
          if (c.secure) text+='; Secure';
          if (c.sameSite) text+='; SameSite='+c.sameSite;
          if (c.expires>0) text+='; Expires='+new Date(c.expires*1000).toUTCString();
          document.cookie=text;
        }
      }
    })("""
        + js_json(state)
        + ");\n"
    )


def run_package(args):
    manifest = verify_package(args.package)
    root = args.package.resolve()
    snapshot = json.loads((root / "snapshot.json").read_text())
    state = (
        json.loads((root / "state.json").read_text()) if "state.json" in manifest["files"] else None
    )
    for file in (args.output, args.environment_output):
        if file and file.exists():
            raise ValueError("Refusing to overwrite output: " + str(file))
    script = ""
    if state and manifest["statePhase"] == "before-load":
        script += state_script(state)
    script += "window.__iv8__.page.load(" + js_json(snapshot) + ");\n"
    if state and manifest["statePhase"] == "after-load":
        script += state_script(state)
    result = args.result
    if args.environment_output:
        probe = (Path(__file__).parent.parent / "assets/collect_environment.js").read_text()
        result = "({value:(" + result + "),environment:(" + probe + ")(false)})"
    helper = Path(__file__).resolve().parents[2] / "iv8/scripts/run_iv8.py"
    with tempfile.TemporaryDirectory(prefix="workbench-replay-") as temp:
        bootstrap = Path(temp) / "bootstrap.js"
        bootstrap.write_text(script)
        command = [
            args.uv,
            "run",
            "--no-project",
            "--python",
            "3.13",
            "--default-index",
            "https://pypi.org/simple",
            "--script",
            str(helper),
            "--environment",
            str(root / "environment.json"),
            "--script",
            str(bootstrap),
            "--result",
            result,
            "--timeout",
            str(args.timeout),
            "--netlog",
        ]
        if args.advance_ms is not None:
            command += ["--advance-ms", str(args.advance_ms)]
        if args.drain:
            command += ["--drain"]
        try:
            process = subprocess.run(
                command, capture_output=True, text=True, timeout=args.timeout + 180
            )
        except subprocess.TimeoutExpired:
            raise ValueError("iv8 dependency setup/execution exceeded the outer timeout")
    try:
        payload = json.loads(process.stdout)
    except ValueError:
        raise ValueError("iv8 invocation failed: " + process.stderr[-2000:])
    if process.returncode == 0 and args.environment_output:
        combined = payload["result"]
        write_json(args.environment_output, combined["environment"])
        payload["result"] = combined["value"]
    report = {
        "package": str(root),
        "verifiedFiles": len(manifest["files"]),
        "execution": payload,
        "validation": "offline execution only; compare browser checkpoints and verify real consumption separately",
        "coverage": json.loads((root / "report.json").read_text()),
    }
    if args.output:
        write_json(args.output, report)
    print(json.dumps(report, ensure_ascii=False))
    return process.returncode


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    pack = sub.add_parser("pack")
    pack.add_argument("--har", type=Path, required=True)
    pack.add_argument("--entry", type=int, required=True)
    pack.add_argument("--output", type=Path, required=True)
    pack.add_argument("--environment", type=Path)
    pack.add_argument("--state", type=Path)
    pack.add_argument("--state-phase", choices=["before-load", "after-load"])
    pack.add_argument("--select", type=Path)
    verify = sub.add_parser("verify")
    verify.add_argument("package", type=Path)
    run = sub.add_parser("run")
    run.add_argument("package", type=Path)
    run.add_argument("--uv", default="uv")
    run.add_argument("--result", default="({url:location.href,title:document.title})")
    run.add_argument("--output", type=Path)
    run.add_argument("--environment-output", type=Path)
    run.add_argument("--timeout", type=float, default=20)
    run.add_argument("--advance-ms", type=float)
    run.add_argument("--drain", action="store_true")
    a = p.parse_args()
    try:
        if a.action == "run":
            return run_package(a)
        if a.action == "verify":
            result = verify_package(a.package)
        else:
            result = build_package(
                a.har, a.entry, a.output, a.environment, a.state, a.state_phase, a.select
            )
        print(json.dumps({"ok": True, "files": len(result["files"])}))
        return 0
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
