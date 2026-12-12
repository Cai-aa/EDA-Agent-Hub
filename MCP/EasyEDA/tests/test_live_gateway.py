"""Explicit opt-in live test for a user-prepared EasyEDA V3.2+/web Run API Gateway host.

NEVER installs extensions and NEVER alters user EasyEDA settings or permissions.

Prerequisites (manual user setup):
1. Open EasyEDA Pro / JLCEDA Pro V3.2+ desktop or web edition with a non-production
   demo project open.
2. Manually install the official `easyeda/eext-run-api-gateway` extension and enable
   "Allow external interaction" ("允许外部交互") in the extension manager.
3. Either:
   - Start `MCP/EasyEDA/bridge/server.mjs` manually with `EASYEDA_MCP_GATEWAY_TOKEN`
     and pass `EASYEDA_MCP_GATEWAY_URL=http://127.0.0.1:<port>` + `EASYEDA_MCP_GATEWAY_TOKEN`, OR
   - Set `EASYEDA_MCP_GATEWAY_SPAWN=1` (this test spawns the pinned loopback bridge
     and waits up to `EASYEDA_MCP_GATEWAY_LIVE_WAIT_SECONDS`, default 20s, for the
     official extension to connect).
4. Run with:
   EASYEDA_MCP_GATEWAY_LIVE_TEST=1 pytest MCP/EasyEDA/tests/test_live_gateway.py -q -s
"""
from __future__ import annotations

import asyncio
import os
import time
from unittest.mock import patch

import pytest

from easyeda_agent_mcp import server
from easyeda_agent_mcp.models import EdaError
from easyeda_agent_mcp.persistence import ChangeManager, ChangeOperation
from easyeda_agent_mcp.session import Sessions
from easyeda_agent_mcp.settings import Settings

LIVE_ENABLED = os.getenv("EASYEDA_MCP_GATEWAY_LIVE_TEST") == "1"


@pytest.mark.skipif(not LIVE_ENABLED, reason="Explicit real Gateway host opt-in required (EASYEDA_MCP_GATEWAY_LIVE_TEST=1)")
def test_live_gateway_read_only_workflow_and_write_refusal():
    async def scenario():
        settings = Settings(
            transport="gateway",
            mode="read_only",
            gateway_url=os.getenv("EASYEDA_MCP_GATEWAY_URL") or None,
            gateway_token=os.getenv("EASYEDA_MCP_GATEWAY_TOKEN") or None,
            gateway_spawn=os.getenv("EASYEDA_MCP_GATEWAY_SPAWN") == "1",
            timeout=20.0,
        )
        sessions = Sessions(settings)
        changes = ChangeManager(sessions)
        wait_seconds = float(os.getenv("EASYEDA_MCP_GATEWAY_LIVE_WAIT_SECONDS", "20"))
        try:
            deadline = time.monotonic() + wait_seconds
            listing = {"sessions": []}
            while True:
                listing = await sessions.list_sessions(transport="gateway")
                if listing["sessions"] or time.monotonic() >= deadline:
                    break
                await asyncio.sleep(1.0)
            assert listing["sessions"], (
                "No live EasyEDA Run API Gateway window connected before deadline; "
                "verify the official extension is installed and 'Allow external interaction' is enabled"
            )

            chosen_window = os.getenv("EASYEDA_MCP_GATEWAY_WINDOW_ID") or listing["sessions"][0]["session_id"]
            docs = await sessions.list_documents(chosen_window)
            assert docs["documents"], "Connected Gateway window has no enumerated documents"

            sch_docs = [d for d in docs["documents"] if d["kind"] == "SCH_PAGE"]
            pcb_docs = [d for d in docs["documents"] if d["kind"] == "PCB"]
            assert sch_docs or pcb_docs, "No SCH_PAGE or PCB document enumerated"

            with patch.object(server, "settings", settings), patch.object(server, "sessions", sessions), patch.object(server, "changes", changes):
                target_doc = sch_docs[0] if sch_docs else pcb_docs[0]
                bound = await sessions.bind(chosen_window, target_doc["document_id"])
                bid = bound["binding_id"]

                # Pure read-only inspection
                project_view = await server.easyeda_inspect_project(bid)
                if project_view.get("ok") is False:
                    pytest.fail(f"Live Gateway inspect_project failed (ensure bound document is the active tab): {project_view}")
                doc_view = await server.easyeda_inspect_document(bid)
                assert doc_view.get("ok") is not False, doc_view
                check_view = await server.easyeda_check_design(bid)
                assert check_view.get("status") in {"passed", "findings", "incomplete", "unavailable", "check_error"}

                if target_doc["kind"] == "SCH_PAGE":
                    nets = await server.easyeda_query_schematic_nets(bid)
                    assert nets.get("authoritative") is True and nets.get("api") == "eda.sch_Netlist"

                # Verify conservative write refusal on live Gateway host
                preview_denied = await server.easyeda_preview_change(
                    bid, ChangeOperation(action="set_component_properties", component_id="c1", properties={"Value": "1k"})
                )
                assert preview_denied["error"]["code"] == "UNSUPPORTED_CAPABILITY"

                if target_doc["kind"] == "PCB":
                    fab_denied = await server.easyeda_build_fabrication_package(bid)
                    assert fab_denied["error"]["code"] == "UNSUPPORTED_CAPABILITY"

                print(
                    f"LIVE_GATEWAY window={chosen_window} kind={target_doc['kind']} "
                    f"project={docs['project_id']} check_status={check_view.get('status')} writes_refused=true"
                )
        finally:
            await sessions.gateway.close()

    asyncio.run(scenario())
