import copy
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/js-analysis/scripts"))
import batch_cases as batch
from summarize_trace import summarize


def capture():
    events = []
    for i, phase in enumerate(["before", "after"]):
        value = {
            "vm": "v",
            "invocation": 1,
            "step": 0,
            "pc": 3,
            "opcode": 7,
            "sp": i,
            "stack": [] if not i else [42],
        }
        events.append(
            {
                "method": "Workbench.hook",
                "data": {
                    "kind": "point",
                    "realm": "r",
                    "seq": i + 1,
                    "pointId": phase,
                    "phase": phase,
                    "value": value,
                },
            }
        )
    return {
        "kind": "workbench-hook-capture",
        "ok": True,
        "cleanup": {"ok": True},
        "lossDetected": False,
        "events": events,
    }


HANDLERS = {
    "handlers": [
        {
            "opcode": 7,
            "meaning": "push observed constant",
            "evidence": "fixture source and paired states",
        }
    ]
}


class TraceTests(unittest.TestCase):
    def test_pairs_states_and_keeps_interpretation_distinct_from_observation(self):
        r = summarize(capture(), HANDLERS)
        self.assertEqual(r["status"], "observed")
        self.assertEqual(r["transitions"][0]["spDelta"], 1)
        self.assertEqual(r["handlers"][0]["interpretationStatus"], "analyst-supplied")

    def test_unknown_opcode_never_becomes_no_op_or_success(self):
        r = summarize(capture())
        self.assertEqual(r["status"], "unproven")
        self.assertEqual(r["coverage"]["unknown"], [7])

    def test_different_vms_cannot_share_an_assumed_handler_meaning(self):
        c = capture()
        other = copy.deepcopy(c["events"])
        for event in other:
            event["data"]["value"]["vm"] = "different-vm"
        c["events"] += other
        self.assertEqual(summarize(c, HANDLERS)["status"], "unproven")

    def test_realms_invocations_and_event_order_cannot_be_mixed(self):
        for field in ["realm", "invocation", "seq"]:
            c = capture()
            after = c["events"][1]["data"]
            if field == "invocation":
                after["value"][field] = 2
            else:
                after[field] = "other" if field == "realm" else 0
            self.assertEqual(summarize(c, HANDLERS)["status"], "unproven", field)

    def test_missing_side_duplicate_loss_and_required_opcode_fail_closed(self):
        for change in ["missing", "duplicate", "loss", "required"]:
            c = capture()
            h = copy.deepcopy(HANDLERS)
            if change == "missing":
                c["events"].pop()
            if change == "duplicate":
                c["events"].append(copy.deepcopy(c["events"][0]))
            if change == "loss":
                c["lossDetected"] = True
            if change == "required":
                h["requiredOpcodes"] = [8]
            self.assertEqual(summarize(c, h)["status"], "unproven", change)


class BatchTests(unittest.TestCase):
    def baseline(self):
        return {"input": {"n": 2}, "checkpoints": [{"name": "out", "value": 4}]}

    def test_type_input_unknown_and_incomplete_coverage_are_checked(self):
        a = self.baseline()
        b = copy.deepcopy(a)
        b["input"]["n"] = "2"
        self.assertEqual(batch.compare_result(a, b)["status"], "diverge")
        for coverage in [
            {"observed": [], "unknown": [99], "complete": True},
            {"observed": [], "unknown": [], "complete": False},
        ]:
            b = copy.deepcopy(a)
            b["coverage"] = coverage
            self.assertEqual(batch.compare_result(a, b)["status"], "unproven")

    def test_suite_rejects_ambiguous_ids_nonfinite_and_excessive_runs(self):
        base = {
            "schema": 1,
            "cases": [
                {
                    "id": "one",
                    "baseline": "b.json",
                    "replay": {"kind": "scripts", "scripts": ["a.js"], "result": "value"},
                }
            ],
        }
        for change in ["duplicate", "path", "timeout", "count"]:
            s = copy.deepcopy(base)
            if change == "duplicate":
                s["cases"] *= 2
            if change == "path":
                s["cases"][0]["id"] = ".."
            if change == "timeout":
                s["cases"][0]["replay"]["timeout"] = float("inf")
            if change == "count":
                s["cases"][0]["repeat"] = 21
            with self.assertRaises(ValueError):
                batch.validate_suite(s)
        with self.assertRaises(ValueError):
            batch.strict_json('{"n":1e999}')

    def test_batch_freezes_sources_keeps_failures_and_reports_instability(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "input.js"
            source.write_text("original")
            (root / "baseline.json").write_text(json.dumps(self.baseline()))
            suite = {
                "schema": 1,
                "cases": [
                    {
                        "id": "two",
                        "baseline": "baseline.json",
                        "repeat": 2,
                        "replay": {"kind": "scripts", "scripts": ["input.js"], "result": "actual"},
                    }
                ],
            }
            file = root / "suite.json"
            file.write_text(json.dumps(suite))
            seen = []

            def fake(argv, folder, timeout):
                at = argv.index("--script", argv.index("--script") + 1)
                frozen = Path(argv[at + 1])
                seen.append(frozen.read_text())
                source.write_text("changed during run")
                value = self.baseline()
                if len(seen) == 2:
                    value["checkpoints"][0]["value"] = 5
                (folder / "execution.json").write_text(json.dumps({"ok": True, "result": value}))
                return {"exitCode": 0, "failure": None}

            with patch.object(batch, "execute", fake), redirect_stdout(io.StringIO()):
                self.assertEqual(batch.run_suite(file, root / "out", "uv"), 1)
            r = json.loads((root / "out/report.json").read_text())
            self.assertEqual(seen, ["original", "original"])
            self.assertEqual(r["matchRate"], 0.5)
            self.assertTrue(r["cases"][0]["unstable"])
            self.assertTrue((root / "out/two/2/comparison.json").is_file())

    def test_missing_coverage_is_not_hidden_by_all_matching_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "input.js").write_text("fixture")
            (root / "baseline.json").write_text(json.dumps(self.baseline()))
            suite = {
                "schema": 1,
                "requiredCoverage": ["branch:odd"],
                "cases": [
                    {
                        "id": "one",
                        "baseline": "baseline.json",
                        "replay": {"kind": "scripts", "scripts": ["input.js"], "result": "actual"},
                    }
                ],
            }
            file = root / "suite.json"
            file.write_text(json.dumps(suite))

            def fake(argv, folder, timeout):
                (folder / "execution.json").write_text(
                    json.dumps({"ok": True, "result": self.baseline()})
                )
                return {"exitCode": 0, "failure": None}

            with patch.object(batch, "execute", fake), redirect_stdout(io.StringIO()):
                self.assertEqual(batch.run_suite(file, root / "out", "uv"), 2)
            r = json.loads((root / "out/report.json").read_text())
            self.assertEqual(r["matchRate"], 1)
            self.assertEqual(r["coverage"]["missing"], ["branch:odd"])

    def test_outer_timeout_kills_worker(self):
        with tempfile.TemporaryDirectory() as tmp:
            r = batch.execute([sys.executable, "-c", "import time;time.sleep(30)"], Path(tmp), 0.15)
            self.assertEqual(r["failure"], "outer-timeout")
            self.assertLess(r["elapsedSeconds"], 3)


if __name__ == "__main__":
    unittest.main()
