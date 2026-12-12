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
            assert device["placement_pin_map"] == "symbol_geometry_verified"
            assert device["placement_eligibility"]["eligible"] is True

            # Search a brand-new device NOT yet in the fixture to exercise full SYMBOL/FOOTPRINT/DEVICE import.
            new_lib = await server.easyeda_search_library(binding_id=ba, query="C1525", limit=3)
            assert new_lib.get("devices"), new_lib
            new_dev_item = new_lib["devices"][0]
            new_dev_info = await server.easyeda_inspect_library_device(binding_id=ba, device_id=new_dev_item["uuid"])
            assert new_dev_info["placement_eligibility"]["eligible"] is True
            assert manifest(alpha, config) == before_a and manifest(beta, config) == before_b
            print("LIVE readonly_hashes_unchanged=true dual_project_binding_isolated=true official_netlist_review=true")

            async def preview(op):
                result = await server.easyeda_preview_change(binding_id=ba, operation=ChangeOperation(**op))
                assert "preview_id" in result, result
                return result

            # Negative cases for place_component and connect_pins BEFORE any mutation.
            bad_dev = await server.easyeda_preview_change(binding_id=ba, operation=ChangeOperation(
                action="place_component", library_uuid=new_dev_item["libraryUuid"],
                device_uuid="nonexistent-device-uuid", x=440, y=220))
            assert bad_dev["error"]["code"] == "TARGET_MISMATCH"
            bad_lib = await server.easyeda_preview_change(binding_id=ba, operation=ChangeOperation(
                action="place_component", library_uuid="wrong-library-uuid",
                device_uuid=new_dev_item["uuid"], x=440, y=220))
            assert bad_lib["error"]["code"] == "TARGET_MISMATCH"
            bad_pin = await server.easyeda_preview_change(binding_id=ba, operation=ChangeOperation(
                action="connect_pins",
                from_pin={"component_id": COMPONENT, "pin": "99"},
                to_pin={"component_id": MOVABLE, "pin": "1"}))
            assert bad_pin["error"]["code"] == "TARGET_MISMATCH"
            bad_cross = await server.easyeda_preview_change(binding_id=ba, operation=ChangeOperation(
                action="connect_pins",
                from_pin={"component_id": COMPONENT, "pin": "1", "page": PAGE},
                to_pin={"component_id": MOVABLE, "pin": "1", "page": "other-page"}))
            assert bad_cross["error"]["code"] == "UNSUPPORTED_CAPABILITY"
            assert manifest(alpha, config) == before_a

            op = {"action": "set_component_properties", "component_id": COMPONENT, "properties": {"Value": "15k"}}
            preview_data = await preview(op)
            request = {k: preview_data[k] for k in ("preview_id", "target_digest", "base_revision")}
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
            drift_prev = await preview({"action": "set_component_properties", "component_id": COMPONENT,
                                        "properties": {"Value": "14k"}})
            drift_request = {k: drift_prev[k] for k in ("preview_id", "target_digest", "base_revision")}
            drift_applied = await server.easyeda_apply_change(binding_id=ba, **drift_request, confirm=True)
            assert drift_applied.get("execution_status") == "executed", drift_applied
            drift_saved = await server.easyeda_save_and_verify(binding_id=ba, **drift_request, confirm=True)
            assert drift_saved.get("persistence_status") == "verified", drift_saved
            stale = await server.easyeda_apply_change(binding_id=ba, **request, confirm=True)
            assert stale["error"]["code"] == "SOURCE_CHANGED"
            print("LIVE rejected_bad_device_pin=true rejected_missing_confirm=true rejected_read_only=true rejected_other_project=true rejected_page_switch=true rejected_revision_drift=true")

            for operation in (op, {"action": "move_component", "component_id": MOVABLE, "x": 310, "y": 110}):
                prev = await preview(operation)
                req = {k: prev[k] for k in ("preview_id", "target_digest", "base_revision")}
                result = await server.easyeda_apply_change(binding_id=ba, **req, confirm=True)
                assert result.get("execution_status") == "executed", result
                verified = await server.easyeda_save_and_verify(binding_id=ba, **req, confirm=True)
                assert verified.get("persistence_status") == "verified", verified
                print("LIVE", operation["action"], "preview_apply_save_barriers_reload_fresh_verified=true")

            # 1. place_component (brand-new device importing SYMBOL/FOOTPRINT/DEVICE into P1.esch2)
            place_op = {
                "action": "place_component",
                "library_uuid": new_dev_item["libraryUuid"],
                "device_uuid": new_dev_item["uuid"],
                "x": 440,
                "y": 220,
                "rotation": 90,
                "mirror": False,
                "designator": "SW1",
                "properties": {"Value": "LIVE_SW"},
            }
            place_prev = await preview(place_op)
            assert place_prev["source_modified"] is False
            assert len(place_prev["expected_difference"]["expected_pins"]) == len(new_dev_info["geometry"]["pins"])
            place_req = {k: place_prev[k] for k in ("preview_id", "target_digest", "base_revision")}
            place_applied = await server.easyeda_apply_change(binding_id=ba, **place_req, confirm=True)
            assert place_applied.get("execution_status") == "executed", place_applied
            place_saved = await server.easyeda_save_and_verify(binding_id=ba, **place_req, confirm=True)
            assert place_saved.get("persistence_status") == "verified", place_saved
            placed_info = place_saved["placed_component"]
            placed_id = placed_info["primitive_id"]
            assert placed_info["designator"] == "SW1"
            assert (placed_info["x"], placed_info["y"], placed_info["rotation"]) == (440, 220, 90)
            assert len(placed_info["imported_library_scopes"]) == 3  # DEVICE + SYMBOL + FOOTPRINT
            print("LIVE place_component preview_apply_save_barriers_reload_fresh_verified=true")

            # Read real pin endpoints of the newly placed component.
            placed_pins = await server.easyeda_inspect_pins(binding_id=ba, component_id=placed_id)
            assert len(placed_pins["pins"]) == len(new_dev_info["geometry"]["pins"])

            # Capture baseline DRC review before wiring for Delta comparison.
            nets_before_wire = await server.easyeda_query_schematic_nets(binding_id=ba)
            baseline_mcp = [PinExpectation(**p) for p in nets_before_wire["endpoints"] if p["net"] == "MCP_TEST"]
            baseline_review = await server.easyeda_review_design(binding_id=ba, expectations=baseline_mcp)

            # 2a. connect_pins via direct orthogonal wire (two unconnected pins -> NET_SW_LINK)
            wire_op = {
                "action": "connect_pins",
                "from_pin": {"component_id": MOVABLE, "pin": "2", "page": PAGE},
                "to_pin": {"component_id": placed_id, "pin": "1", "page": PAGE},
                "net": "NET_SW_LINK",
                "strategy": "wire",
            }
            wire_prev = await preview(wire_op)
            assert wire_prev["expected_difference"]["strategy"] == "wire"
            wire_req = {k: wire_prev[k] for k in ("preview_id", "target_digest", "base_revision")}
            wire_applied = await server.easyeda_apply_change(binding_id=ba, **wire_req, confirm=True)
            assert wire_applied.get("execution_status") == "executed", wire_applied
            wire_saved = await server.easyeda_save_and_verify(binding_id=ba, **wire_req, confirm=True)
            assert wire_saved.get("persistence_status") == "verified", wire_saved
            assert wire_saved["connectivity_verified"]["authoritative"] is True
            assert wire_saved["connectivity_verified"]["net"] == "NET_SW_LINK"

            # 2b. connect_pins joining existing named net MCP_TEST via net_label stub
            join_op = {
                "action": "connect_pins",
                "from_pin": {"component_id": COMPONENT, "pin": "2"},
                "to_pin": {"component_id": placed_id, "pin": "2"},
            }
            join_prev = await preview(join_op)
            assert join_prev["expected_difference"]["strategy"] == "net_label"
            assert join_prev["expected_difference"]["planned_net"] == "MCP_TEST"
            join_req = {k: join_prev[k] for k in ("preview_id", "target_digest", "base_revision")}
            join_applied = await server.easyeda_apply_change(binding_id=ba, **join_req, confirm=True)
            assert join_applied.get("execution_status") == "executed", join_applied
            join_saved = await server.easyeda_save_and_verify(binding_id=ba, **join_req, confirm=True)
            assert join_saved.get("persistence_status") == "verified", join_saved
            assert join_saved["connectivity_verified"]["net"] == "MCP_TEST"
            print("LIVE connect_pins wire_and_net_label_netlist_verified=true")

            # Verify authoritative SCH_Netlist and baseline Delta DRC review (no introduced errors).
            nets_after = await server.easyeda_query_schematic_nets(binding_id=ba)
            by_comp_pin = {(e["component"], e["pin"]): e["net"] for e in nets_after["endpoints"]}
            assert by_comp_pin[(MOVABLE, "2")] == "NET_SW_LINK"
            assert by_comp_pin[(placed_id, "1")] == "NET_SW_LINK"
            assert by_comp_pin[(COMPONENT, "2")] == "MCP_TEST"
            assert by_comp_pin[(placed_id, "2")] == "MCP_TEST"
            delta_after = await server.easyeda_review_design(binding_id=ba, expectations=baseline_mcp, baseline=baseline_review)
            assert all(r["status"] == "matched" for r in delta_after["results"])
            assert delta_after["delta"]["status"] == "complete"
            assert delta_after["delta"]["introduced"] == []
            assert len(delta_after["delta"]["resolved"]) >= 3  # R3.2, SW1.1, SW1.2 no longer floating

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
            assert placed_id in values
            assert values[placed_id]["designator"] == "SW1"
            assert values[placed_id]["properties"]["Value"] == "LIVE_SW"
            assert (values[placed_id]["x"], values[placed_id]["y"], values[placed_id]["rotation"]) == (440, 220, 90)
            reopened_nets = await server.easyeda_query_schematic_nets(binding_id=reopened["binding_id"])
            reopened_map = {(e["component"], e["pin"]): e["net"] for e in reopened_nets["endpoints"]}
            assert reopened_map[(MOVABLE, "2")] == "NET_SW_LINK"
            assert reopened_map[(placed_id, "1")] == "NET_SW_LINK"
            assert reopened_map[(placed_id, "2")] == "MCP_TEST"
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

                # Full place_component + connect_pins over outer stdio MCP ClientSession
                lib_res = await call("easyeda_search_library", **bound, query="C25744", limit=3)
                dev_item = lib_res["devices"][0]
                dev_info = await call("easyeda_inspect_library_device", **bound, device_id=dev_item["uuid"])
                assert dev_info["placement_eligibility"]["eligible"] is True
                place_prev = await call("easyeda_preview_change", **bound, operation={
                    "action": "place_component",
                    "library_uuid": dev_item["libraryUuid"],
                    "device_uuid": dev_item["uuid"],
                    "x": 420,
                    "y": 120,
                    "designator": "R4",
                    "properties": {"Value": "4.7k"},
                })
                place_req = {**bound, **{k: place_prev[k] for k in ("preview_id", "target_digest", "base_revision")}, "confirm": True}
                place_app = await call("easyeda_apply_change", **place_req)
                assert place_app["persistence_status"] == "unverified"
                place_saved = await call("easyeda_save_and_verify", **place_req)
                assert place_saved["persistence_status"] == "verified"
                placed_id = place_saved["placed_component"]["primitive_id"]

                r4_pins = await call("easyeda_inspect_pins", **bound, component_id=placed_id)
                assert len(r4_pins["pins"]) == 2
                connect_prev = await call("easyeda_preview_change", **bound, operation={
                    "action": "connect_pins",
                    "from_pin": {"component_id": MOVABLE, "pin": "2"},
                    "to_pin": {"component_id": placed_id, "pin": "1"},
                    "net": "STDIO_NET",
                })
                connect_req = {**bound, **{k: connect_prev[k] for k in ("preview_id", "target_digest", "base_revision")}, "confirm": True}
                connect_app = await call("easyeda_apply_change", **connect_req)
                assert connect_app["persistence_status"] == "unverified"
                connect_saved = await call("easyeda_save_and_verify", **connect_req)
                assert connect_saved["persistence_status"] == "verified"
                assert connect_saved["connectivity_verified"]["net"] == "STDIO_NET"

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
                assert placed_id in components
                assert components[placed_id]["designator"] == "R4"
                assert components[placed_id]["properties"]["Value"] == "4.7k"
                assert (components[placed_id]["x"], components[placed_id]["y"]) == (420, 120)
                reopened_nets = await call("easyeda_query_schematic_nets", binding_id=binding["binding_id"])
                reopened_map = {(e["component"], e["pin"]): e["net"] for e in reopened_nets["endpoints"]}
                assert reopened_map[(MOVABLE, "2")] == "STDIO_NET"
                assert reopened_map[(placed_id, "1")] == "STDIO_NET"

                # Now switch to PCB and run full outer-stdio PCB read -> sync_schematic_to_pcb -> move_pcb_component -> reopen!
                cli("invoke", "--session", sid, "--code", OPEN_PAGE, "--args", json.dumps({"page": PCB}))
                pcb_binding = await call("easyeda_bind_target", session_id=sid, document_id=PCB)
                pcb_bound = {"binding_id": pcb_binding["binding_id"]}
                pcb_doc_before = await call("easyeda_inspect_document", **pcb_bound)
                assert "snapshot" not in pcb_doc_before
                assert pcb_doc_before["schematic_parity"]["status"] == "mismatch"
                pcb_review_before = await call("easyeda_review_design", **pcb_bound)
                assert pcb_review_before["parity"]["status"] == "mismatch"

                # Sync schematic -> PCB over outer stdio MCP
                sync_prev = await call("easyeda_preview_change", **pcb_bound, operation={"action": "sync_schematic_to_pcb"})
                sync_req = {**pcb_bound, **{k: sync_prev[k] for k in ("preview_id", "target_digest", "base_revision")}, "confirm": True}
                sync_app = await call("easyeda_apply_change", **sync_req)
                assert sync_app["persistence_status"] == "unverified"
                sync_saved = await call("easyeda_save_and_verify", **sync_req)
                assert sync_saved["persistence_status"] == "verified"
                assert sync_saved["sync_verified"]["parity_status"] == "matched"

                pcb_doc_synced = await call("easyeda_inspect_document", **pcb_bound)
                assert pcb_doc_synced["schematic_parity"]["status"] == "matched"
                r4_pcb = next(c for c in pcb_doc_synced["entities"] if c["designator"] == "R4")

                # Inspect bounded local pad neighborhood around R4.1
                r4_hood = await call("easyeda_inspect_pcb_pad_neighborhood", **pcb_bound,
                                     component_id=r4_pcb["primitiveId"], pad_number="1", radius_mm=5.0)
                assert r4_hood["target_pad"]["net"] == "STDIO_NET"
                assert r4_hood["pagination"]["total"] >= 1

                # Move & rotate R4 on PCB using mm units over outer stdio MCP
                pcb_move_prev = await call("easyeda_preview_change", **pcb_bound, operation={
                    "action": "move_pcb_component",
                    "component_id": r4_pcb["primitiveId"],
                    "x": 25.4,
                    "y": 25.4,
                    "unit": "mm",
                    "rotation": 90,
                    "layer": "bottom",
                })
                pcb_move_req = {**pcb_bound, **{k: pcb_move_prev[k] for k in ("preview_id", "target_digest", "base_revision")}, "confirm": True}
                pcb_move_app = await call("easyeda_apply_change", **pcb_move_req)
                assert pcb_move_app["persistence_status"] == "unverified"
                pcb_move_saved = await call("easyeda_save_and_verify", **pcb_move_req)
                assert pcb_move_saved["persistence_status"] == "verified"
                assert pcb_move_saved["moved_pcb_component"]["layer"] == 2

                # Full editor session close & reopen to verify PCB sync + move persisted on disk
                cli("session", "close", "--session", sid, "--destroy", "true")
                sid = cli("open", "--path", str(project), "--headless", "true")["sessionId"]
                focus(sid)
                cli("invoke", "--session", sid, "--code", OPEN_PAGE, "--args", json.dumps({"page": PCB}))
                await call("easyeda_list_sessions", transport="native")
                pcb_rebind = await call("easyeda_bind_target", session_id=sid, document_id=PCB)
                pcb_reopened = await call("easyeda_inspect_document", binding_id=pcb_rebind["binding_id"])
                r4_reopened = next(c for c in pcb_reopened["entities"] if c["designator"] == "R4")
                assert abs(r4_reopened["x"] - 1000.0) < 0.05 and abs(r4_reopened["y"] - 1000.0) < 0.05
                assert r4_reopened["rotation"] == 90 and r4_reopened["layer"] == 2
                r4_reopened_pins = await call("easyeda_inspect_pins", binding_id=pcb_rebind["binding_id"], component_id="R4")
                assert next(p for p in r4_reopened_pins["pins"] if p["padNumber"] == "1")["net"] == "STDIO_NET"
        print("LIVE_STDIO native_netlist_review=true six_confirmed_actions_persisted=true pcb_sync_and_move_reopen=true")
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


