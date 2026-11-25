"""Run frozen cases in fresh iv8 workers and compare observed inputs/checkpoints."""

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from compare_checkpoints import difference, read as read_checkpoints
from har_utils import write_json
from replay_case import js_json, verify_package


def strict_json(text):
    def invalid(value):
        raise ValueError("Non-finite JSON: " + value)

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            invalid(value)
        return number

    return json.loads(text, parse_constant=invalid, parse_float=finite)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def validate_suite(suite):
    if (
        not isinstance(suite, dict)
        or suite.get("schema") != 1
        or set(suite) - {"schema", "cases", "requiredCoverage"}
    ):
        raise ValueError("Suite requires schema=1, cases, optional requiredCoverage")
    cases = suite.get("cases")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 100:
        raise ValueError("Need 1..100 cases")
    ids = set()
    attempts = 0
    for case in cases:
        if not isinstance(case, dict) or set(case) - {"id", "baseline", "replay", "repeat"}:
            raise ValueError("Invalid case fields")
        if (
            not isinstance(case.get("id"), str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,80}", case["id"])
            or case["id"] in [".", ".."]
            or case["id"] in ids
        ):
            raise ValueError("Case IDs must be unique safe directory names")
        ids.add(case["id"])
        repeat = case.get("repeat", 1)
        if type(repeat) is not int or not 1 <= repeat <= 20:
            raise ValueError("repeat must be 1..20")
        attempts += repeat
        if not isinstance(case.get("baseline"), str) or not isinstance(case.get("replay"), dict):
            raise ValueError("Case requires baseline path and replay object")
        r = case["replay"]
        kind = r.get("kind")
        allowed = {"kind", "result", "timeout", "advanceMs", "drain"} | (
            {"scripts", "input", "environment", "config"} if kind == "scripts" else {"package"}
        )
        if kind not in ["scripts", "package"] or set(r) - allowed:
            raise ValueError("Use a scripts or package replay")
        if not isinstance(r.get("result"), str) or not 1 <= len(r["result"]) <= 65536:
            raise ValueError("Replay result must be a checkpoint expression")
        if kind == "scripts" and (
            not isinstance(r.get("scripts"), list)
            or not 1 <= len(r["scripts"]) <= 20
            or any(not isinstance(x, str) for x in r["scripts"])
        ):
            raise ValueError("scripts requires 1..20 JS paths")
        if kind == "package" and not isinstance(r.get("package"), str):
            raise ValueError("package requires a path")
        timeout = r.get("timeout", 20)
        if (
            type(timeout) not in [int, float]
            or not math.isfinite(timeout)
            or not 0 < timeout <= 300
        ):
            raise ValueError("timeout must be 0..300 seconds")
        if "advanceMs" in r and (
            type(r["advanceMs"]) not in [int, float]
            or not math.isfinite(r["advanceMs"])
            or not 0 <= r["advanceMs"] <= 86400000
        ):
            raise ValueError("Invalid advanceMs")
        if "drain" in r and type(r["drain"]) is not bool:
            raise ValueError("drain must be boolean")
        for key in ["environment", "config"]:
            if key in r and not isinstance(r[key], str):
                raise ValueError(key + " must be a JSON file path")
    if attempts > 200:
        raise ValueError("Maximum total attempts is 200")
    coverage = suite.get("requiredCoverage", [])
    if (
        not isinstance(coverage, list)
        or len(coverage) > 2000
        or any(not isinstance(x, str) or not x or len(x) > 256 for x in coverage)
        or len(set(coverage)) != len(coverage)
    ):
        raise ValueError("Invalid requiredCoverage")
    return suite


def freeze_case(case, base, folder):
    sources = []
    frozen = folder / "inputs"
    frozen.mkdir()

    def copy(file):
        source = (base / file).resolve()
        if source.stat().st_size > 8 * 1024 * 1024:
            raise ValueError("Input file exceeds 8 MiB: " + str(source))
        data = source.read_bytes()
        if len(data) > 8 * 1024 * 1024:
            raise ValueError("Input file exceeds 8 MiB: " + str(source))
        destination = frozen / (str(len(sources)).zfill(3) + "-" + source.name)
        destination.write_bytes(data)
        sources.append(
            {
                "source": str(source),
                "file": str(destination.relative_to(folder)),
                "sha256": digest(data),
            }
        )
        return destination

    baseline = copy(case["baseline"])
    read_checkpoints(baseline)
    r = dict(case["replay"])
    if r["kind"] == "scripts":
        r["scripts"] = [copy(p) for p in r["scripts"]]
        for key in ["environment", "config"]:
            if key in r:
                r[key] = copy(r[key])
                strict_json(r[key].read_text())
        if "input" in r:
            bootstrap = frozen / "case-input.js"
            bootstrap.write_text("globalThis.__workbenchCaseInput=" + js_json(r["input"]) + ";\n")
            r["scripts"].insert(0, bootstrap)
            sources.append(
                {
                    "source": "suite replay.input",
                    "file": str(bootstrap.relative_to(folder)),
                    "sha256": digest(bootstrap.read_bytes()),
                }
            )
    else:
        original = (base / r["package"]).resolve()
        manifest = verify_package(original)
        destination = frozen / "package"
        destination.mkdir()
        for relative in ["manifest.json", *manifest["files"]]:
            data = (original / relative).read_bytes()
            to = destination / relative
            to.parent.mkdir(parents=True, exist_ok=True)
            to.write_bytes(data)
            sources.append(
                {
                    "source": str(original / relative),
                    "file": str(to.relative_to(folder)),
                    "sha256": digest(data),
                }
            )
        verify_package(destination)
        r["package"] = destination
    write_json(
        folder / "input-manifest.json",
        {"files": sources, "resultSHA256": digest(r["result"].encode())},
    )
    return baseline, r


