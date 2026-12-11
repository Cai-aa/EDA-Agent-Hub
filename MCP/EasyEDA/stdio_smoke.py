"""Real MCP stdio integration using only self-owned offline fixture copies."""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from easyeda_agent_mcp.project import manifest
from easyeda_agent_mcp.settings import Settings


def payload(result):
    assert not result.is_error, result
    value = result.structured_content
    if value is None:
        value = json.loads(result.content[0].text)
    # SDK versions may wrap a dict return in a result property.
    if set(value) == {"result"} and isinstance(value["result"], dict):
        value = value["result"]
    assert value.get("ok") is not False, value
    return value


async def smoke() -> None:
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="easyeda-mcp-smoke-") as directory:
        workspace = Path(directory)
        fixture = workspace / "minimal.eprj3"
        shutil.copytree(root / "tests/fixtures/minimal.eprj3", fixture)
        options = Settings(workspace=workspace)
        baseline = manifest(fixture, options)
        environment = dict(os.environ)
        environment.update(EASYEDA_MCP_WORKSPACE=str(workspace), EASYEDA_MCP_MODE="read_only",
                           EASYEDA_MCP_TRANSPORT="offline", EASYEDA_MCP_NATIVE_MCP="0", PYTHONUTF8="1")
        # Never inherit a user's optional executable/cache into this offline test.
        environment.pop("EASYEDA_MCP_CLI", None)
        environment.pop("EASYEDA_MCP_CACHE", None)
        parameters = StdioServerParameters(command=sys.executable, args=["-m", "easyeda_agent_mcp"],
                                            cwd=str(root), env=environment)
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = await client.list_tools()
                resources = await client.list_resources()
                assert len(tools.tools) == 23
                assert {str(item.uri) for item in resources.resources} == {"easyeda://capabilities", "easyeda://agent-instructions"}
                for uri in ("easyeda://capabilities", "easyeda://agent-instructions"):
                    resource = await client.read_resource(uri)
                    assert resource.contents
                listing = payload(await client.call_tool("easyeda_list_sessions", {"project": "minimal.eprj3"}))
                session_id = listing["sessions"][0]["session_id"]
                docs = payload(await client.call_tool("easyeda_list_documents", {"session_id": session_id}))
                document_id = next(doc["document_id"] for doc in docs["documents"] if doc["scope"] == "page-a")
                binding = payload(await client.call_tool("easyeda_bind_target", {"session_id": session_id, "document_id": document_id}))
                bound = {"binding_id": binding["binding_id"]}
                project = payload(await client.call_tool("easyeda_inspect_project", bound))
                document = payload(await client.call_tool("easyeda_inspect_document", {**bound, "limit": 1}))
                pins = payload(await client.call_tool("easyeda_inspect_pins", {**bound, "component_id": "c1"}))
                comparison = payload(await client.call_tool("easyeda_compare_designs", {"before": "minimal.eprj3", "after": "minimal.eprj3"}))
                check = payload(await client.call_tool("easyeda_check_design", bound))
                review = payload(await client.call_tool("easyeda_review_design", {**bound, "expectations": [
                    {"page": "page-a", "component": "c1", "pin": "1", "unit": "1", "net": "VCC"}]}))
                assert project["authoritative"] is False and document["authoritative"] is False
                assert len(pins["pins"]) == 2
                assert comparison["changes"] == [] and comparison["authoritative"] is False
                assert check["status"] == review["status"] == "unavailable"
                # Structured stable error, not a fabricated empty authoritative netlist.
                denied = await client.call_tool("easyeda_query_schematic_nets", bound)
                denied_value = denied.structured_content or json.loads(denied.content[0].text)
                assert denied_value["error"]["code"] == "UNSUPPORTED_CAPABILITY"
                rejected = await client.call_tool("easyeda_inspect_project", {**bound, "js": "evil"})
                assert rejected.is_error
                request = {**bound, "preview_id": "not-a-preview", "target_digest": "wrong", "base_revision": "wrong", "confirm": True}
                for name in ("easyeda_apply_change", "easyeda_save_and_verify"):
                    rejected_write = await client.call_tool(name, request)
                    value = rejected_write.structured_content or json.loads(rejected_write.content[0].text)
                    assert value["error"]["code"] == "READ_ONLY_MODE"
                coerced = await client.call_tool("easyeda_apply_change", {**request, "confirm": "true"})
                assert coerced.is_error
                fab_offline = await client.call_tool("easyeda_build_fabrication_package", bound)
                fab_val = fab_offline.structured_content or json.loads(fab_offline.content[0].text)
                assert fab_val["error"]["code"] == "UNSUPPORTED_CAPABILITY"
                fab_bad_bool = await client.call_tool("easyeda_build_fabrication_package", {**bound, "include_step": "true"})
                assert fab_bad_bool.is_error
                open_conn_sch = await client.call_tool("easyeda_inspect_pcb_open_connections", bound)
                open_val = open_conn_sch.structured_content or json.loads(open_conn_sch.content[0].text)
                assert open_val["error"]["code"] == "TARGET_MISMATCH"
                hist_sch = await client.call_tool("easyeda_get_pcb_routing_history", bound)
                hist_val = hist_sch.structured_content or json.loads(hist_sch.content[0].text)
                assert hist_val["error"]["code"] == "TARGET_MISMATCH"
                open_bad_bool = await client.call_tool("easyeda_inspect_pcb_open_connections", {**bound, "include_drc_cross_check": "true"})
                assert open_bad_bool.is_error
        assert manifest(fixture, options) == baseline
        print("stdio_ok=true tools=23 resources=2 offline_read_only=true source_unchanged=true writes_denied=true strict_confirm=true")


if __name__ == "__main__":
    asyncio.run(smoke())