def test_live_pcb_readonly_drc_delta_move_guards_and_sync(monkeypatch):
    """Real 4.1.128 PCB read-only hash-invariance, spatial window, DRC Delta, locked/connected guards, move & sync."""
    import subprocess
    import time
    if os.getenv("EASYEDA_MCP_MODE") != "controlled_write":
        pytest.fail("Live write test additionally requires EASYEDA_MCP_MODE=controlled_write")
    owned = set()
    exe = select_installation(Settings())["exe"]

    def cli(*args):
        process = subprocess.run([exe, *args], shell=False, capture_output=True, timeout=90)
        assert len(process.stdout) < 512_000
        result = json.loads(process.stdout)
        assert result.get("ok") is True, result
        return result["value"]

    def open_project(path):
        result = cli("open", "--path", str(path), "--headless", "true")
        owned.add(result["sessionId"])
        return result["sessionId"]

    def focus(sid, doc_id):
        deadline = time.monotonic() + 45
        while cli("invoke", "--session", sid, "--code", "return await eda.dmt_Project.getReadyState();") != "ready":
            assert time.monotonic() < deadline
            time.sleep(0.25)
        return cli("invoke", "--session", sid, "--code", OPEN_PAGE, "--args", json.dumps({"page": doc_id}))

    async def scenario(root, project):
        sid = open_project(project)
        focus(sid, PAGE)
        config = Settings(workspace=root, native_mcp=True, timeout=60, mode="controlled_write")
        s = Sessions(config)
        manager = ChangeManager(s)
        monkeypatch.setattr(server, "settings", config)
        monkeypatch.setattr(server, "sessions", s)
        monkeypatch.setattr(server, "changes", manager)
        try:
            await server.easyeda_list_sessions(transport="native")
            sch_bind = await server.easyeda_bind_target(session_id=sid, document_id=PAGE)
            pcb_bind = await server.easyeda_bind_target(session_id=sid, document_id=PCB)
            bs, bp = sch_bind["binding_id"], pcb_bind["binding_id"]

            # 1. Capture authoritative schematic netlist + verify read-only phase leaves disk hashes untouched
            before_hashes = manifest(project, config)
            sch_nets = await server.easyeda_query_schematic_nets(binding_id=bs)
            assert sch_nets["authoritative"] is True

            # Switch to PCB and run full read-only PCB observation + spatial window + DRC + review
            focus(sid, PCB)
            pcb_proj = await server.easyeda_inspect_project(binding_id=bp)
            assert pcb_proj["complete"] is True and pcb_proj["layer_summary"]["copper_layer_count"] >= 2
            pcb_doc = await server.easyeda_inspect_document(binding_id=bp)
            assert pcb_doc["complete"] is True and "snapshot" not in pcb_doc
            assert pcb_doc["schematic_parity"]["status"] == "mismatch"
            r1_pins = await server.easyeda_inspect_pins(binding_id=bp, component_id="R1")
            assert len(r1_pins["pins"]) == 2
            hood = await server.easyeda_inspect_pcb_pad_neighborhood(
                binding_id=bp, component_id="R1", pad_number="2", radius_mm=2.0
            )
            assert hood["target_pad"]["pad_number"] == "2" and hood["pagination"]["total"] == 1
            drc_before = await server.easyeda_check_design(binding_id=bp)
            assert drc_before.get("status") == "findings" and drc_before.get("complete") is True, drc_before
            review_before = await server.easyeda_review_design(binding_id=bp)
            assert review_before.get("status") == "findings" and review_before.get("parity", {}).get("status") == "mismatch", review_before
            assert manifest(project, config) == before_hashes
            print("LIVE_PCB readonly_hashes_unchanged=true spatial_window=true drc_and_parity=true")

            # 2. Controlled sync_schematic_to_pcb: preview -> confirm=false rejected -> apply(confirm=true) -> save_and_verify
            sync_prev = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(action="sync_schematic_to_pcb"))
            assert "preview_id" in sync_prev and manifest(project, config) == before_hashes
            sync_req = {k: sync_prev[k] for k in ("preview_id", "target_digest", "base_revision")}
            assert (await server.easyeda_apply_change(binding_id=bp, **sync_req))["error"]["code"] == "CONFIRMATION_REQUIRED"
            sync_app = await server.easyeda_apply_change(binding_id=bp, **sync_req, confirm=True)
            assert sync_app["execution_status"] == "executed"
            sync_saved = await server.easyeda_save_and_verify(binding_id=bp, **sync_req, confirm=True)
            assert sync_saved["persistence_status"] == "verified"
            assert sync_saved["sync_verified"]["parity_status"] == "matched"
            assert sync_saved["sync_verified"]["summary"]["schematic_component_count"] == 3

            # Review Delta after sync: Netlist Error resolved & parity matched!
            review_after_sync = await server.easyeda_review_design(binding_id=bp, baseline=review_before)
            assert review_after_sync["parity"]["status"] == "matched"
            assert review_after_sync["delta"]["status"] == "complete"
            assert any(
                item.get("native_check", {}).get("errorType") == "Netlist Error"
                for item in review_after_sync["delta"]["resolved"]
            )
            print("LIVE_PCB sync_schematic_to_pcb_verified=true drc_delta_netlist_error_resolved=true")

            # 3. Controlled move_pcb_component + real locked & connected safety guards!
            synced_doc = await server.easyeda_inspect_document(binding_id=bp)
            r1 = next(c for c in synced_doc["entities"] if c["designator"] == "R1")
            r2 = next(c for c in synced_doc["entities"] if c["designator"] == "R2")
            r3 = next(c for c in synced_doc["entities"] if c["designator"] == "R3")

            # 3a. Lock R1 and attach a copper track to R2 pad 1 in live editor (to test real native guards!)
            cli("invoke", "--session", sid, "--code", """
                const a = __CLI__.args;
                await eda.pcb_PrimitiveComponent.modify(a.r1, {primitiveLock: true});
                const r2Pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(a.r2);
                const p1 = r2Pins.find(p => p.getState_PadNumber() === '1');
                await eda.pcb_PrimitiveLine.create('MCP_TEST', 1, p1.getState_X(), p1.getState_Y(), p1.getState_X(), p1.getState_Y() - 100, 10, false);
                const proj = await eda.dmt_Project.getCurrentProjectInfo();
                await eda.pcb_Document.save();
                await eda.sch_SourceDocument.waitForPersistReady({projectId: proj.uuid, timeoutMs: 15000});
                return true;
            """, "--args", json.dumps({"r1": r1["primitiveId"], "r2": r2["primitiveId"]}))

            locked_deny = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="move_pcb_component", component_id=r1["primitiveId"], x=1500, y=1500
            ))
            assert locked_deny["error"]["code"] == "UNSUPPORTED_CAPABILITY"

            connected_deny = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="move_pcb_component", component_id=r2["primitiveId"], x=1600, y=1600
            ))
            assert connected_deny["error"]["code"] == "UNSUPPORTED_CAPABILITY"

            # 3b. Verify page switch and read_only rejections on valid unlocked unconnected R3
            move_op = ChangeOperation(
                action="move_pcb_component", component_id=r3["primitiveId"],
                x=30.0, y=20.0, unit="mm", rotation=90, layer="bottom",
            )
            move_prev = await server.easyeda_preview_change(binding_id=bp, operation=move_op)
            assert "preview_id" in move_prev
            move_req = {k: move_prev[k] for k in ("preview_id", "target_digest", "base_revision")}
            monkeypatch.setattr(server, "settings", Settings(workspace=root, mode="read_only"))
            assert (await server.easyeda_apply_change(binding_id=bp, **move_req, confirm=True))["error"]["code"] == "READ_ONLY_MODE"
            monkeypatch.setattr(server, "settings", config)
            focus(sid, PAGE)
            assert (await server.easyeda_apply_change(binding_id=bp, **move_req, confirm=True))["error"]["code"] == "TARGET_MISMATCH"
            focus(sid, PCB)

            # 3c. Execute valid R3 move_pcb_component -> save_and_verify!
            move_app = await server.easyeda_apply_change(binding_id=bp, **move_req, confirm=True)
            assert move_app["execution_status"] == "executed"
            move_saved = await server.easyeda_save_and_verify(binding_id=bp, **move_req, confirm=True)
            assert move_saved["persistence_status"] == "verified"
            assert move_saved["moved_pcb_component"]["layer"] == 2
            assert move_saved["moved_pcb_component"]["rotation"] == 90
            print("LIVE_PCB rejected_locked_and_connected=true move_pcb_component_verified=true")

            # 4. Close and reopen entire editor session and re-verify persisted PCB state!
            cli("session", "close", "--session", sid, "--destroy", "true")
            owned.remove(sid)
            sid = open_project(project)
            focus(sid, PCB)
            await s.list_sessions(transport="native")
            reopened_bind = await s.bind(sid, PCB)
            reopened_doc = await server.easyeda_inspect_document(binding_id=reopened_bind["binding_id"])
            r3_final = next(c for c in reopened_doc["entities"] if c["designator"] == "R3")
            assert abs(float(r3_final["x_mm"]) - 30.0) < 0.02
            assert abs(float(r3_final["y_mm"]) - 20.0) < 0.02
            assert r3_final["rotation"] == 90 and r3_final["layer"] == 2
            print("LIVE_PCB full_session_close_reopen_verified=true")
        finally:
            await s.native.close()

    with tempfile.TemporaryDirectory(prefix="easyeda-mcp-live-test-") as directory:
        root = Path(directory)
        project = root / "pcb_live.eprj3"
        shutil.copytree(FIXTURE, project)
        try:
            asyncio.run(scenario(root, project))
        finally:
            for item in cli("session", "list"):
                if item.get("origin") == "cli" and item.get("path") == str(project) and item.get("status") == "alive":
                    owned.add(item["sessionId"])
            for sid in list(owned):
                cli("session", "close", "--session", sid, "--destroy", "true")
                owned.remove(sid)
    assert not root.exists() and not owned
    print("LIVE_PCB owned_sessions_destroyed=true temporary_project_removed=true")


