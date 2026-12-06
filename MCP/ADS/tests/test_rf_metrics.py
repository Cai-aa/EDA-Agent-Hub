from __future__ import annotations

import cmath
import math
import unittest

from ads_mcp.rf_metrics import calculate_metric, evaluate_goal, summarize


class RFMetricTests(unittest.TestCase):
    def test_db_metric_and_all_points_goal(self) -> None:
        frequencies = [2.4e9, 2.45e9, 2.5e9]
        values = calculate_metric("db", {"value": [0.1 + 0j, 0.2 + 0j, 0.15 + 0j]}, frequencies)
        summary = summarize(values, "max")
        goal = evaluate_goal(values, frequencies, summary, {"operator": "<=", "target": -10.0})
        self.assertAlmostEqual(summary["min"], -20.0)
        self.assertTrue(goal["passed"])
        self.assertEqual(goal["failed_points"], 0)

    def test_group_delay_is_reported_in_nanoseconds(self) -> None:
        frequencies = [1.0e9, 1.1e9, 1.2e9]
        delay = 2.0e-9
        trace = [cmath.exp(-1j * 2.0 * math.pi * frequency * delay) for frequency in frequencies]
        values = calculate_metric("group_delay_ns", {"value": trace}, frequencies)
        for value in values:
            self.assertAlmostEqual(value, 2.0, places=9)

    def test_stability_metrics_accept_s_parameter_map(self) -> None:
        traces = {
            "s11": [0.2 + 0j],
            "s12": [0.02 + 0j],
            "s21": [2.0 + 0j],
            "s22": [0.2 + 0j],
        }
        self.assertGreater(calculate_metric("stability_k", traces, [1.0e9])[0], 1.0)
        self.assertGreater(calculate_metric("stability_mu", traces, [1.0e9])[0], 1.0)

    def test_reduced_goal_supports_mean_values_not_present_in_trace(self) -> None:
        values = [1.0, 4.0]
        summary = summarize(values, "mean")
        result = evaluate_goal(values, [1.0, 2.0], summary, {"scope": "reduced", "operator": "<", "target": 2.0})
        self.assertFalse(result["passed"])
        self.assertEqual(result["failure_samples"][0]["value"], 2.5)


if __name__ == "__main__":
    unittest.main()
