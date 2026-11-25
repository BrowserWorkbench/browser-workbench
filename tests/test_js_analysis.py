"""Check the evidence comparison contract, including cases JSON can disguise."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "skills/js-analysis/scripts/compare_checkpoints.py"


class CheckpointComparison(unittest.TestCase):
    def compare(self, expected, actual, *, raw=False):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, value in [("browser", expected), ("local", actual)]:
                (root / (name + ".json")).write_text(value if raw else json.dumps(value))
            proc = subprocess.run(
                [
                    sys.executable,
                    str(SCRIPT),
                    str(root / "browser.json"),
                    str(root / "local.json"),
                    "--output",
                    str(root / "result.json"),
                ],
                text=True,
                capture_output=True,
                timeout=5,
            )
            result = json.loads(proc.stdout)
            self.assertEqual(result, json.loads((root / "result.json").read_text()))
            return proc.returncode, result

    @staticmethod
    def case(value, input_value="same"):
        return {"input": input_value, "checkpoints": [{"name": "output", "value": value}]}

    def test_object_order_and_js_numeric_equivalence(self):
        code, result = self.compare(self.case({"a": 1, "b": 2}), self.case({"b": 2.0, "a": 1.0}))
        self.assertEqual((code, result["status"]), (0, "match"))

    def test_boolean_and_string_are_not_numbers(self):
        for left, right in [(False, 0), ("42", 42)]:
            with self.subTest(left=left, right=right):
                code, result = self.compare(self.case(left), self.case(right))
                self.assertEqual(code, 1)
                self.assertEqual(result["first_difference"]["reason"], "type")

    def test_first_difference_preserves_sequence(self):
        code, result = self.compare(self.case([1, 2, 3]), self.case([1, 3, 2]))
        self.assertEqual(code, 1)
        self.assertTrue(result["first_difference"]["path"].endswith('["value"][1]'))

    def test_different_input_cannot_pass_on_output_collision(self):
        code, result = self.compare(self.case("same", "A"), self.case("same", "B"))
        self.assertEqual(code, 1)
        self.assertEqual(result["first_difference"]["path"], '$["input"]')

    def test_missing_field_is_not_null(self):
        code, result = self.compare(self.case({"x": None}), self.case({}))
        self.assertEqual(code, 1)
        self.assertEqual(result["first_difference"]["reason"], "missing field")

    def test_empty_duplicate_or_missing_checkpoints_are_unproven(self):
        cases = [
            {"input": 1},
            {"input": 1, "checkpoints": []},
            {"input": 1, "checkpoints": [{"name": "", "value": 1}]},
            {"input": 1, "checkpoints": [{"name": "x", "value": 1}] * 2},
        ]
        for case in cases:
            with self.subTest(case=case):
                code, result = self.compare(case, case)
                self.assertEqual((code, result["status"]), (2, "unproven"))

    def test_nonfinite_and_overflow_are_unproven(self):
        for value in ["NaN", "Infinity", "1e400"]:
            text = '{"input":0,"checkpoints":[{"name":"x","value":' + value + "}]}"
            code, result = self.compare(text, text, raw=True)
            self.assertEqual((code, result["status"]), (2, "unproven"))


if __name__ == "__main__":
    unittest.main()
