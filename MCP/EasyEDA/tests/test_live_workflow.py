"""Explicit opt-in only. Never opens, activates, writes or closes a user session.

EASYEDA_MCP_LIVE_TEST=1 EASYEDA_MCP_MODE=controlled_write python -m pytest ... -s
All projects are copies under a fresh TemporaryDirectory and all owned sessions
are destroyed in finally, including when an assertion fails.
"""
import asyncio
import json
import os
from pathlib import Path
import shutil
import tempfile

import pytest
from easyeda_agent_mcp import server
from easyeda_agent_mcp.environment import select_installation
from easyeda_agent_mcp.models import PinExpectation
from easyeda_agent_mcp.persistence import ChangeManager, ChangeOperation
from easyeda_agent_mcp.project import manifest
from easyeda_agent_mcp.session import Sessions
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports.native_cli import run_bounded

pytestmark = pytest.mark.skipif(os.getenv("EASYEDA_MCP_LIVE_TEST") != "1", reason="Explicit real EDA opt-in required")
PAGE = "ddcf83cb7d00c693"
PCB = "98eb3829faceaaa5"
COMPONENT = "5c092911a8b417dc"
MOVABLE = "c7f04f6c2e6173d4"
FIXTURE = Path(__file__).parent / "fixtures/native-4.1.128.eprj3"
OPEN_PAGE = """
const a=__CLI__.args;
if(!(await eda.dmt_Project.waitForReady())) throw new Error('PROJECT_NOT_READY');
const tab=await eda.dmt_EditorControl.openDocument(a.page);
if(!tab||!(await eda.dmt_EditorControl.waitForDocumentReady(tab)))throw new Error('DOCUMENT_NOT_READY:'+String(tab));
if(a.page==='ddcf83cb7d00c693'){
 const b=await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:20000});
 if(!b.ok)throw new Error('NOT_CONSISTENT');
}
return {current:await eda.dmt_SelectControl.getCurrentDocumentInfo()};
"""


