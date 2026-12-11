import asyncio
from unittest.mock import patch
from easyeda_agent_mcp import server
from easyeda_agent_mcp.models import PinExpectation
from easyeda_agent_mcp.session import Sessions

EXPECTED_TOOLS = {
    "easyeda_detect_environment", "easyeda_get_capabilities", "easyeda_list_sessions", "easyeda_list_documents",
    "easyeda_bind_target", "easyeda_search_docs", "easyeda_get_api_doc", "easyeda_inspect_project",
    "easyeda_inspect_document", "easyeda_inspect_pins", "easyeda_inspect_pcb_pad_neighborhood",
    "easyeda_inspect_pcb_open_connections", "easyeda_get_pcb_routing_history",
    "easyeda_search_library", "easyeda_inspect_library_device",
    "easyeda_query_schematic_nets", "easyeda_check_design", "easyeda_compare_designs", "easyeda_review_design",
    "easyeda_preview_change", "easyeda_apply_change", "easyeda_save_and_verify",
    "easyeda_build_fabrication_package"}


def test_discoverability_and_closed_write_surface():
    async def scenario():
        tools = await server.mcp.list_tools()
        assert {tool.name for tool in tools} == EXPECTED_TOOLS
        resources = await server.mcp.list_resources()
        assert {str(resource.uri) for resource in resources} == {"easyeda://capabilities", "easyeda://agent-instructions"}
        review = next(tool for tool in tools if tool.name == "easyeda_review_design")
        schema = review.input_schema
        assert "expectations" in schema["properties"]
        assert "confirm" not in schema["properties"]
        assert all(item.input_schema["additionalProperties"] is False for item in tools)
        from mcp.server.mcpserver.exceptions import ToolError
        import pytest
        with pytest.raises(ToolError, match="INVALID_ARGUMENT"):
            await server.mcp.call_tool("easyeda_inspect_project", {"binding_id": "x", "js": "bad"})
        with pytest.raises(ToolError, match="INVALID_ARGUMENT"):
            await server.mcp.call_tool("easyeda_build_fabrication_package", {"binding_id": "x", "extra_field": 1})
        fab = next(tool for tool in tools if tool.name == "easyeda_build_fabrication_package")
        assert "include_step" in fab.input_schema["properties"]
        assert "allow_diagnostic_on_check_failure" in fab.input_schema["properties"]
    asyncio.run(scenario())


def test_offline_tools_and_errors(settings):
    async def scenario():
        with patch.object(server, "settings", settings), patch.object(server, "sessions", Sessions(settings)):
            listing = await server.easyeda_list_sessions("minimal.eprj3")
            session_id = listing["sessions"][0]["session_id"]
            docs = await server.easyeda_list_documents(session_id)
            doc = next(doc for doc in docs["documents"] if doc["scope"] == "page-a")
            bound = await server.easyeda_bind_target(session_id, doc["document_id"])
            binding_id = bound["binding_id"]
            project = await server.easyeda_inspect_project(binding_id)
            assert project["authoritative"] is False and project["revision"]
            inspected = await server.easyeda_inspect_document(binding_id, limit=1)
            assert len(inspected["entities"]) == 1 and inspected["pagination"]["entities"]["next_offset"] == 1
            pins = await server.easyeda_inspect_pins(binding_id, "c1")
            assert len(pins["pins"]) == 2 and pins["complete"] is False
            netlist = await server.easyeda_query_schematic_nets(binding_id)
            assert netlist["error"]["code"] == "UNSUPPORTED_CAPABILITY"
            check = await server.easyeda_check_design(binding_id)
            assert check["status"] == "unavailable"
            review = await server.easyeda_review_design(binding_id, [PinExpectation(page="page-a", component="c1", pin="1", unit="1", net="VCC")])
            assert review["status"] == "unavailable" and not review["authoritative"]
            assert (await server.easyeda_inspect_project("wrong"))["error"]["code"] == "TARGET_MISMATCH"
            comparison = await server.easyeda_compare_designs("minimal.eprj3", "minimal.eprj3")
            assert comparison["changes"] == [] and comparison["authoritative"] is False
    asyncio.run(scenario())
