"""Compare observed baseline/instrumented runs; never infer an anti-debug cause from HTTP status alone."""

import argparse
import hashlib
import json
from pathlib import Path
from compare_checkpoints import difference
from har_utils import write_json


def load_capture(path):
    def invalid(value):
        raise ValueError("Non-finite JSON: " + value)

    data = json.loads(path.read_text(), parse_constant=invalid)
    if not isinstance(data, dict):
        raise ValueError("Expected a capture object")
    if data.get("schema") != 1 or data.get("kind") != "workbench-hook-capture":
        raise ValueError("Expected collect_hooks capture.json")
    if not isinstance(data.get("events"), list) or not isinstance(data.get("config"), dict):
        raise ValueError("Invalid capture structure")
    return data


def observation(data):
    value = data.get("probe", {}).get("result", {}).get("value")
    if (
        not isinstance(value, dict)
        or "input" not in value
        or not isinstance(value.get("checkpoints"), list)
    ):
        raise ValueError(
            "Probe must return {input, checkpoints:[{name,value}], outcome:{accepted,evidence}}"
        )
    names = []
    for row in value["checkpoints"]:
        if (
            not isinstance(row, dict)
            or not isinstance(row.get("name"), str)
            or not row["name"]
            or "value" not in row
        ):
            raise ValueError("Invalid named checkpoint")
        names.append(row["name"])
    if not names or len(names) != len(set(names)):
        raise ValueError("Need nonempty unique checkpoint names")
    outcome = value.get("outcome", {})
    if (
        type(outcome.get("accepted")) is not bool
        or not isinstance(outcome.get("evidence"), str)
        or not outcome["evidence"].strip()
    ):
        raise ValueError("Outcome needs a boolean accepted and concrete evidence reference")
    return value


def network(data):
    rows = []
    for event in data["events"]:
        if event.get("method") == "Network.responseReceived":
            response = event.get("data", {}).get("response", {})
            rows.append(
                {
                    "url": response.get("url"),
                    "status": response.get("status"),
                    "protocol": response.get("protocol"),
                    "type": event.get("data", {}).get("type"),
                }
            )
    return rows


def summarize(data):
    return {
        "runId": data.get("runId"),
        "surfaces": data["config"].get("surfaces"),
        "functions": data["config"].get("functions", []),
        "points": data["config"].get("points", []),
        "network": network(data),
        "exceptions": [e for e in data["events"] if e.get("method") == "Runtime.exceptionThrown"],
        "pageErrors": [
            e
            for e in data["events"]
            if e.get("method") == "Workbench.hook" and e.get("data", {}).get("kind") == "page-error"
        ],
        "failedRequests": [e for e in data["events"] if e.get("method") == "Network.loadingFailed"],
        "hookInstallations": [
            e
            for e in data["events"]
            if e.get("method") == "Workbench.hook" and e.get("data", {}).get("kind") == "installed"
        ],
    }


def diagnose(baseline, instrumented):
    report = {
        "schema": 1,
        "status": "unproven",
        "cause": "unproven",
        "blockers": [],
        "hypotheses": [],
        "baseline": summarize(baseline),
        "instrumented": summarize(instrumented),
        "networkDifference": difference(network(baseline), network(instrumented)),
        "firstCheckpointDifference": None,
        "limits": [
            "Checkpoint input/outcome are supplied by the case probe, not independently authenticated.",
            "Network ordering can differ with scheduling; no causal inference from status, timing, or value matches.",
            "Explicit points enable Debugger and create scoped false-condition logpoints; no resume or global breakpoint reset is sent.",
            "An empty CDP exception list does not prove no errors; some browser builds suppress delivery.",
        ],
    }
    for name, data in [("baseline", baseline), ("instrumented", instrumented)]:
        if not data.get("ok") or not data.get("cleanup", {}).get("ok"):
            report["blockers"].append(name + ": failed capture or cleanup")
        if data.get("lossDetected"):
            report["blockers"].append(name + ": bounded evidence was lost")
    if any(baseline["config"].get(key) for key in ["surfaces", "functions", "points"]):
        report["blockers"].append("Baseline already has this collector's hooks")
    if baseline.get("probeSHA256") != instrumented.get("probeSHA256") or not baseline.get(
        "probeSHA256"
    ):
        report["blockers"].append("Checkpoint probes differ or are missing")
    try:
        left, right = observation(baseline), observation(instrumented)
    except ValueError as error:
        report["blockers"].append(str(error))
        return report
    report["inputDifference"] = difference(left["input"], right["input"])
    report["outcomes"] = {"baseline": left["outcome"], "instrumented": right["outcome"]}
    if report["inputDifference"]:
        report["blockers"].append(
            "Observed inputs differ; isolate state/time/randomness/upstream response first"
        )
    if not left["outcome"]["accepted"]:
        report["blockers"].append("Baseline has no observed successful outcome")
    rows = lambda v: [{"name": r["name"], "value": r["value"]} for r in v["checkpoints"]]
    report["firstCheckpointDifference"] = difference(rows(left), rows(right))
    report["checkpointNames"] = {
        "baseline": [r["name"] for r in left["checkpoints"]],
        "instrumented": [r["name"] for r in right["checkpoints"]],
    }
    if report["blockers"]:
        return report
    changed = (
        bool(report["firstCheckpointDifference"])
        or left["outcome"]["accepted"] != right["outcome"]["accepted"]
    )
    report["status"] = "observed-divergence" if changed else "matched-observation"
    if changed:
        report["hypotheses"].append(
            {
                "kind": "observation-interference-or-missing-state",
                "next": "Locate the first changed writer/branch and repeat with one hook surface; account for state, time, randomness and upstream responses.",
            }
        )
        if not right["outcome"]["accepted"]:
            report["hypotheses"].append(
                {
                    "kind": "risk-branch-candidate",
                    "next": "Identify the predicate, its consumed inputs, normal path and fallback path. A 403/challenge or fingerprint difference alone cannot prove an anti-debug trigger.",
                }
            )
    else:
        report["hypotheses"].append(
            {
                "kind": "no-output-divergence-at-selected-checkpoints",
                "next": "If debugging still causes pauses, use recorded pause locations/durations to diagnose debug friction; unchanged outputs do not prove all paths equivalent.",
            }
        )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("baseline", type=Path)
    parser.add_argument("instrumented", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = diagnose(load_capture(args.baseline), load_capture(args.instrumented))
        result["files"] = {
            label: {"path": str(p.resolve()), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
            for label, p in [("baseline", args.baseline), ("instrumented", args.instrumented)]
        }
        code = {"matched-observation": 0, "observed-divergence": 1, "unproven": 2}[result["status"]]
        write_json(args.output, result)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"status": "unproven", "error": str(error)}))
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