def command(replay, folder, uv):
    scripts = Path(__file__).resolve().parent
    timeout = replay.get("timeout", 20)
    if replay["kind"] == "scripts":
        helper = scripts.parents[1] / "iv8/scripts/run_iv8.py"
        argv = [
            uv,
            "run",
            "--no-project",
            "--python",
            "3.13",
            "--default-index",
            "https://pypi.org/simple",
            "--script",
            str(helper),
        ]
        for file in replay["scripts"]:
            argv += ["--script", str(file)]
        for field in ["environment", "config"]:
            if field in replay:
                argv += ["--" + field, str(replay[field])]
    else:
        argv = [
            sys.executable,
            str(scripts / "replay_case.py"),
            "run",
            str(replay["package"]),
            "--uv",
            uv,
        ]
    argv += [
        "--result",
        replay["result"],
        "--timeout",
        str(timeout),
        "--output",
        str(folder / "execution.json"),
    ]
    if "advanceMs" in replay:
        argv += ["--advance-ms", str(replay["advanceMs"])]
    if replay.get("drain"):
        argv += ["--drain"]
    return argv


def execute(argv, folder, timeout):
    if os.name != "posix":
        raise ValueError("Batch worker termination currently requires macOS/Linux")
    started = time.monotonic()
    reason = None
    process = None
    stdout = folder / "stdout.txt"
    stderr = folder / "stderr.txt"

    def kill():
        if process:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()

    try:
        with stdout.open("wb") as out, stderr.open("wb") as err:
            process = subprocess.Popen(argv, stdout=out, stderr=err, start_new_session=True)
            while process.poll() is None:
                if time.monotonic() - started > timeout:
                    reason = "outer-timeout"
                    kill()
                    break
                if sum(p.stat().st_size for p in [stdout, stderr] if p.exists()) > 8 * 1024 * 1024:
                    reason = "output-limit"
                    kill()
                    break
                time.sleep(0.05)
    except BaseException:
        kill()
        raise
    remaining = 8 * 1024 * 1024
    for file in [stdout, stderr]:
        if file.stat().st_size > remaining:
            with file.open("r+b") as handle:
                handle.truncate(remaining)
            reason = reason or "output-limit"
        remaining -= file.stat().st_size
    return {
        "exitCode": process.returncode,
        "elapsedSeconds": round(time.monotonic() - started, 3),
        "failure": reason,
    }


def compare_result(baseline, actual):
    # Reuse strict checkpoint validation via the frozen files at the call site.
    input_diff = difference(baseline["input"], actual["input"], '$["input"]')
    rows = lambda d: [{"name": p["name"], "value": p["value"]} for p in d["checkpoints"]]
    cp_diff = difference(rows(baseline), rows(actual), '$["checkpoints"]')
    coverage = actual.get("coverage", {"observed": [], "unknown": [], "complete": True})
    if (
        not isinstance(coverage, dict)
        or not isinstance(coverage.get("observed"), list)
        or not isinstance(coverage.get("unknown"), list)
        or type(coverage.get("complete")) is not bool
        or any(not isinstance(v, str) for v in coverage["observed"])
    ):
        raise ValueError("Invalid actual coverage")
    state = "diverge" if input_diff or cp_diff else "match"
    if not coverage["complete"] or coverage["unknown"]:
        state = "unproven"
    return {
        "status": state,
        "inputDifference": input_diff,
        "firstCheckpointDifference": cp_diff,
        "coverage": coverage,
    }