def test_live_fabrication_package_and_outer_stdio(monkeypatch):
    """Real 4.1.128 fabrication closed loop: blocked DRC, diagnostic isolation, clean verified package, and outer stdio MCP."""
    import hashlib
    import subprocess
    import sys
    import time
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    owned = set()
    exe = select_installation(Settings())["exe"]

    def cli(*args):
        process = subprocess.run([exe, *args], shell=False, capture_output=True, timeout=120)
        assert len(process.stdout) < 512_000
        result = json.loads(process.stdout)
        assert result.get("ok") is True, result
        return result["value"]

    def open_project(path):
        result = cli("open", "--path", str(path), "--headless", "true")
        owned.add(result["sessionId"])
        return result["sessionId"]

    def focus(sid, doc_id):
        deadline = time.monotonic() + 45
        while cli("invoke", "--session", sid, "--code", "return await eda.dmt_Project.getReadyState();") != "ready":
            assert time.monotonic() < deadline
            time.sleep(0.25)
        return cli("invoke", "--session", sid, "--code", OPEN_PAGE, "--args", json.dumps({"page": doc_id}))

    def verify_manifest_on_disk(res):
        pkg_dir = Path(res["package_dir"])
        mf_path = Path(res["manifest_path"])
        assert pkg_dir.is_dir() and mf_path.is_file()
        assert hashlib.sha256(mf_path.read_bytes()).hexdigest() == res["manifest_sha256"]
        mf = json.loads(mf_path.read_text(encoding="utf-8"))
        assert len(mf["files"]) >= 10
        for rel, meta in mf["files"].items():
            fp = pkg_dir / rel
            assert fp.is_file(), f"Missing manifest file: {rel}"
            assert fp.stat().st_size == meta["bytes"]
            assert hashlib.sha256(fp.read_bytes()).hexdigest() == meta["sha256"]
        return mf

    async def scenario(root, project, art_root):
        sid = open_project(project)
        focus(sid, PAGE)
        ro_config = Settings(workspace=root, artifact_root=art_root, native_mcp=True, timeout=60, mode="read_only")
        s = Sessions(ro_config)
        manager = ChangeManager(s)
        monkeypatch.setattr(server, "settings", ro_config)
        monkeypatch.setattr(server, "sessions", s)
        monkeypatch.setattr(server, "changes", manager)
        try:
            await server.easyeda_list_sessions(transport="native")
            sch_bind = await server.easyeda_bind_target(session_id=sid, document_id=PAGE)
            pcb_bind = await server.easyeda_bind_target(session_id=sid, document_id=PCB)
            bs, bp = sch_bind["binding_id"], pcb_bind["binding_id"]

            # Capture schematic netlist first
            nets = await server.easyeda_query_schematic_nets(binding_id=bs)
            assert nets["authoritative"] is True

            # 1. Switch to unsynced fixture PCB (has real DRC Netlist Error + parity mismatch)
            focus(sid, PCB)
            before_unsynced = manifest(project, ro_config)

            blocked = await server.easyeda_build_fabrication_package(binding_id=bp, package_name="unsynced_pkg")
            assert blocked.get("status") == "blocked", blocked
            assert blocked["fabrication_ready"] is False and blocked["package_dir"] is None
            assert not (art_root / "unsynced_pkg").exists()
            assert not list(art_root.glob(".staging-*"))
            assert manifest(project, ro_config) == before_unsynced

            diag = await server.easyeda_build_fabrication_package(
                binding_id=bp, package_name="unsynced_pkg", allow_diagnostic_on_check_failure=True
            )
            assert diag.get("status") == "diagnostic_only", diag
            assert diag["fabrication_ready"] is False
            assert Path(diag["package_dir"]).name == "unsynced_pkg__diagnostic_only"
            assert not (art_root / "unsynced_pkg").exists()
            diag_mf = verify_manifest_on_disk(diag)
            assert diag_mf["package_status"] == "diagnostic_only" and diag_mf["fabrication_ready"] is False
            assert manifest(project, ro_config) == before_unsynced
            print("LIVE_FAB blocked_on_drc=true diagnostic_isolated=true source_unchanged_before_clean=true")

            # 2. Prepare a genuinely clean DRC-passing board inside this disposable test project:
            #    sync schematic -> position R1/R2/R3 well inside closed 50x40mm board outline -> route MCP_TEST with PTH via + NPTH hole -> save
            cli("invoke", "--session", sid, "--code", """
                const boards = await eda.dmt_Board.getAllBoardsInfo();
                const schUuid = boards[0].schematic.uuid;
                const ok = await eda.pcb_Document.importChanges(schUuid, true);
                if (ok !== true) throw new Error('importChanges failed');
                const comps = await eda.pcb_PrimitiveComponent.getAll();
                const byDes = Object.fromEntries(comps.map(c => [c.getState_Designator(), c.getState_PrimitiveId()]));
                // Position all components well inside [200..2200] x [200..1800] mil (50.8 x 40.64 mm)
                await eda.pcb_PrimitiveComponent.modify(byDes['R1'], {x: 1000, y: 1000, rotation: 0, layer: 1});
                await eda.pcb_PrimitiveComponent.modify(byDes['R2'], {x: 1300, y: 1000, rotation: 90, layer: 1});
                await eda.pcb_PrimitiveComponent.modify(byDes['R3'], {x: 1600, y: 1000, rotation: 180, layer: 2});

                const poly = eda.pcb_MathPolygon.createPolygon([200, 200, 'L', 2200, 200, 2200, 1800, 200, 1800, 200, 200]);
                await eda.pcb_PrimitivePolyline.create('', 11, poly, 10, false);

                // Route R1.2 -> R2.1 on MCP_TEST south at y=900 (clearing R2 pads) with a PTH via + NPTH mounting hole
                const r1Pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(byDes['R1']);
                const r2Pins = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(byDes['R2']);
                const p1 = r1Pins.find(p => p.getState_Net() === 'MCP_TEST');
                const p2 = r2Pins.find(p => p.getState_Net() === 'MCP_TEST');
                await eda.pcb_PrimitiveLine.create('MCP_TEST', 1, p1.getState_X(), p1.getState_Y(), p1.getState_X(), 900, 10, false);
                await eda.pcb_PrimitiveLine.create('MCP_TEST', 1, p1.getState_X(), 900, p2.getState_X(), 900, 10, false);
                await eda.pcb_PrimitiveLine.create('MCP_TEST', 1, p2.getState_X(), 900, p2.getState_X(), p2.getState_Y(), 10, false);
                await eda.pcb_PrimitiveVia.create('MCP_TEST', 1150, 900, 12, 24);
                await eda.pcb_PrimitivePad.create(12, 'H1', 500, 500, 0, ['ELLIPSE', 80, 80], '', ['ROUND', 80], 0, 0, 0, false, false, false);

                const proj = await eda.dmt_Project.getCurrentProjectInfo();
                if (!(await eda.pcb_Document.save())) throw new Error('pcb save failed');
                const pr = await eda.sch_SourceDocument.waitForPersistReady({projectId: proj.uuid, timeoutMs: 15000});
                if (pr?.ok !== true) throw new Error('waitForPersistReady failed');
                const drc = await eda.pcb_Drc.checkDetailed({includeGroups: true});
                return {state: drc.state, totalCount: drc.totalCount, violations: drc.violations};
            """)

            # Re-check clean PCB in read_only mode and build verified package (with optional STEP)
            before_clean = manifest(project, ro_config)
            verified = await server.easyeda_build_fabrication_package(
                binding_id=bp, package_name="verified_rev1", include_step=True
            )
            assert verified.get("status") == "verified", verified
            assert verified["package_status"] == "verified"
            assert verified["fabrication_ready"] is True
            assert verified["effect"] == "artifact_write"
            assert verified["source_unchanged"] is True
            assert manifest(project, ro_config) == before_clean
            assert not list(art_root.glob(".staging-*"))

            mf = verify_manifest_on_disk(verified)
            assert mf["package_status"] == "verified" and mf["fabrication_ready"] is True
            assert mf["validation"]["overall_passed"] is True
            assert mf["validation"]["gerber"]["passed"] is True
            assert mf["validation"]["gerber"]["units"] == "mm"
            assert mf["validation"]["drill"]["passed"] is True
            assert mf["validation"]["drill"]["pth_hole_count"] >= 1
            assert mf["validation"]["drill"]["npth_hole_count"] >= 1
            assert mf["validation"]["bom"]["passed"] is True
            assert mf["validation"]["bom"]["designator_count"] == 3
            assert mf["validation"]["cpl"]["passed"] is True
            assert mf["validation"]["cpl"]["row_count"] == 3
            assert "3d/board.step" in mf["files"]
            print("LIVE_FAB verified_package_with_step=true gerber_drill_bom_cpl_validated=true manifest_sha256_verified=true source_unchanged=true")
        finally:
            await s.native.close()

        # 3. Outer real Python stdio MCP ClientSession end-to-end in read_only mode!
        focus(sid, PAGE)
        env = dict(os.environ)
        env.update(
            EASYEDA_MCP_WORKSPACE=str(root),
            EASYEDA_MCP_ARTIFACT_ROOT=str(art_root),
            EASYEDA_MCP_MODE="read_only",
            EASYEDA_MCP_TRANSPORT="native",
            EASYEDA_MCP_NATIVE_MCP="1",
            PYTHONUTF8="1",
        )
        env.pop("EASYEDA_MCP_CACHE", None)
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "easyeda_agent_mcp"],
            cwd=str(Path(__file__).resolve().parents[1]), env=env,
        )
        before_stdio = manifest(project, ro_config)
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert len(tools.tools) == 23

                async def call(tool_name, **kwargs):
                    raw = await client.call_tool(tool_name, kwargs)
                    assert not raw.is_error, raw
                    val = raw.structured_content or json.loads(raw.content[0].text)
                    if set(val) == {"result"} and isinstance(val["result"], dict):
                        val = val["result"]
                    return val

                sess_list = await call("easyeda_list_sessions", transport="native")
                assert any(item["session_id"] == sid for item in sess_list["sessions"])
                sch_b = await call("easyeda_bind_target", session_id=sid, document_id=PAGE)
                pcb_b = await call("easyeda_bind_target", session_id=sid, document_id=PCB)
                sch_nets = await call("easyeda_query_schematic_nets", binding_id=sch_b["binding_id"])
                assert sch_nets["authoritative"] is True

                focus(sid, PCB)
                # Sandbox escape rejection over real MCP stdio
                esc = await call("easyeda_build_fabrication_package", binding_id=pcb_b["binding_id"], output_dir="../escape")
                assert esc["error"]["code"] == "PATH_ESCAPE"

                # Verified fabrication package over real MCP stdio
                stdio_fab = await call(
                    "easyeda_build_fabrication_package",
                    binding_id=pcb_b["binding_id"],
                    package_name="stdio_verified_pkg",
                )
                assert stdio_fab.get("status") == "verified", stdio_fab
                assert stdio_fab["fabrication_ready"] is True
                stdio_mf = verify_manifest_on_disk(stdio_fab)
                assert stdio_mf["package_status"] == "verified"
                assert stdio_mf["validation"]["overall_passed"] is True
        assert manifest(project, ro_config) == before_stdio
        assert not list(art_root.glob(".staging-*"))
        print("LIVE_FAB_STDIO outer_stdio_verified_package=true sandbox_escape_blocked=true source_unchanged=true")

    with tempfile.TemporaryDirectory(prefix="easyeda-mcp-live-test-") as directory:
        root = Path(directory)
        project = root / "fab_live.eprj3"
        art_root = root / "artifacts"
        art_root.mkdir()
        shutil.copytree(FIXTURE, project)
        try:
            asyncio.run(scenario(root, project, art_root))
        finally:
            for item in cli("session", "list"):
                if item.get("origin") == "cli" and item.get("path") == str(project) and item.get("status") == "alive":
                    owned.add(item["sessionId"])
            for sid in list(owned):
                cli("session", "close", "--session", sid, "--destroy", "true")
                owned.remove(sid)
    assert not root.exists() and not owned
    print("LIVE_FAB owned_sessions_destroyed=true temporary_project_removed=true")


