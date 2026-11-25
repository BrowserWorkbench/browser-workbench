"""Compare ordered named JS checkpoints and report the first typed difference."""

import argparse
import json
import math
from pathlib import Path


def kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return {str: "string", list: "array", dict: "object"}[type(value)]


def difference(expected, actual, path="$"):
    if kind(expected) != kind(actual):
        return {"path": path, "reason": "type", "expected": expected, "actual": actual}
    if isinstance(expected, dict):
        for key in list(expected) + [k for k in actual if k not in expected]:
            at = path + "[" + json.dumps(key, ensure_ascii=False) + "]"
            if key not in actual or key not in expected:
                return {
                    "path": at,
                    "reason": "missing field",
                    "expected_present": key in expected,
                    "actual_present": key in actual,
                }
            if found := difference(expected[key], actual[key], at):
                return found
    elif isinstance(expected, list):
        for i in range(min(len(expected), len(actual))):
            if found := difference(expected[i], actual[i], f"{path}[{i}]"):
                return found
        if len(expected) != len(actual):
            return {
                "path": path,
                "reason": "length",
                "expected": len(expected),
                "actual": len(actual),
            }
    elif expected != actual:
        return {"path": path, "reason": "value", "expected": expected, "actual": actual}
    return None


def read(path):
    def invalid(value):
        raise ValueError("Non-finite JSON number: " + value)

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            invalid(value)
        return number

    value = json.loads(
        path.read_text(encoding="utf-8-sig"), parse_constant=invalid, parse_float=finite
    )
    if (
        not isinstance(value, dict)
        or "input" not in value
        or not isinstance(value.get("checkpoints"), list)
    ):
        raise ValueError("Expected input and checkpoints fields")
    names = []
    for row in value["checkpoints"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("name"), str)
            or not row["name"]
            or "value" not in row
        ):
            raise ValueError("Every checkpoint requires name and value")
        names.append(row["name"])
    if not names or len(set(names)) != len(names):
        raise ValueError("Checkpoint names must be nonempty as a set and unique")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("browser", type=Path)
    parser.add_argument("local", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    try:
        expected, actual = read(args.browser), read(args.local)
        diff = difference(expected["input"], actual["input"], '$["input"]')
        if diff is None:
            # Ignore unrelated metadata; checkpoint ordering, names and values are the contract.
            rows = lambda data: [
                {"name": r["name"], "value": r["value"]} for r in data["checkpoints"]
            ]
            diff = difference(rows(expected), rows(actual), '$["checkpoints"]')
        result = {
            "status": "diverge" if diff else "match",
            "first_difference": diff,
            "browser_checkpoints": len(expected["checkpoints"]),
            "local_checkpoints": len(actual["checkpoints"]),
        }
        code = 1 if diff else 0
    except (ValueError, OSError, TypeError) as exc:
        result, code = {"status": "unproven", "error": str(exc)}, 2
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    print(text, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
