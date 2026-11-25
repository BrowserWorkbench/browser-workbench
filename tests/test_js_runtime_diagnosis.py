import copy
import importlib.util
import sys
import unittest
from pathlib import Path

scripts = Path(__file__).resolve().parents[1] / "skills/js-analysis/scripts"
sys.path.insert(0, str(scripts))
import diagnose_runtime as runtime


def capture():
    return {
        "schema": 1,
        "kind": "workbench-hook-capture",
        "runId": "a",
        "config": {"surfaces": []},
        "ok": True,
        "cleanup": {"ok": True},
        "lossDetected": False,
        "probeSHA256": "same",
        "events": [],
        "probe": {
            "result": {
                "value": {
                    "input": {"seed": "fixed"},
                    "checkpoints": [{"name": "writer", "value": "token"}],
                    "outcome": {
                        "accepted": True,
                        "evidence": "fixture /consume response accepted=true",
                    },
                }
            }
        },
    }


class RuntimeDiagnosisTests(unittest.TestCase):
    def test_matched_observation_does_not_prove_cause(self):
        a = capture()
        b = copy.deepcopy(a)
        b["config"]["surfaces"] = ["fetch"]
        r = runtime.diagnose(a, b)
        self.assertEqual(r["status"], "matched-observation")
        self.assertEqual(r["cause"], "unproven")

    def test_missing_input_state_prevents_anti_debug_conclusion(self):
        a = capture()
        b = copy.deepcopy(a)
        b["probe"]["result"]["value"]["input"]["seed"] = "changed"
        self.assertEqual(runtime.diagnose(a, b)["status"], "unproven")

    def test_first_divergence_and_risk_candidate(self):
        a = capture()
        b = copy.deepcopy(a)
        v = b["probe"]["result"]["value"]
        v["checkpoints"][0]["value"] = "fallback"
        v["outcome"]["accepted"] = False
        r = runtime.diagnose(a, b)
        self.assertEqual(r["status"], "observed-divergence")
        self.assertIn("writer", str(r["firstCheckpointDifference"]) + str(a))
        self.assertEqual(r["firstCheckpointDifference"]["expected"], "token")
        self.assertTrue(any(h["kind"] == "risk-branch-candidate" for h in r["hypotheses"]))
        self.assertEqual(r["cause"], "unproven")

    def test_http_status_alone_and_baseline_failure_are_not_proof(self):
        a = capture()
        b = copy.deepcopy(a)
        b["events"] = [
            {
                "method": "Network.responseReceived",
                "data": {"response": {"url": "/challenge", "status": 403}},
            }
        ]
        self.assertEqual(runtime.diagnose(a, b)["status"], "matched-observation")
        a["probe"]["result"]["value"]["outcome"]["accepted"] = False
        self.assertEqual(runtime.diagnose(a, b)["status"], "unproven")

    def test_losses_changed_probe_cleanup_or_missing_checkpoints_are_unproven(self):
        for field, value in [
            ("lossDetected", True),
            ("probeSHA256", "other"),
            ("cleanup", {"ok": False}),
            ("probe", {}),
        ]:
            a = capture()
            b = copy.deepcopy(a)
            b[field] = value
            self.assertEqual(runtime.diagnose(a, b)["status"], "unproven", field)


if __name__ == "__main__":
    unittest.main()
