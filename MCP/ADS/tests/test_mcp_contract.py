from __future__ import annotations

import unittest

from ads_mcp.server import ads_submit_em_simulation, mcp


class MCPContractTests(unittest.IsolatedAsyncioTestCase):
    async def test_em_submission_requires_explicit_confirmation(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "confirm=true"):
            ads_submit_em_simulation("missing", "demo_lib", "filter", "layout", "momentum")

    async def test_tools_and_resources_are_discoverable(self) -> None:
        tools = await mcp.list_tools()
        names = {tool.name for tool in tools}
        self.assertTrue(
            {
                "ads_detect_environment",
                "ads_submit_circuit_simulation",
                "ads_get_job_status",
                "ads_dataset_info",
                "ads_evaluate_rf_metrics",
                "ads_detect_em_runtime",
                "ads_submit_em_simulation",
                "ads_get_em_job_status",
                "ads_list_em_jobs",
                "ads_tail_em_job_log",
                "ads_cancel_em_job",
                "ads_list_em_job_artifacts",
                "ads_get_em_result",
                "ads_read_em_sparameter",
                "ads_bridge_ping",
                "ads_bridge_workspace_info",
                "ads_bridge_open_design_window",
                "ads_bridge_edit_schematic",
                "ads_bridge_validate_design",
                "ads_bridge_generate_layout",
                "ads_bridge_manage_window",
                "ads_bridge_run_em_simulation",
                "ads_bridge_data_display_export_image",
                "ads_sweep_netlist_parameters",
                "ads_optimize_netlist_parameters",
            }.issubset(names)
        )
        resources = await mcp.list_resources()
        self.assertIn("ads://environment", {str(item.uri) for item in resources})


if __name__ == "__main__":
    unittest.main()