def test_live_two_projects_write_and_reopen(monkeypatch):
    if os.getenv("EASYEDA_MCP_MODE") != "controlled_write":
        pytest.fail("Live write test additionally requires EASYEDA_MCP_MODE=controlled_write")
    owned = set()
    exe = select_installation(Settings())["exe"]

    def cli(*args):
        import subprocess
        process = subprocess.run([exe, *args], shell=False, capture_output=True, timeout=90)
        assert len(process.stdout) < 512_000
        result = json.loads(process.stdout)
        assert result.get("ok") is True, result
        return result["value"]

    def open_project(path):
        result = cli("open", "--path", str(path), "--headless", "true")
        owned.add(result["sessionId"])
        return result["sessionId"]

    def focus(sid, page):
        import time
        # Session handshake precedes project bootstrap on a cold renderer.
        # Poll only the documented readiness read, never retry a write/open.
        deadline = time.monotonic() + 45
        while cli("invoke", "--session", sid, "--code", "return await eda.dmt_Project.getReadyState();") != "ready":
            assert time.monotonic() < deadline, "Project bootstrap deadline exceeded"
            time.sleep(0.25)
        return cli("invoke", "--session", sid, "--code", OPEN_PAGE, "--args", json.dumps({"page": page}))

    async def scenario(root, alpha, beta):
        sid_a, sid_b = open_project(alpha), open_project(beta)
        focus(sid_a, PAGE)
        focus(sid_b, PAGE)
        config = Settings(workspace=root, native_mcp=True, timeout=60, mode="controlled_write")
        s = Sessions(config)
        manager = ChangeManager(s)
        monkeypatch.setattr(server, "settings", config)
        monkeypatch.setattr(server, "sessions", s)
        monkeypatch.setattr(server, "changes", manager)
        try:
            await server.easyeda_list_sessions(transport="native")
            a = await server.easyeda_bind_target(session_id=sid_a, document_id=PAGE)
            b = await server.easyeda_bind_target(session_id=sid_b, document_id=PAGE)
            assert a["target"]["project_id"] != b["target"]["project_id"]
            ba, bb = a["binding_id"], b["binding_id"]
            before_a, before_b = manifest(alpha, config), manifest(beta, config)
            for binding in (ba, bb):
                document = await server.easyeda_inspect_document(binding_id=binding)
                assert document["complete"] is True
                nets = await server.easyeda_query_schematic_nets(binding_id=binding)
                assert nets["authoritative"] is True
                endpoints = nets["endpoints"]
                connected = [p for p in endpoints if p["net"] == "MCP_TEST"]
                assert len(connected) == 2
                review = await server.easyeda_review_design(binding_id=binding, expectations=[PinExpectation(**p) for p in connected])
                assert all(r["status"] == "matched" for r in review["results"])
                assert review["engineering_check_status"] == "findings"  # intentional other floating pins
                pins = await server.easyeda_inspect_pins(binding_id=binding, component_id=COMPONENT)
                assert len(pins["pins"]) == 2
                delta = await server.easyeda_review_design(binding_id=binding,
                    expectations=[PinExpectation(**p) for p in connected], baseline=review)
                assert delta["delta"]["status"] == "complete" and delta["delta"]["introduced"] == []
            library = await server.easyeda_search_library(binding_id=ba, query="C25744", limit=3)
            assert library.get("devices"), library
            device = await server.easyeda_inspect_library_device(binding_id=ba, device_id=library["devices"][0]["uuid"])
            assert device.get("device") and device.get("geometry"), device
            assert device["placement_pin_map"] == "unverified"
            assert manifest(alpha, config) == before_a and manifest(beta, config) == before_b
            print("LIVE readonly_hashes_unchanged=true dual_project_binding_isolated=true official_netlist_review=true")

            async def preview(op):
                result = await server.easyeda_preview_change(binding_id=ba, operation=ChangeOperation(**op))
                assert "preview_id" in result, result
                return {k: result[k] for k in ("preview_id", "target_digest", "base_revision")}

            op = {"action": "set_component_properties", "component_id": COMPONENT, "properties": {"Value": "15k"}}
            request = await preview(op)
            assert manifest(alpha, config) == before_a  # preview never writes
            missing = await server.easyeda_apply_change(binding_id=ba, **request)
            assert missing["error"]["code"] == "CONFIRMATION_REQUIRED"
            monkeypatch.setattr(server, "settings", Settings(workspace=root, mode="read_only"))
            denied = await server.easyeda_apply_change(binding_id=ba, **request, confirm=True)
            assert denied["error"]["code"] == "READ_ONLY_MODE"
            monkeypatch.setattr(server, "settings", config)
            mismatch = await server.easyeda_apply_change(binding_id=bb, **request, confirm=True)
            assert mismatch["error"]["code"] == "TARGET_MISMATCH"
            focus(sid_a, PCB)
            switched = await server.easyeda_apply_change(binding_id=ba, **request, confirm=True)
            assert switched["error"]["code"] == "TARGET_MISMATCH"
            focus(sid_a, PAGE)
            # A separately previewed/confirmed real Source update invalidates
            # the older preview; this is not merely a changed marker file.
            drift_request = await preview({"action": "set_component_properties", "component_id": COMPONENT,
                                           "properties": {"Value": "14k"}})
            drift_applied = await server.easyeda_apply_change(binding_id=ba, **drift_request, confirm=True)
            assert drift_applied.get("execution_status") == "executed", drift_applied
            drift_saved = await server.easyeda_save_and_verify(binding_id=ba, **drift_request, confirm=True)
            assert drift_saved.get("persistence_status") == "verified", drift_saved
            stale = await server.easyeda_apply_change(binding_id=ba, **request, confirm=True)
            assert stale["error"]["code"] == "SOURCE_CHANGED"
            print("LIVE rejected_missing_confirm=true rejected_read_only=true rejected_other_project=true rejected_page_switch=true rejected_revision_drift=true")

            for operation in (op, {"action": "move_component", "component_id": MOVABLE, "x": 310, "y": 110}):
                request = await preview(operation)
                result = await server.easyeda_apply_change(binding_id=ba, **request, confirm=True)
                assert result.get("execution_status") == "executed", result
                verified = await server.easyeda_save_and_verify(binding_id=ba, **request, confirm=True)
                assert verified.get("persistence_status") == "verified", verified
                print("LIVE", operation["action"], "preview_apply_save_barriers_reload_fresh_verified=true")
            assert manifest(beta, config) == before_b
            # Close and reopen the *editor session*, not just the document tab.
            cli("session", "close", "--session", sid_a, "--destroy", "true")
            owned.remove(sid_a)
            sid_a = open_project(alpha)
            focus(sid_a, PAGE)
            await s.list_sessions(transport="native")
            reopened = await s.bind(sid_a, PAGE)
            read = await s.read(reopened["binding_id"], "inspect_document")
            values = {c["primitiveId"]: c for c in read["entities"]}
            assert values[COMPONENT]["properties"]["Value"] == "15k"
            assert (values[MOVABLE]["x"], values[MOVABLE]["y"]) == (310, 110)
            print("LIVE full_session_close_reopen_verified=true untouched_beta_hashes=true")
        finally:
            await s.native.close()

    with tempfile.TemporaryDirectory(prefix="easyeda-mcp-live-test-") as directory:
        root = Path(directory)
        alpha, beta = root / "alpha.eprj3", root / "beta.eprj3"
        shutil.copytree(FIXTURE, alpha)
        shutil.copytree(FIXTURE, beta)
        try:
            asyncio.run(scenario(root, alpha, beta))
        finally:
            # A failed open may have created a renderer before returning an ID.
            for item in cli("session", "list"):
                if (item.get("origin") == "cli" and item.get("path") in {str(alpha), str(beta)} and item.get("status") == "alive"):
                    owned.add(item["sessionId"])
            for sid in list(owned):
                cli("session", "close", "--session", sid, "--destroy", "true")
                owned.remove(sid)
    assert not root.exists() and not owned
    print("LIVE owned_sessions_destroyed=true temporary_projects_removed=true")