def test_live_pcb_routing_pour_rollback_and_full_stdio_chain(monkeypatch):
    """Real 4.1.128 PCB routing, stuck_report, dry-run, copper pour, rip/rollback,
    pre-existing copper protection, full session reopen, and outer stdio full SCH->PCB->Route->Pour->0-DRC->Fab chain."""
    if os.getenv("EASYEDA_MCP_MODE") != "controlled_write":
        pytest.fail("Live routing test additionally requires EASYEDA_MCP_MODE=controlled_write")
    import hashlib
    import subprocess
    import sys
    import time
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    owned = set()
    exe = select_installation(Settings())["exe"]

    def cli(*args):
        process = subprocess.run([exe, *args], shell=False, capture_output=True, timeout=120)
        assert len(process.stdout) < 512_000
        result = json.loads(process.stdout)
        assert result.get("ok") is True, result
        return result["value"]

    def open_project(path):
        result = cli("open", "--path", str(path), "--headless", "true")
        owned.add(result["sessionId"])
        return result["sessionId"]

    def focus(sid, doc_id):
        deadline = time.monotonic() + 45
        while cli("invoke", "--session", sid, "--code", "return await eda.dmt_Project.getReadyState();") != "ready":
            assert time.monotonic() < deadline
            time.sleep(0.25)
        return cli("invoke", "--session", sid, "--code", OPEN_PAGE, "--args", json.dumps({"page": doc_id}))

    async def scenario_direct(root, project):
        sid = open_project(project)
        focus(sid, PAGE)
        config = Settings(workspace=root, native_mcp=True, timeout=60, mode="controlled_write")
        s = Sessions(config)
        manager = ChangeManager(s)
        monkeypatch.setattr(server, "settings", config)
        monkeypatch.setattr(server, "sessions", s)
        monkeypatch.setattr(server, "changes", manager)
        try:
            await server.easyeda_list_sessions(transport="native")
            sch_bind = await server.easyeda_bind_target(session_id=sid, document_id=PAGE)
            pcb_bind = await server.easyeda_bind_target(session_id=sid, document_id=PCB)
            bs, bp = sch_bind["binding_id"], pcb_bind["binding_id"]

            # 1. Read authoritative schematic netlist, then sync PCB
            nets = await server.easyeda_query_schematic_nets(binding_id=bs)
            assert nets["authoritative"] is True
            focus(sid, PCB)

            sync_p = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(action="sync_schematic_to_pcb"))
            sync_req = {k: sync_p[k] for k in ("preview_id", "target_digest", "base_revision")}
            assert (await server.easyeda_apply_change(binding_id=bp, **sync_req, confirm=True))["execution_status"] == "executed"
            assert (await server.easyeda_save_and_verify(binding_id=bp, **sync_req, confirm=True))["persistence_status"] == "verified"

            # Add closed board outline + place R1/R2/R3 cleanly inside + add 1 protected pre-existing copper track
            setup_info = cli("invoke", "--session", sid, "--code", """
                const comps = await eda.pcb_PrimitiveComponent.getAll();
                const byDes = Object.fromEntries(comps.map(c => [c.getState_Designator(), c.getState_PrimitiveId()]));
                await eda.pcb_PrimitiveComponent.modify(byDes['R1'], {x: 1000, y: 1000, rotation: 0, layer: 1});
                await eda.pcb_PrimitiveComponent.modify(byDes['R2'], {x: 1300, y: 1000, rotation: 90, layer: 1});
                await eda.pcb_PrimitiveComponent.modify(byDes['R3'], {x: 1600, y: 1000, rotation: 180, layer: 1});
                const poly = eda.pcb_MathPolygon.createPolygon([200, 200, 'L', 2200, 200, 2200, 1800, 200, 1800, 200, 200]);
                await eda.pcb_PrimitivePolyline.create('', 11, poly, 10, false);
                // Protected pre-existing copper track far above components (y=1500)
                const pre = await eda.pcb_PrimitiveLine.create('PRE_GUARD_NET', 1, 600, 1500, 1200, 1500, 10, false);
                const proj = await eda.dmt_Project.getCurrentProjectInfo();
                if (!(await eda.pcb_Document.save())) throw new Error('pcb save failed');
                const pr = await eda.sch_SourceDocument.waitForPersistReady({projectId: proj.uuid, timeoutMs: 15000});
                if (pr?.ok !== true) throw new Error('waitForPersistReady failed');
                return {preLineId: pre.getState_PrimitiveId()};
            """)
            pre_line_id = setup_info["preLineId"]

            # 2. Pure read-only open_connections + DRC cross-check + history (zero disk hash drift!)
            before_ro = manifest(project, config)
            open0 = await server.easyeda_inspect_pcb_open_connections(binding_id=bp, include_drc_cross_check=True)
            assert open0["open_connection_count"] == 1
            assert open0["open_nets"] == ["MCP_TEST"]
            assert open0["drc_cross_check"]["consistent_with_open_connections"] is True
            hist0 = await server.easyeda_get_pcb_routing_history(binding_id=bp)
            assert hist0["protected_preexisting"]["line_count"] == 1
            assert manifest(project, config) == before_ro
            print("LIVE_ROUTE open_connections_and_readonly_hashes=true")

            # 3. Deliberate stuck scenario: hard avoid region sealing Top Layer between R1 (25.4mm) and R2 (33.02mm)
            stuck = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="route_pcb_net",
                net="MCP_TEST",
                advice={
                    "allowed_layers": ["top"],
                    "avoid_regions": [{
                        "min_x_mm": 28.0, "max_x_mm": 30.0,
                        "min_y_mm": 5.0, "max_y_mm": 46.0,
                        "layer": "top", "mode": "hard",
                    }],
                    "grid_step_mm": 0.5,
                    "work_budget": 15000,
                },
            ))
            assert stuck["ok"] is False and stuck["error"]["code"] == "ROUTING_STUCK"
            assert stuck["stuck_report"]["reason_code"] == "layer_limit"
            assert stuck["stuck_report"]["congested_region_mm"] is not None
            assert manifest(project, config) == before_ro
            print("LIVE_ROUTE stuck_report_verified=true")

            # 4. Live dry-run (commit=False) routes on canvas, checks DRC Delta, and rolls back cleanly!
            dry_p = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="route_pcb_net", net="MCP_TEST", commit=False, verify_mode="refuse",
            ))
            dry_req = {k: dry_p[k] for k in ("preview_id", "target_digest", "base_revision")}
            dry_res = await server.easyeda_apply_change(binding_id=bp, **dry_req, confirm=True)
            assert dry_res["ok"] is True and dry_res["dry_run"] is True and dry_res["rolled_back"] is True
            assert dry_res["drc_delta"]["introduced_violations"] == []
            open_after_dry = await server.easyeda_inspect_pcb_open_connections(binding_id=bp, include_drc_cross_check=False)
            assert open_after_dry["open_connection_count"] == 1
            print("LIVE_ROUTE dry_run_rollback_verified=true")

            # 5. Committed 2-layer route_pcb_net (with hard avoid on top forcing a real Bottom-layer via detour!)
            route_p = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="route_pcb_net",
                net="MCP_TEST",
                advice={
                    "allowed_layers": ["top", "bottom"],
                    "avoid_regions": [{
                        "min_x_mm": 28.0, "max_x_mm": 30.0,
                        "min_y_mm": 5.0, "max_y_mm": 46.0,
                        "layer": "top", "mode": "hard",
                    }],
                    "work_budget": 25000,
                },
                verify_mode="refuse",
                commit=True,
            ))
            assert route_p["expected_difference"]["planned_via_count"] >= 2
            route_req = {k: route_p[k] for k in ("preview_id", "target_digest", "base_revision")}
            route_app = await server.easyeda_apply_change(binding_id=bp, **route_req, confirm=True)
            assert route_app.get("execution_status") == "executed", route_app
            assert route_app["result"]["introducedViolations"] == []
            assert len(route_app["result"]["resolvedViolations"]) == 2
            route_saved = await server.easyeda_save_and_verify(binding_id=bp, **route_req, confirm=True)
            assert route_saved.get("persistence_status") == "verified", route_saved
            assert route_saved["routing_state_id"] == "rt-0001"
            assert route_saved["routed_pcb_net"]["created_via_count"] >= 2

            open_after_route = await server.easyeda_inspect_pcb_open_connections(binding_id=bp, include_drc_cross_check=True)
            assert open_after_route["open_connection_count"] == 0
            drc_after_route = await server.easyeda_check_design(binding_id=bp)
            assert drc_after_route["complete"] is True
            # Only the intentional isolated PRE_GUARD_NET track may appear; zero MCP_TEST or clearance findings!
            assert all(v.get("obj1") == pre_line_id for v in drc_after_route["findings"]), drc_after_route["findings"]
            print("LIVE_ROUTE two_layer_via_route_0_drc_verified=true")

            # 6. Controlled headless copper pour (pour_pcb_copper) on Top Layer for MCP_TEST -> rt-0002
            pour_p = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="pour_pcb_copper", net="MCP_TEST", layer="top", inset_mm=0.5,
                fill_method="solid", preserve_silos=False, verify_mode="refuse", commit=True,
            ))
            pour_req = {k: pour_p[k] for k in ("preview_id", "target_digest", "base_revision")}
            pour_app = await server.easyeda_apply_change(binding_id=bp, **pour_req, confirm=True)
            assert pour_app.get("execution_status") == "executed", pour_app
            pour_saved = await server.easyeda_save_and_verify(binding_id=bp, **pour_req, confirm=True)
            assert pour_saved.get("persistence_status") == "verified", pour_saved
            assert pour_saved["routing_state_id"] == "rt-0002"
            assert pour_saved["poured_pcb_copper"]["rebuilt_fill_count"] >= 1
            drc_after_pour = await server.easyeda_check_design(binding_id=bp)
            assert drc_after_pour["complete"] is True
            assert all(v.get("obj1") == pre_line_id for v in drc_after_pour["findings"]), drc_after_pour["findings"]
            print("LIVE_ROUTE pour_pcb_copper_rebuild_0_drc_verified=true")

            # 7. Ironclad protection: refuse ripping pre-existing copper!
            rip_pre = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="rip_pcb_net", net="PRE_GUARD_NET",
            ))
            assert rip_pre["ok"] is False and rip_pre["error"]["code"] == "UNSUPPORTED_CAPABILITY"

            # 8. Rip session copper on MCP_TEST -> rt-0003 (pre-existing track untouched, ratline returns!)
            rip_p = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="rip_pcb_net", net="MCP_TEST", include_pours=True,
            ))
            assert pre_line_id not in rip_p["expected_difference"]["delete_line_ids"]
            rip_req = {k: rip_p[k] for k in ("preview_id", "target_digest", "base_revision")}
            await server.easyeda_apply_change(binding_id=bp, **rip_req, confirm=True)
            rip_saved = await server.easyeda_save_and_verify(binding_id=bp, **rip_req, confirm=True)
            assert rip_saved.get("persistence_status") == "verified", rip_saved
            assert rip_saved["routing_state_id"] == "rt-0003"
            open_after_rip = await server.easyeda_inspect_pcb_open_connections(binding_id=bp, include_drc_cross_check=False)
            assert open_after_rip["open_connection_count"] == 1

            # 9. Rollback from rt-0003 back to rt-0001 (restores routed 2-layer track+vias without pour) -> rt-0004
            rb_p = await server.easyeda_preview_change(binding_id=bp, operation=ChangeOperation(
                action="rollback_routing_state", state_id="rt-0001",
            ))
            rb_req = {k: rb_p[k] for k in ("preview_id", "target_digest", "base_revision")}
            await server.easyeda_apply_change(binding_id=bp, **rb_req, confirm=True)
            rb_saved = await server.easyeda_save_and_verify(binding_id=bp, **rb_req, confirm=True)
            assert rb_saved.get("persistence_status") == "verified", rb_saved
            assert rb_saved["routing_state_id"] == "rt-0004"
            assert (await server.easyeda_inspect_pcb_open_connections(binding_id=bp, include_drc_cross_check=False))["open_connection_count"] == 0
            drc_after_rb = await server.easyeda_check_design(binding_id=bp)
            assert drc_after_rb["complete"] is True
            assert all(v.get("obj1") == pre_line_id for v in drc_after_rb["findings"]), drc_after_rb["findings"]
            hist_final = await server.easyeda_get_pcb_routing_history(binding_id=bp)
            assert [st["state_id"] for st in hist_final["states"]] == ["rt-0000", "rt-0001", "rt-0002", "rt-0003", "rt-0004"]
            print("LIVE_ROUTE rip_rollback_preexisting_protection_verified=true")
        finally:
            await s.native.close()

        # 10. Full editor-session close & reopen verification
        cli("session", "close", "--session", sid, "--destroy", "true")
        owned.discard(sid)
        sid2 = open_project(project)
        focus(sid2, PCB)
        s2 = Sessions(config)
        monkeypatch.setattr(server, "sessions", s2)
        try:
            await server.easyeda_list_sessions(transport="native")
            bp2 = (await server.easyeda_bind_target(session_id=sid2, document_id=PCB))["binding_id"]
            open_reopen = await server.easyeda_inspect_pcb_open_connections(binding_id=bp2, include_drc_cross_check=True)
            assert open_reopen["open_connection_count"] == 0
            drc_reopen = await server.easyeda_check_design(binding_id=bp2)
            assert drc_reopen["complete"] is True
            assert all(v.get("obj1") == pre_line_id for v in drc_reopen["findings"]), drc_reopen["findings"]
            doc_reopen = await server.easyeda_inspect_document(binding_id=bp2)
            assert doc_reopen["copper_summary"]["track_line_count"] >= 4  # 1 pre-existing + >=3 routed segments
            assert doc_reopen["copper_summary"]["via_count"] >= 2
            assert doc_reopen["copper_summary"]["pour_count"] == 0
            print("LIVE_ROUTE full_session_close_reopen_verified=true")
        finally:
            await s2.native.close()
        cli("session", "close", "--session", sid2, "--destroy", "true")
        owned.discard(sid2)

    async def scenario_outer_stdio_full_chain(root, project, art_root):
        """Full SCH -> Sync PCB -> Move -> Route -> Pour -> 0-DRC -> Fabrication Package over real outer stdio MCP."""
        sid = open_project(project)
        focus(sid, PAGE)
        env = dict(os.environ)
        env.update(
            EASYEDA_MCP_WORKSPACE=str(root),
            EASYEDA_MCP_ARTIFACT_ROOT=str(art_root),
            EASYEDA_MCP_MODE="controlled_write",
            EASYEDA_MCP_TRANSPORT="native",
            EASYEDA_MCP_NATIVE_MCP="1",
            PYTHONUTF8="1",
        )
        env.pop("EASYEDA_MCP_CACHE", None)
        params = StdioServerParameters(
            command=sys.executable, args=["-m", "easyeda_agent_mcp"],
            cwd=str(Path(__file__).resolve().parents[1]), env=env,
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as client:
                await client.initialize()
                tools = await client.list_tools()
                assert len(tools.tools) == 23

                async def call(tool_name, **kwargs):
                    raw = await client.call_tool(tool_name, kwargs)
                    assert not raw.is_error, raw
                    val = raw.structured_content or json.loads(raw.content[0].text)
                    if set(val) == {"result"} and isinstance(val["result"], dict):
                        val = val["result"]
                    return val

                async def do_write(binding_id, op):
                    p = await call("easyeda_preview_change", binding_id=binding_id, operation=op)
                    assert "preview_id" in p, p
                    req = {k: p[k] for k in ("preview_id", "target_digest", "base_revision")}
                    app = await call("easyeda_apply_change", binding_id=binding_id, **req, confirm=True)
                    assert app.get("execution_status") == "executed", app
                    sv = await call("easyeda_save_and_verify", binding_id=binding_id, **req, confirm=True)
                    assert sv.get("persistence_status") == "verified", sv
                    return sv

                await call("easyeda_list_sessions", transport="native")
                bs = (await call("easyeda_bind_target", session_id=sid, document_id=PAGE))["binding_id"]
                bp = (await call("easyeda_bind_target", session_id=sid, document_id=PCB))["binding_id"]

                # 1. Schematic read authoritative netlist
                nets = await call("easyeda_query_schematic_nets", binding_id=bs)
                assert nets["authoritative"] is True

                # 2. Switch to PCB and sync schematic -> PCB
                focus(sid, PCB)
                await do_write(bp, {"action": "sync_schematic_to_pcb"})

                # Draw board outline so move/route/pour/fabrication all share a clean 50.8x40.64 mm outline
                cli("invoke", "--session", sid, "--code", """
                    const poly = eda.pcb_MathPolygon.createPolygon([200, 200, 'L', 2200, 200, 2200, 1800, 200, 1800, 200, 200]);
                    await eda.pcb_PrimitivePolyline.create('', 11, poly, 10, false);
                    const proj = await eda.dmt_Project.getCurrentProjectInfo();
                    await eda.pcb_Document.save();
                    await eda.sch_SourceDocument.waitForPersistReady({projectId: proj.uuid, timeoutMs: 15000});
                    return true;
                """)

                # 3. Move R1, R2, R3 inside board outline using controlled move_pcb_component
                pcb_doc = await call("easyeda_inspect_document", binding_id=bp)
                by_des = {e["designator"]: e["primitiveId"] for e in pcb_doc["entities"]}
                await do_write(bp, {"action": "move_pcb_component", "component_id": by_des["R1"], "x": 25.4, "y": 25.4, "unit": "mm", "rotation": 0, "layer": "top"})
                await do_write(bp, {"action": "move_pcb_component", "component_id": by_des["R2"], "x": 33.02, "y": 25.4, "unit": "mm", "rotation": 90, "layer": "top"})
                await do_write(bp, {"action": "move_pcb_component", "component_id": by_des["R3"], "x": 40.64, "y": 25.4, "unit": "mm", "rotation": 180, "layer": "bottom"})

                # 4. Route MCP_TEST + Pour MCP_TEST on Top Layer over outer stdio MCP
                open_before = await call("easyeda_inspect_pcb_open_connections", binding_id=bp, include_drc_cross_check=True)
                assert open_before["open_connection_count"] == 1
                sv_route = await do_write(bp, {"action": "route_pcb_net", "net": "MCP_TEST", "verify_mode": "refuse", "commit": True})
                assert sv_route["routing_state_id"] == "rt-0001"
                sv_pour = await do_write(bp, {"action": "pour_pcb_copper", "net": "MCP_TEST", "layer": "top", "inset_mm": 0.5, "verify_mode": "refuse", "commit": True})
                assert sv_pour["routing_state_id"] == "rt-0002"

                # 5. Verify 0-DRC + 0 open connections + verified fabrication package!
                drc_clean = await call("easyeda_check_design", binding_id=bp)
                assert drc_clean["status"] == "passed" and drc_clean["complete"] is True
                fab = await call("easyeda_build_fabrication_package", binding_id=bp, package_name="e2e_routed_fab")
                assert fab.get("status") == "verified", fab
                assert fab["fabrication_ready"] is True
                mf = json.loads(Path(fab["manifest_path"]).read_text(encoding="utf-8"))
                assert mf["validation"]["overall_passed"] is True
                assert hashlib.sha256(Path(fab["manifest_path"]).read_bytes()).hexdigest() == fab["manifest_sha256"]
                print("LIVE_ROUTE_STDIO full_chain_sch_sync_move_route_pour_0drc_fab_verified=true")

        cli("session", "close", "--session", sid, "--destroy", "true")
        owned.discard(sid)

    with tempfile.TemporaryDirectory(prefix="easyeda-mcp-live-test-") as directory:
        root = Path(directory)
        proj1 = root / "route_direct.eprj3"
        proj2 = root / "route_stdio_e2e.eprj3"
        art_root = root / "artifacts"
        art_root.mkdir()
        shutil.copytree(FIXTURE, proj1)
        shutil.copytree(FIXTURE, proj2)
        try:
            asyncio.run(scenario_direct(root, proj1))
            asyncio.run(scenario_outer_stdio_full_chain(root, proj2, art_root))
        finally:
            for item in cli("session", "list"):
                if item.get("origin") == "cli" and item.get("path") in {str(proj1), str(proj2)} and item.get("status") == "alive":
                    owned.add(item["sessionId"])
            for sid in list(owned):
                cli("session", "close", "--session", sid, "--destroy", "true")
                owned.remove(sid)
    assert not root.exists() and not owned
    print("LIVE_ROUTE owned_sessions_destroyed=true temporary_projects_removed=true")
