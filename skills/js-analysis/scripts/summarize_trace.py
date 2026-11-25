"""Pair selected VM before/after points; preserve unknown opcodes and incomplete evidence."""

import argparse
import json
from pathlib import Path
from compare_checkpoints import difference
from har_utils import write_json


def token(value):
    if type(value) is int or isinstance(value, str) and value:
        return json.dumps(value, ensure_ascii=False)
    raise ValueError("Opcode/invocation must be an integer or nonempty string")


def summarize(capture, handlers=None):
    if capture.get("kind") != "workbench-hook-capture":
        raise ValueError("Expected collect_hooks capture.json")
    definitions = {}
    for item in (handlers or {}).get("handlers", []):
        key = token(item["opcode"])
        if (
            key in definitions
            or not isinstance(item.get("meaning"), str)
            or not item["meaning"].strip()
            or not isinstance(item.get("evidence"), str)
            or not item["evidence"].strip()
        ):
            raise ValueError("Handlers require unique opcodes, meaning and evidence")
        definitions[key] = item
    issues, steps, sinks, observed, branches = [], {}, [], {}, set()
    if not capture.get("ok") or not capture.get("cleanup", {}).get("ok"):
        issues.append("Capture or cleanup failed")
    if capture.get("lossDetected"):
        issues.append("Capture reports lost evidence")
    tracking = capture.get("pointTracking", {})
    if tracking.get("shifted") or tracking.get("captureErrors") or tracking.get("unresolved"):
        issues.append("Unresolved/shifted point or capture expression error")
    for row in capture.get("events", []):
        if row.get("method") != "Workbench.hook":
            continue
        event = row.get("data", {})
        if event.get("kind") == "point-error":
            issues.append("Point capture failed: " + str(event.get("pointId")))
        if event.get("kind") != "point":
            continue
        value, phase = event.get("value"), event.get("phase")
        if phase == "sink":
            sinks.append({"realm": event.get("realm"), "seq": event.get("seq"), "value": value})
        if phase not in ["before", "after"]:
            continue
        try:
            if (
                not isinstance(value, dict)
                or not isinstance(value.get("vm"), str)
                or not value["vm"]
            ):
                raise ValueError("Missing VM name")
            op = token(value["opcode"])
            invocation = token(value["invocation"])
            if type(value["step"]) is not int or value["step"] < 0:
                raise ValueError("Step must be a nonnegative integer")
            for name in ["pc", "sp"]:
                if type(value[name]) is not int or value[name] < 0:
                    raise ValueError(name + " must be a nonnegative integer")
            if not isinstance(value.get("stack"), list):
                raise ValueError("Stack must be an explicitly selected array slice")
            realm = event["realm"]
            seq = event["seq"]
            if not isinstance(realm, str) or type(seq) is not int:
                raise ValueError("Missing event identity")
            key = (realm, value["vm"], invocation, value["step"])
            pair = steps.setdefault(key, {})
            if phase in pair:
                raise ValueError("Duplicate phase for this invocation/step")
            pair[phase] = {"seq": seq, "pointId": event["pointId"], "value": value}
            item = observed.setdefault(
                op,
                {
                    "opcode": value["opcode"],
                    "beforeCount": 0,
                    "afterCount": 0,
                    "pcs": set(),
                    "examples": [],
                },
            )
            item[phase + "Count"] += 1
            item["pcs"].add(value["pc"])
            if "branch" in value:
                if not isinstance(value["branch"], str):
                    raise ValueError("Branch must be a string label")
                branches.add(value["branch"])
        except (ValueError, KeyError, TypeError) as error:
            issues.append(f"Invalid point {event.get('pointId')}: {error}")
    transitions = []
    if len({key[1] for key in steps}) > 1:
        issues.append(
            "Multiple VM names in one summary; split captures before assigning handler meanings"
        )
    for (realm, vm, invocation, step), pair in steps.items():
        row = {"realm": realm, "vm": vm, "invocation": json.loads(invocation), "step": step, **pair}
        if set(pair) != {"before", "after"}:
            issues.append(f"Unpaired state: {vm}/{invocation}/{step}")
        else:
            before, after = pair["before"]["value"], pair["after"]["value"]
            if (
                pair["after"]["seq"] <= pair["before"]["seq"]
                or token(before["opcode"]) != token(after["opcode"])
                or before["pc"] != after["pc"]
            ):
                issues.append(f"Invalid transition order/identity: {vm}/{invocation}/{step}")
            row["stackDifference"] = difference(before["stack"], after["stack"])
            row["spDelta"] = after["sp"] - before["sp"]
            op = observed[token(before["opcode"])]
            if len(op["examples"]) < 3:
                op["examples"].append(row)
        transitions.append(row)
    if not steps:
        issues.append("No VM state pairs observed")
    table, unknown = [], []
    for key, row in observed.items():
        definition = definitions.get(key)
        if definition is None:
            unknown.append(row["opcode"])
        table.append(
            {
                **row,
                "pcs": sorted(row["pcs"]),
                "interpretation": definition,
                "interpretationStatus": "analyst-supplied" if definition else "unknown",
            }
        )
    if unknown:
        issues.append("Unknown opcodes remain")
    required = (handlers or {}).get("requiredOpcodes", [])
    missing = [op for op in required if token(op) not in observed]
    if missing:
        issues.append("Required opcodes were not observed")
    point_ids = sorted(
        {
            e["data"]["pointId"]
            for e in capture.get("events", [])
            if e.get("method") == "Workbench.hook" and e.get("data", {}).get("kind") == "point"
        }
    )
    coverage = {
        "observed": ["opcode:" + key for key in observed]
        + ["branch:" + b for b in sorted(branches)]
        + ["point:" + p for p in point_ids],
        "unknown": unknown,
        "complete": not issues,
    }
    return {
        "schema": 1,
        "status": "unproven" if issues else "observed",
        "runId": capture.get("runId"),
        "scope": "Selected points, invocations and state slices only; not whole-VM equivalence",
        "coverage": coverage,
        "issues": issues,
        "missingOpcodes": missing,
        "handlers": table,
        "transitions": transitions,
        "sinks": sinks,
        "pointTracking": tracking,
        "limits": [
            "PC/stack/read/write labels are chosen by the analyst; no automatic decoder or handler semantics inference.",
            "Different realms/runs/invocations are never paired together.",
        ],
    }


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("capture", type=Path)
    p.add_argument("--handlers", type=Path)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    try:
        result = summarize(
            json.loads(a.capture.read_text()),
            json.loads(a.handlers.read_text()) if a.handlers else None,
        )
        write_json(a.output, result)
        print(
            json.dumps(
                {
                    "status": result["status"],
                    "transitions": len(result["transitions"]),
                    "unknown": result["coverage"]["unknown"],
                }
            )
        )
        return 0 if result["status"] == "observed" else 2
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"status": "unproven", "error": str(error)}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
