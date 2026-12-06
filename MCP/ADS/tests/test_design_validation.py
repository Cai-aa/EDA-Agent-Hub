from __future__ import annotations

import unittest

from ads_mcp.design_validation import validate_design_snapshot


class DesignValidationTests(unittest.TestCase):
    def test_required_ground_controller_and_parameter_pass(self) -> None:
        snapshot = {
            "design_name": "lib:lna:schematic",
            "is_schematic": True,
            "is_layout": False,
            "nets": ["in", "out"],
            "instances": [
                {"name": "R1", "master": "ads_rflib:R:symbol", "parameters": {"R": "50 Ohm"}, "pins": []},
                {"name": "GND1", "master": "ads_rflib:GND:symbol", "parameters": {}, "pins": []},
                {"name": "SP1", "master": "ads_simulation:S_Param:symbol", "parameters": {}, "pins": []},
            ],
        }
        result = validate_design_snapshot(
            snapshot,
            {
                "require_schematic": True,
                "require_ground": True,
                "require_simulation_controller": True,
                "require_nets": True,
                "required_instances": ["R1"],
                "required_parameters": [{"instance": "R1", "parameter": "R"}],
            },
        )
        self.assertTrue(result["passed"])
        self.assertTrue(result["summary"]["has_ground"])
        self.assertTrue(result["summary"]["has_simulation_controller"])

    def test_missing_requirements_return_actionable_errors(self) -> None:
        snapshot = {
            "design_name": "lib:blank:schematic",
            "is_schematic": True,
            "is_layout": False,
            "nets": [],
            "instances": [{"name": "R1", "master": "ads_rflib:R:symbol", "parameters": {}, "pins": []}],
        }
        result = validate_design_snapshot(
            snapshot,
            {"require_ground": True, "require_simulation_controller": True, "require_nets": True},
        )
        self.assertFalse(result["passed"])
        self.assertEqual(
            {issue["code"] for issue in result["issues"] if issue["severity"] == "error"},
            {"GROUND_MISSING", "NO_NETS", "SIMULATION_CONTROLLER_MISSING"},
        )


if __name__ == "__main__":
    unittest.main()
