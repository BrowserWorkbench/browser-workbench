"""Compare selected browser surfaces and rank observed environment gaps."""

import argparse
import json
from pathlib import Path


def classify(path):
    if path.startswith("descriptors"):
        return "prototype-descriptor", "Compare ownership, descriptors and receiver/brand semantics"
    for needles, module, action in [
        (
            ["canvas", "webgl", "screen", "plugins", "devicePixelRatio"],
            "fingerprint",
            "Locate the consumer before patching a fingerprint value",
        ),
        (
            ["navigator", "userAgentData"],
            "navigator",
            "Fit supported iv8 environment fields to this browser sample",
        ),
        (
            ["timezone"],
            "time",
            "Check timezone and time configuration separately from frozen timestamps",
        ),
        (
            ["window", "document"],
            "dom-window",
            "Check actual DOM/lifecycle requirements and supported environment fields",
        ),
    ]:
        if any(word in path for word in needles):
            return module, action
    return "other", "Inspect this observed difference before choosing a patch"


def compare(browser, local):
    # Accept the existing iv8 helper's JSON envelope as well as raw probes.
    browser, local = [
        data["result"] if data.get("ok") is True and isinstance(data.get("result"), dict) else data
        for data in (browser, local)
    ]
    for data in (browser, local):
        if data.get("schema") != 1 or not isinstance(data.get("facts"), dict) or not data["facts"]:
            raise ValueError("Expected a nonempty schema:1 environment probe")
        if not isinstance(data.get("descriptors"), dict):
            raise ValueError("Missing descriptors map")
    rows = []

    def visit(expected, actual, path, missing=False):
        if isinstance(expected, dict) and "unavailable" in expected:
            rows.append({"path": path, "kind": "unproven", "browser": expected, "local": actual})
            return
        if missing or (isinstance(actual, dict) and "unavailable" in actual):
            rows.append(
                {
                    "path": path,
                    "kind": "missing-or-unavailable",
                    "browser": expected,
                    "local": actual,
                }
            )
            return
        if isinstance(expected, dict) and isinstance(actual, dict):
            for key, value in expected.items():
                visit(value, actual.get(key), path + "." + key, key not in actual)
        elif type(expected) is not type(actual) and not (
            type(expected) in (float, int) and type(actual) in (float, int)
        ):
            rows.append({"path": path, "kind": "type", "browser": expected, "local": actual})
        elif expected != actual:
            rows.append({"path": path, "kind": "value", "browser": expected, "local": actual})

    for section in ["facts", "descriptors"]:
        visit(browser[section], local[section], section)
    modules = {}
    for row in rows:
        module, action = classify(row["path"])
        row["module"] = module
        item = modules.setdefault(
            module, {"module": module, "differences": 0, "unproven": 0, "action": action}
        )
        item["unproven" if row["kind"] == "unproven" else "differences"] += 1
    incomplete = any(row["kind"] == "unproven" for row in rows) or bool(
        browser.get("errors") or local.get("errors")
    )
    drift = any(row["kind"] != "unproven" for row in rows)
    return {
        "status": "diverge" if drift else "unproven" if incomplete else "match",
        "scope": "selected facts/descriptors; excludes URL, capture time and session secrets",
        "differences": rows,
        "modules": sorted(modules.values(), key=lambda r: (-r["differences"], r["module"])),
        "browser_errors": browser.get("errors", []),
        "local_errors": local.get("errors", []),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("browser", type=Path)
    parser.add_argument("local", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = compare(json.loads(args.browser.read_text()), json.loads(args.local.read_text()))
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "differences": len(result["differences"]),
                    "output": str(args.output),
                }
            )
        )
        return {"match": 0, "diverge": 1, "unproven": 2}[result["status"]]
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        print(json.dumps({"status": "unproven", "error": str(exc)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
