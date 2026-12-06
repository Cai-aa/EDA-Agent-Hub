from __future__ import annotations

import unittest
import sys
import types
from unittest.mock import patch

from ads_mcp.worker import (
    _dataset_blocks,
    _metric_value,
    _parameter_cases,
    _render_template,
    evaluate_rf_metrics,
    jsonable,
)


class WorkerTests(unittest.TestCase):
    def test_jsonable_converts_complex_values(self) -> None:
        self.assertEqual(jsonable(1 + 2j), {"real": 1.0, "imag": 2.0})

    def test_dataset_blocks_supports_both_backends(self) -> None:
        first = type("First", (), {"varblocks": {"SP1.SP": object()}})()
        second = type("Second", (), {"data": {"DC1.DC": object()}})()
        self.assertEqual(_dataset_blocks(first), ["SP1.SP"])
        self.assertEqual(_dataset_blocks(second), ["DC1.DC"])

    def test_parameter_cases_and_template_rendering(self) -> None:
        cases = _parameter_cases({"R": [10, 20], "C": ["1 pF", "2 pF"]}, 10)
        self.assertEqual(len(cases), 4)
        self.assertEqual(_render_template("R={{R}} C={{C}}", cases[0]), "R=10 C=1 pF")

    def test_parameter_case_limit_is_enforced(self) -> None:
        with self.assertRaisesRegex(ValueError, "maximum"):
            _parameter_cases({"A": list(range(11)), "B": list(range(11))}, 100)

    def test_metric_reductions_support_complex_values(self) -> None:
        self.assertEqual(_metric_value([3 + 4j, 0j], reduction="max", component="magnitude"), 5.0)
        self.assertEqual(_metric_value([1, 3], reduction="mean", component="real"), 2.0)
        self.assertEqual(_metric_value([[0.0, 1.0 / 6.0]], reduction="last", component="real"), 1.0 / 6.0)

    def test_evaluate_rf_metrics_reads_dataset_and_reports_goal(self) -> None:
        class Dataset:
            def __init__(self, _path: str):
                pass

            def ivar_names(self, _block: str):
                return ["freq"]

            def values(self, _block: str, variable: str):
                return {"freq": [2.4e9, 2.5e9], "S[1,1]": [0.1 + 0j, 0.2 + 0j]}[variable]

        keysight = types.ModuleType("keysight")
        keysight.__path__ = []
        edatoolbox = types.ModuleType("keysight.edatoolbox")
        edatoolbox.dataset = types.SimpleNamespace(Dataset=Dataset)
        keysight.edatoolbox = edatoolbox
        with patch.dict(sys.modules, {"keysight": keysight, "keysight.edatoolbox": edatoolbox}):
            result = evaluate_rf_metrics(
                {
                    "dataset_path": "result.ds",
                    "block": "SP1.SP",
                    "max_points": 100,
                    "metrics": [
                        {
                            "name": "S11",
                            "kind": "db",
                            "variable": "S[1,1]",
                            "goal": {"operator": "<=", "target": -10},
                        }
                    ],
                }
            )
        self.assertTrue(result["passed"])
        self.assertEqual(result["metrics"][0]["point_count"], 2)


if __name__ == "__main__":
    unittest.main()