def test_live_outer_stdio_native_writes_and_reopen():
    """Real client -> parent stdio -> vendor child stdio -> editor -> disk."""
    import subprocess
    import sys
    import time
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    if os.getenv("EASYEDA_MCP_MODE") != "controlled_write":
        pytest.fail("Live write test additionally requires EASYEDA_MCP_MODE=controlled_write")
    exe = select_installation(Settings())["exe"]
    def cli(*args):
        process = subprocess.run([exe, *args], shell=False, capture_output=True, timeout=90)
        assert len(process.stdout) < 512_000
        value = json.loads(process.stdout)
        assert value.get("ok") is True, value
        return value["value"]
    def focus(sid):
        deadline = time.monotonic() + 45
        while cli("invoke", "--session", sid, "--code", "return await eda.dmt_Project.getReadyState();") != "ready":
            assert time.monotonic() < deadline
            time.sleep(0.25)
        cli("invoke", "--session", sid, "--code", OPEN_PAGE, "--args", json.dumps({"page": PAGE}))
    async def run(root, project):
        opened = cli("open", "--path", str(project), "--headless", "true")
        sid = opened["sessionId"]
        focus(sid)
        env = dict(os.environ)
        env.update(EASYEDA_MCP_WORKSPACE=str(root), EASYEDA_MCP_MODE="controlled_write", EASYEDA_MCP_NATIVE_MCP="1",
                   EASYEDA_MCP_TRANSPORT="native", EASYEDA_MCP_CLI=exe, PYTHONUTF8="1")
        env.pop("EASYEDA_MCP_CACHE", None)
        parameters = StdioServerParameters(command=sys.executable, args=["-m", "easyeda_agent_mcp"],
                                           cwd=str(Path(__file__).parents[1]), env=env)
        async with stdio_client(parameters) as (reader, writer):
            async with ClientSession(reader, writer) as client:
                await client.initialize()
                async def call(name, **args):
                    result = await client.call_tool(name, args)
                    assert not result.is_error, result
                    value = result.structured_content or json.loads(result.content[0].text)
                    if set(value) == {"result"}:
                        value = value["result"]
                    assert value.get("ok") is not False, value
                    return value
                await call("easyeda_list_sessions", transport="native")
                binding = await call("easyeda_bind_target", session_id=sid, document_id=PAGE)
                bound = {"binding_id": binding["binding_id"]}
                nets = await call("easyeda_query_schematic_nets", **bound)
                expected = [p for p in nets["endpoints"] if p["net"] == "MCP_TEST"]
                assert len(expected) == 2
                review = await call("easyeda_review_design", **bound, expectations=expected)
                assert all(p["status"] == "matched" for p in review["results"])
                for operation in ({"action": "set_component_properties", "component_id": COMPONENT, "properties": {"Value": "18k"}},
                                  {"action": "move_component", "component_id": MOVABLE, "x": 320, "y": 120}):
                    preview = await call("easyeda_preview_change", **bound, operation=operation)
                    request = {**bound, **{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, "confirm": True}
                    applied = await call("easyeda_apply_change", **request)
                    assert applied["persistence_status"] == "unverified"
                    saved = await call("easyeda_save_and_verify", **request)
                    assert saved["persistence_status"] == "verified"
                cli("session", "close", "--session", sid, "--destroy", "true")
                sid = cli("open", "--path", str(project), "--headless", "true")["sessionId"]
                focus(sid)
                await call("easyeda_list_sessions", transport="native")
                binding = await call("easyeda_bind_target", session_id=sid, document_id=PAGE)
                document = await call("easyeda_inspect_document", binding_id=binding["binding_id"])
                assert "snapshot" not in document  # internal preflight state is not public/pagination bypass
                components = {c["primitiveId"]: c for c in document["entities"]}
                assert components[COMPONENT]["properties"]["Value"] == "18k"
                assert (components[MOVABLE]["x"], components[MOVABLE]["y"]) == (320, 120)
        print("LIVE_STDIO native_netlist_review=true two_confirmed_actions_persisted=true full_session_reopen=true")
    with tempfile.TemporaryDirectory(prefix="easyeda-mcp-live-test-") as directory:
        root = Path(directory)
        project = root / "stdio.eprj3"
        shutil.copytree(FIXTURE, project)
        try:
            asyncio.run(run(root, project))
        finally:
            for item in cli("session", "list"):
                if item.get("origin") == "cli" and item.get("path") == str(project) and item.get("status") == "alive":
                    cli("session", "close", "--session", item["sessionId"], "--destroy", "true")
    assert not root.exists()
    print("LIVE_STDIO owned_sessions_destroyed=true temporary_project_removed=true")