def run_suite(suite_file, output, uv):
    raw = suite_file.read_bytes()
    suite = validate_suite(strict_json(raw))
    base = suite_file.resolve().parent
    output = output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    output.mkdir(mode=0o700)
    (output / "suite.json").write_bytes(raw)
    report = {
        "schema": 1,
        "suiteSHA256": digest(raw),
        "cases": [],
        "coverage": {},
        "status": "unproven",
        "limits": [
            "Each attempt uses a fresh iv8 worker; no real browser navigation or live network is launched.",
            "Baseline inputs/checkpoints and coverage labels must come from actual case evidence.",
            "Matching selected samples does not prove whole-program equivalence or server acceptance.",
        ],
    }
    interrupted = False
    for case in suite["cases"]:
        folder = output / case["id"]
        folder.mkdir()
        row = {"id": case["id"], "attempts": []}
        report["cases"].append(row)
        try:
            baseline_file, replay = freeze_case(case, base, folder)
            baseline = read_checkpoints(baseline_file)
            for index in range(case.get("repeat", 1)):
                attempt = folder / str(index + 1)
                attempt.mkdir()
                result = {"attempt": index + 1, "status": "unproven"}
                row["attempts"].append(result)
                try:
                    argv = command(replay, attempt, uv)
                    write_json(attempt / "command.json", argv)
                    run = execute(argv, attempt, replay.get("timeout", 20) + 180)
                    result["execution"] = run
                    if run["failure"] or run["exitCode"]:
                        result["status"] = (
                            "timeout"
                            if run["failure"] == "outer-timeout" or run["exitCode"] == 124
                            else "error"
                        )
                        result["error"] = (
                            run["failure"]
                            or "iv8 process failed; see execution/stdout/stderr artifacts"
                        )
                    else:
                        file = attempt / "execution.json"
                        if file.stat().st_size > 8 * 1024 * 1024:
                            raise ValueError("iv8 result exceeds 8 MiB")
                        payload = strict_json(file.read_text())
                        execution = (
                            payload.get("execution") if replay["kind"] == "package" else payload
                        )
                        if not isinstance(execution, dict) or execution.get("ok") is not True:
                            raise ValueError("iv8 did not report successful execution")
                        actual = execution["result"]
                        write_json(attempt / "actual.json", actual)
                        actual = read_checkpoints(attempt / "actual.json")
                        result.update(compare_result(baseline, actual))
                        result["actualSHA256"] = digest(
                            json.dumps(
                                actual, sort_keys=True, ensure_ascii=False, allow_nan=False
                            ).encode()
                        )
                except (OSError, ValueError, TypeError, KeyError) as error:
                    result.update(status="unproven", error=str(error))
                write_json(attempt / "comparison.json", result)
                print(
                    json.dumps(
                        {"case": case["id"], "attempt": index + 1, "status": result["status"]}
                    ),
                    flush=True,
                )
        except KeyboardInterrupt:
            interrupted = True
            row["interrupted"] = True
            if row["attempts"]:
                row["attempts"][-1]["interrupted"] = True
            break
        except (OSError, ValueError, TypeError, KeyError) as error:
            row["error"] = str(error)
        row["unstable"] = len({(x["status"], x.get("actualSHA256")) for x in row["attempts"]}) > 1
    attempts = [a for c in report["cases"] for a in c["attempts"]]
    planned = sum(c.get("repeat", 1) for c in suite["cases"])
    matched = sum(a["status"] == "match" for a in attempts)
    observed = sorted({x for a in attempts for x in a.get("coverage", {}).get("observed", [])})
    missing = sorted(set(suite.get("requiredCoverage", [])) - set(observed))
    report.update(
        interrupted=interrupted,
        plannedAttempts=planned,
        completedAttempts=sum(not a.get("interrupted") for a in attempts),
        matchedAttempts=matched,
        matchRate=matched / planned,
        coverage={"observed": observed, "missing": missing},
    )
    incomplete = (
        interrupted
        or len(attempts) != planned
        or missing
        or any(c.get("error") for c in report["cases"])
        or any(a["status"] not in ["match", "diverge"] for a in attempts)
    )
    report["status"] = "unproven" if incomplete else "diverge" if matched != planned else "match"
    write_json(output / "report.json", report)
    print(
        json.dumps(
            {
                "status": report["status"],
                "matched": matched,
                "planned": planned,
                "missingCoverage": missing,
                "report": str(output / "report.json"),
            }
        ),
        flush=True,
    )
    return {"match": 0, "diverge": 1, "unproven": 2}[report["status"]]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--suite", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--uv", default="uv")
    a = p.parse_args()

    def stop(signum, frame):
        raise KeyboardInterrupt()

    previous = signal.signal(signal.SIGTERM, stop)
    try:
        return run_suite(a.suite, a.out, a.uv)
    except (OSError, ValueError, TypeError, KeyError) as error:
        print(json.dumps({"status": "unproven", "error": str(error)}))
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
