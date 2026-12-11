import asyncio
import copy
import json
import math
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from easyeda_agent_mcp.models import EdaError, PinExpectation, Target
from easyeda_agent_mcp.pcb import (board_outline_summary, compare_schematic_pcb_parity,
                                   compute_pad_neighborhood, extract_pcb_component_pins,
                                   format_pcb_document_view, format_pcb_project_view,
                                   normalize_pcb_drc_check)
from easyeda_agent_mcp.persistence import ApplyRequest, ChangeManager, ChangeOperation
from easyeda_agent_mcp.review import review_pcb, review_pcb_delta
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports.native128 import (format_decimal, mil_to_mm_decimal,
                                                    mm_to_mil_decimal, normalize_pcb_angle,
                                                    normalize_pcb_layer, transform_pcb_pad)


def _sample_pcb_snapshot(*, locked=False, connected=False, with_outline=True, synced=True):
    r1_pins = [
        {"primitiveId": "c1e13", "parentComponentId": "c1", "padNumber": "1", "net": "",
         "layer": 1, "x": 983.0, "y": 1000.0, "rotation": 0, "pad": ["RECT", 22.3, 21.3, 0],
         "hole": None, "padType": 0, "locked": False, "connectedPrimitives": []},
        {"primitiveId": "c1e12", "parentComponentId": "c1", "padNumber": "2", "net": "MCP_TEST" if synced else "",
         "layer": 1, "x": 1017.0, "y": 1000.0, "rotation": 0, "pad": ["RECT", 22.3, 21.3, 0],
         "hole": None, "padType": 0, "locked": False,
         "connectedPrimitives": [{"primitiveId": "l1", "primitiveType": "Line"}] if connected else []},
    ]
    r2_pins = [
        {"primitiveId": "c2e13", "parentComponentId": "c2", "padNumber": "1", "net": "MCP_TEST",
         "layer": 1, "x": 1083.0, "y": 1000.0, "rotation": 0, "pad": ["RECT", 22.3, 21.3, 0],
         "hole": None, "padType": 0, "locked": False, "connectedPrimitives": []},
        {"primitiveId": "c2e12", "parentComponentId": "c2", "padNumber": "2", "net": "",
         "layer": 1, "x": 1117.0, "y": 1000.0, "rotation": 0, "pad": ["RECT", 22.3, 21.3, 0],
         "hole": None, "padType": 0, "locked": False, "connectedPrimitives": []},
    ]
    comps = [
        {"primitiveId": "c1", "designator": "R1", "name": "10k", "uniqueId": "gge1" if synced else "",
         "footprint": {"uuid": "fp1", "libraryUuid": "p", "name": "R0402"},
         "layer": 1, "x": 1000.0, "y": 1000.0, "rotation": 0, "locked": locked, "pins": r1_pins},
    ]
    if synced:
        comps.append(
            {"primitiveId": "c2", "designator": "R2", "name": "10k", "uniqueId": "gge2",
             "footprint": {"uuid": "fp1", "libraryUuid": "p", "name": "R0402"},
             "layer": 1, "x": 1100.0, "y": 1000.0, "rotation": 0, "locked": False, "pins": r2_pins}
        )
    lines = [{"primitiveId": "l1", "net": "MCP_TEST", "layer": 1, "startX": 1017.0, "startY": 1000.0,
              "endX": 1083.0, "endY": 1000.0, "width": 10.0, "locked": False}] if connected else []
    vias = [{"primitiveId": "v1", "net": "MCP_TEST", "x": 1050.0, "y": 1020.0,
             "diameter": 24.0, "holeDiameter": 12.0, "viaType": 0, "locked": False}]
    outlines = [{"primitiveId": "o1", "layer": 11, "width": 10.0,
                 "source": [0, 0, "L", 0, 2000, 2500, 2000, 2500, 0, 0, 0], "points": None}] if with_outline else []
    return {
        "current": {"uuid": "pcb1", "documentType": 3},
        "pcb": {"uuid": "pcb1", "name": "PCB1", "parentBoardName": "Board1"},
        "board": {"uuid": "b1", "name": "Board1", "schematicUuid": "sch1", "schematicName": "Schematic1"},
        "origin": {"offsetX": 0, "offsetY": 0},
        "layers": [{"id": 1, "name": "Top Layer", "type": "SIGNAL", "status": 1, "locked": False},
                   {"id": 2, "name": "Bottom Layer", "type": "SIGNAL", "status": 1, "locked": False},
                   {"id": 11, "name": "Board Outline Layer", "type": "OTHER", "status": 1, "locked": False}],
        "components": comps,
        "freePads": [],
        "lines": lines,
        "arcs": [],
        "vias": vias,
        "outlines": outlines,
        "nets": [{"net": "MCP_TEST", "length": 66.0}] if synced else [],
        "pcbNetlist": "{}",
    }


def _sample_sch_netlist(project_id="p", extra_r3=False):
    comps = {
        "gge1": {"props": {"Designator": "R1", "FootprintName": "R0402", "Convert to PCB": "yes"},
                 "pinInfoMap": {"1": {"number": "1", "net": ""}, "2": {"number": "2", "net": "MCP_TEST"}}},
        "gge2": {"props": {"Designator": "R2", "FootprintName": "R0402", "Convert to PCB": "yes"},
                 "pinInfoMap": {"1": {"number": "1", "net": "MCP_TEST"}, "2": {"number": "2", "net": ""}}},
    }
    if extra_r3:
        comps["gge3"] = {"props": {"Designator": "R3", "FootprintName": "R0402", "Convert to PCB": "yes"},
                         "pinInfoMap": {"1": {"number": "1", "net": "SIG_NEW"}, "2": {"number": "2", "net": ""}}}
    return json.dumps({"version": "2.0.0", "projectId": project_id, "components": comps})


def test_pcb_units_and_measured_pad_transform():
    assert format_decimal(mil_to_mm_decimal(1000), 4) == "25.4"
    assert format_decimal(mm_to_mil_decimal("25.4"), 4) == "1000"
    assert normalize_pcb_layer("top") == 1 and normalize_pcb_layer(2) == 2
    assert normalize_pcb_angle(-90) == 270.0 and normalize_pcb_angle(0) == 0.0
    # Matches live 4.1.128 C1525 measurement: Pin 1 local (-122.0, +72.8) at (1000, 800)
    # Top rot=90 -> (927.2, 678.0); Bottom rot=90 -> (1072.8, 678.0)
    tx, ty = transform_pcb_pad(878.0, 872.8, 1000.0, 800.0, 0, 1, 1000.0, 800.0, 90, 1)
    assert math.isclose(tx, 927.2, abs_tol=1e-4) and math.isclose(ty, 678.0, abs_tol=1e-4)
    bx, by = transform_pcb_pad(878.0, 872.8, 1000.0, 800.0, 0, 1, 1000.0, 800.0, 90, 2)
    assert math.isclose(bx, 1072.8, abs_tol=1e-4) and math.isclose(by, 678.0, abs_tol=1e-4)


def test_pcb_read_views_and_pad_neighborhood_window():
    snap = _sample_pcb_snapshot(connected=True, with_outline=True, synced=True)
    doc_view = format_pcb_document_view(snap)
    assert len(doc_view["entities"]) == 2 and len(doc_view["pads"]) == 4
    assert doc_view["board_outline"]["present"] is True
    assert doc_view["copper_summary"]["track_line_count"] == 1
    proj_view = format_pcb_project_view(snap)
    assert proj_view["layer_summary"]["copper_layer_count"] == 2
    assert proj_view["counts"]["vias"] == 1

    pins_by_des = extract_pcb_component_pins(snap, "R1")
    pins_by_id = extract_pcb_component_pins(snap, "c1")
    assert len(pins_by_des) == 2 and pins_by_des == pins_by_id

    # Query 2.0 mm (~78.74 mil) window around R1 pad 2 at (1017, 1000)
    win = compute_pad_neighborhood(snap, component_id="R1", pad_number="2", radius_mm=2.0)
    assert win["target_pad"]["primitive_id"] == "c1e12"
    assert win["target_pad"]["net"] == "MCP_TEST"
    # c1e13 is 34 mil away (~0.86 mm); c2e13 is 66 mil away (~1.68 mm); c2e12 is 100 mil away (> 2mm!)
    neighbor_ids = [n["primitive_id"] for n in win["neighbor_pads"]]
    assert neighbor_ids == ["c1e13", "c2e13"]
    assert win["neighbor_pads"][0]["same_net"] is False
    assert win["neighbor_pads"][1]["same_net"] is True
    assert win["nearby_tracks_summary"]["count"] == 1 and win["nearby_tracks_summary"]["same_net_count"] == 1
    assert win["nearby_vias_summary"]["count"] == 1 and win["nearby_vias_summary"]["same_net_count"] == 1
    assert win["board_outline_summary"]["present"] is True and win["board_outline_summary"]["inside_outline"] is True

    # Pagination & lookup by pad_primitive_id
    page1 = compute_pad_neighborhood(snap, pad_primitive_id="c1e12", radius_mm=3.0, offset=0, limit=1)
    assert len(page1["neighbor_pads"]) == 1 and page1["pagination"]["next_offset"] == 1
    assert page1["pagination"]["total"] == 3

    # Bounds & invalid arguments
    with pytest.raises(EdaError) as exc:
        compute_pad_neighborhood(snap, component_id="R1", pad_number="2", radius_mm=25.0)
    assert exc.value.code == "INVALID_ARGUMENT"
    with pytest.raises(EdaError) as exc2:
        compute_pad_neighborhood(snap, component_id="R1", pad_number="99", radius_mm=2.0)
    assert exc2.value.code == "TARGET_MISMATCH"


def test_schematic_pcb_parity_matched_and_mismatch():
    snap_synced = _sample_pcb_snapshot(synced=True)
    sch_nl = _sample_sch_netlist()
    matched = compare_schematic_pcb_parity(sch_nl, snap_synced, project_id="p")
    assert matched["status"] == "matched"
    assert matched["summary"]["matched_component_count"] == 2
    assert matched["missing_on_pcb"] == [] and matched["extra_on_pcb"] == [] and matched["pad_net_mismatches"] == []

    # Stale PCB (R1 has empty uniqueId, R2 missing, R3 missing)
    snap_unsynced = _sample_pcb_snapshot(synced=False)
    mismatch = compare_schematic_pcb_parity(_sample_sch_netlist(extra_r3=True), snap_unsynced, project_id="p")
    assert mismatch["status"] == "mismatch"
    assert len(mismatch["missing_on_pcb"]) == 3
    assert len(mismatch["extra_on_pcb"]) == 1 and mismatch["extra_on_pcb"][0]["reason"] == "empty_unique_id"

    # Pad net mismatch on matched component
    snap_wrong_net = _sample_pcb_snapshot(synced=True)
    snap_wrong_net["components"][0]["pins"][1]["net"] = "WRONG_NET"
    net_diff = compare_schematic_pcb_parity(sch_nl, snap_wrong_net, project_id="p")
    assert net_diff["status"] == "mismatch" and len(net_diff["pad_net_mismatches"]) == 1


def test_pcb_drc_normalization_and_delta_completeness():
    target = Target(project_id="p", document_id="pcb1", document_kind="PCB",
                    session_id="s", connection_epoch="e1", transport="native")
    passed = normalize_pcb_drc_check(
        {"ok": True, "result": {"state": "passed", "totalCount": 0, "failedItems": 0, "violations": [], "groups": []}},
        target, "rev1",
    )
    assert passed["status"] == "passed" and passed["complete"] is True

    # Incomplete / truncated / failedItems > 0 MUST NEVER pass!
    for bad in (
        {"ok": False, "incomplete": True, "message": "INCOMPLETE_RESULT"},
        {"ok": True, "result": {"state": "passed", "totalCount": 0, "failedItems": 1, "violations": []}},
        {"ok": True, "result": {"state": "failed", "totalCount": 2, "failedItems": 0, "violations": [{"ruleName": "x"}]}},
        {"ok": True, "result": {"state": "incomplete", "totalCount": 0, "failedItems": 0, "violations": []}},
    ):
        norm = normalize_pcb_drc_check(bad, target, "rev1")
        assert norm["status"] == "incomplete" and norm["complete"] is False

    # Baseline Delta: volatile globalIndex shift must NOT create false introduced/resolved!
    snap = _sample_pcb_snapshot(synced=True)
    v_a = {"ruleName": "Common", "errorType": "No Connection", "layerIds": [1],
           "position": {"x": 1017.0001, "y": 1000.0}, "obj1": "c1e12", "obj1Type": "SMD Pad",
           "explanation": "Common", "globalIndex": "err0"}
    v_b = {"ruleName": "Common", "errorType": "No Connection", "layerIds": [1],
           "position": {"x": 1083.0, "y": 1000.0}, "obj1": "c2e13", "obj1Type": "SMD Pad",
           "explanation": "Common", "globalIndex": "err1"}
    v_c = {"ruleName": "Clearance", "errorType": "Clearance Error", "layerIds": [1],
           "position": {"x": 500.0, "y": 500.0}, "obj1": "p9", "obj1Type": "SMD Pad",
           "explanation": "Clearance", "globalIndex": "err1"}
    chk1 = normalize_pcb_drc_check(
        {"ok": True, "result": {"state": "failed", "totalCount": 2, "failedItems": 0, "violations": [v_a, v_b]}},
        target, "rev1",
    )
    # In rev2, v_a resolved, v_b shifted from err1 -> err0, and v_c introduced!
    v_b_shifted = {**v_b, "globalIndex": "err0"}
    chk2 = normalize_pcb_drc_check(
        {"ok": True, "result": {"state": "failed", "totalCount": 2, "failedItems": 0, "violations": [v_b_shifted, v_c]}},
        target, "rev2",
    )
    base_rev = review_pcb(snap, chk1, target=target.model_dump(), revision="rev1")
    cur_rev = review_pcb(snap, chk2, target=target.model_dump(), revision="rev2")
    delta = review_pcb_delta(cur_rev, base_rev)
    assert delta["delta"]["status"] == "complete"
    assert len(delta["delta"]["historical"]) == 1
    assert len(delta["delta"]["introduced"]) == 1
    assert len(delta["delta"]["resolved"]) == 1

    # Incomplete baseline cannot produce complete delta or passed overall status
    bad_base = {**base_rev, "complete": False, "status": "incomplete"}
    inc = review_pcb_delta(review_pcb(snap, passed, target=target.model_dump(), revision="rev1"), bad_base)
    assert inc["delta"]["status"] == "incomplete" and inc["status"] == "incomplete"


def pcb_harness(*, mode="controlled_write", ttl=300, locked=False, connected=False,
                with_outline=True, synced=True, sch_nl_available=True, sch_nl_stale=False, extra_r3=False):
    target = Target(project_id="p", document_id="pcb1", document_kind="PCB",
                    session_id="s", transport="native", connection_epoch="epoch-1", local_path="unused.eprj3")
    snap = _sample_pcb_snapshot(locked=locked, connected=connected, with_outline=with_outline, synced=synced)
    sch_raw = _sample_sch_netlist(project_id="p", extra_r3=extra_r3) if sch_nl_available else None

    atoms = {
        ("pcb/PCB1.epcb2", "pcb1", "DOCHEAD", "pcb1"): {"docType": "PCB", "uuid": "pcb1"},
        ("pcb/PCB1.epcb2", "pcb1", "COMPONENT", "c1"): {
            "layerId": 1, "x": 1000.0, "y": 1000.0, "angle": 0, "locked": locked,
            "attrs": {"Unique ID": "gge1" if synced else ""},
        },
        ("pcb/PCB1.epcb2", "pcb1", "ATTR", "c1e16"): {
            "parentId": "c1", "layerId": 3, "x": 960.0, "y": 1028.0, "angle": 0, "mirror": False,
            "key": "Designator", "value": "R1",
        },
        ("pcb/PCB1.epcb2", "pcb1", "PAD_NET", '["PAD_NET","c1","1","e13"]'): {"padNet": ""},
        ("pcb/PCB1.epcb2", "pcb1", "PAD_NET", '["PAD_NET","c1","2","e12"]'): {"padNet": "MCP_TEST" if synced else ""},
    }
    if synced:
        atoms[("pcb/PCB1.epcb2", "pcb1", "COMPONENT", "c2")] = {
            "layerId": 1, "x": 1100.0, "y": 1000.0, "angle": 0, "locked": False,
            "attrs": {"Unique ID": "gge2"},
        }
        atoms[("pcb/PCB1.epcb2", "pcb1", "ATTR", "c2e16")] = {
            "parentId": "c2", "layerId": 3, "x": 1060.0, "y": 1028.0, "angle": 0, "mirror": False,
            "key": "Designator", "value": "R2",
        }
        atoms[("pcb/PCB1.epcb2", "pcb1", "PAD_NET", '["PAD_NET","c2","1","e13"]')] = {"padNet": "MCP_TEST"}
        atoms[("pcb/PCB1.epcb2", "pcb1", "PAD_NET", '["PAD_NET","c2","2","e12"]')] = {"padNet": ""}

    state = {"snapshot": snap, "atoms": atoms, "revision": "base", "live_revision": "live-base", "files": []}

    class Native:
        calls = 0
        fail_write = False
        fail_save = False
        def fresh_schematic_netlist(self, t, explicit=None):
            if sch_nl_stale:
                return None, "Schematic files changed on disk since last read"
            if sch_raw is None:
                return None, "Run easyeda_query_schematic_nets first"
            return sch_raw, None
        async def write_capabilities(self, t):
            return {"move_pcb_component": True, "sync_schematic_to_pcb": True}
        async def mutate(self, t, op, expected, *, expires_at):
            self.calls += 1
            if self.fail_write:
                raise TimeoutError("Execution not interrupted")
            if op["action"] == "move_pcb_component":
                c = next(x for x in state["snapshot"]["components"] if x["primitiveId"] == op["component_id"])
                cx0, cy0, rot0, lay0 = c["x"], c["y"], c["rotation"], c["layer"]
                cx1, cy1, rot1, lay1 = op["x"], op["y"], op["rotation"], op["layer"]
                c.update(x=cx1, y=cy1, rotation=rot1, layer=lay1)
                for p in c["pins"]:
                    nx, ny = transform_pcb_pad(p["x"], p["y"], cx0, cy0, rot0, lay0, cx1, cy1, rot1, lay1)
                    p.update(x=round(nx, 4), y=round(ny, 4), layer=lay1 if p["layer"] in {1, 2} else p["layer"])
                state["atoms"][("pcb/PCB1.epcb2", "pcb1", "COMPONENT", op["component_id"])].update(
                    x=cx1, y=cy1, angle=rot1, layerId=lay1
                )
                state["atoms"][("pcb/PCB1.epcb2", "pcb1", "ATTR", f"{op['component_id']}e16")].update(
                    layerId=4 if lay1 == 2 else 3, angle=rot1, mirror=(lay1 == 2)
                )
                state["revision"] = "moved"
                return {"primitiveId": c["primitiveId"], "designator": c["designator"],
                        "x": cx1, "y": cy1, "rotation": rot1, "layer": lay1}
            if op["action"] == "sync_schematic_to_pcb":
                parsed = json.loads(sch_raw)["components"]
                new_comps = []
                # Rebuild PCB components preserving matched ones
                existing_by_uid = {c["uniqueId"]: c for c in state["snapshot"]["components"] if c["uniqueId"]}
                # Clear old COMPONENT/ATTR/PAD_NET in pcb1 scope
                for k in list(state["atoms"]):
                    if k[1] == "pcb1" and k[2] in {"COMPONENT", "ATTR", "PAD_NET"}:
                        del state["atoms"][k]
                for idx, (uid, entry) in enumerate(sorted(parsed.items()), start=1):
                    des = entry["props"]["Designator"]
                    if uid in existing_by_uid:
                        comp = copy.deepcopy(existing_by_uid[uid])
                        cid = comp["primitiveId"]
                        for p in comp["pins"]:
                            p["net"] = entry["pinInfoMap"][p["padNumber"]]["net"]
                    else:
                        cid = f"sync_c{idx}"
                        comp = {
                            "primitiveId": cid, "designator": des, "name": "10k", "uniqueId": uid,
                            "footprint": {"uuid": "fp1", "libraryUuid": "p", "name": "R0402"},
                            "layer": 1, "x": 200.0 * idx, "y": 300.0, "rotation": 0, "locked": False,
                            "pins": [
                                {"primitiveId": f"{cid}e13", "parentComponentId": cid, "padNumber": "1",
                                 "net": entry["pinInfoMap"]["1"]["net"], "layer": 1, "x": 200.0 * idx - 17, "y": 300.0,
                                 "rotation": 0, "pad": ["RECT", 22.3, 21.3, 0], "hole": None, "padType": 0,
                                 "locked": False, "connectedPrimitives": []},
                                {"primitiveId": f"{cid}e12", "parentComponentId": cid, "padNumber": "2",
                                 "net": entry["pinInfoMap"]["2"]["net"], "layer": 1, "x": 200.0 * idx + 17, "y": 300.0,
                                 "rotation": 0, "pad": ["RECT", 22.3, 21.3, 0], "hole": None, "padType": 0,
                                 "locked": False, "connectedPrimitives": []},
                            ],
                        }
                    new_comps.append(comp)
                    state["atoms"][("pcb/PCB1.epcb2", "pcb1", "COMPONENT", cid)] = {
                        "layerId": comp["layer"], "x": comp["x"], "y": comp["y"], "angle": comp["rotation"],
                        "locked": False, "attrs": {"Unique ID": uid},
                    }
                    state["atoms"][("pcb/PCB1.epcb2", "pcb1", "ATTR", f"{cid}e16")] = {
                        "parentId": cid, "layerId": 3, "key": "Designator", "value": des,
                    }
                    state["atoms"][("pcb/PCB1.epcb2", "pcb1", "PAD_NET", f'["PAD_NET","{cid}","1","e13"]')] = {
                        "padNet": entry["pinInfoMap"]["1"]["net"],
                    }
                    state["atoms"][("pcb/PCB1.epcb2", "pcb1", "PAD_NET", f'["PAD_NET","{cid}","2","e12"]')] = {
                        "padNet": entry["pinInfoMap"]["2"]["net"],
                    }
                state["snapshot"]["components"] = new_comps
                state["revision"] = "synced"
                return {"imported": True, "componentCount": len(new_comps),
                        "designators": sorted(c["designator"] for c in new_comps)}
            raise AssertionError(f"Unexpected action {op}")
        async def persist(self, t):
            if self.fail_save:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Barrier failed")
            return {"saved": True, "persist": {"isFolder": True, "pendingDocs": [], "pendingManifest": False}, "reloaded": True}

    native = Native()
    sessions = SimpleNamespace(settings=Settings(mode=mode), native=native, target=lambda _: target)
    now = [1.0]
    manager = ChangeManager(sessions, clock=lambda: now[0], ttl=ttl)
    async def capture(_):
        return copy.deepcopy(state)
    manager._capture = capture
    return manager, state, native, sessions, now


@pytest.mark.parametrize("unit,x,y,rot,layer", [
    ("mil", 1500.0, 1200.0, 90, 1),
    ("mm", 25.4, 25.4, 180, "bottom"),
])
def test_move_pcb_component_full_lifecycle(unit, x, y, rot, layer):
    async def run():
        m, state, native, _, _ = pcb_harness()
        before = copy.deepcopy(state)
        op = ChangeOperation(action="move_pcb_component", component_id="c1", x=x, y=y, unit=unit, rotation=rot, layer=layer)
        preview = await m.preview("b", op)
        assert state == before and native.calls == 0 and preview["source_modified"] is False
        assert preview["expected_difference"]["safety_guards"]["locked"] is False
        assert preview["expected_difference"]["safety_guards"]["inside_board_outline"] is True
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        applied = await m.apply("b", req)
        assert applied["execution_status"] == "executed" and applied["persistence_status"] == "unverified"
        saved = await m.save("b", req)
        assert saved["persistence_status"] == "verified"
        assert saved["moved_pcb_component"]["layer"] == (2 if layer == "bottom" else 1)
        with pytest.raises(EdaError) as exc:
            await m.apply("b", req)
        assert exc.value.code == "STALE_PREVIEW"
    asyncio.run(run())


@pytest.mark.parametrize("bad_case", [
    "locked", "connected", "outside_outline", "noop_pose", "missing_component", "read_only", "expired", "drift", "timeout",
])
def test_move_pcb_component_safety_guards(bad_case):
    async def run():
        m, state, native, _, now = pcb_harness(
            mode="read_only" if bad_case == "read_only" else "controlled_write",
            locked=(bad_case == "locked"),
            connected=(bad_case == "connected"),
            ttl=10,
        )
        kwargs = dict(action="move_pcb_component", component_id="c1", x=1500.0, y=1200.0, rotation=90)
        if bad_case == "outside_outline":
            kwargs.update(x=5000.0, y=5000.0)
        elif bad_case == "noop_pose":
            kwargs.update(x=1000.0, y=1000.0, rotation=0)
        elif bad_case == "missing_component":
            kwargs["component_id"] = "nonexistent"

        if bad_case in {"locked", "connected", "outside_outline", "noop_pose", "missing_component"}:
            with pytest.raises(EdaError) as exc:
                await m.preview("b", ChangeOperation(**kwargs))
            expected = {
                "locked": "UNSUPPORTED_CAPABILITY",
                "connected": "UNSUPPORTED_CAPABILITY",
                "outside_outline": "INVALID_ARGUMENT",
                "noop_pose": "INVALID_ARGUMENT",
                "missing_component": "TARGET_MISMATCH",
            }[bad_case]
            assert exc.value.code == expected and native.calls == 0
            return

        preview = await m.preview("b", ChangeOperation(**kwargs))
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        if bad_case == "expired":
            now[0] = 15
        elif bad_case == "drift":
            state["revision"] = "external-drift"
        elif bad_case == "timeout":
            native.fail_write = True
        with pytest.raises(EdaError) as exc:
            await m.apply("b", req)
        expected_code = {"read_only": "READ_ONLY_MODE", "expired": "STALE_PREVIEW",
                         "drift": "SOURCE_CHANGED", "timeout": "OUTCOME_UNKNOWN"}[bad_case]
        assert exc.value.code == expected_code
        if bad_case == "timeout":
            with pytest.raises(EdaError) as exc2:
                await m.save("b", req)
            assert exc2.value.code == "OUTCOME_UNKNOWN" and native.calls == 1
        else:
            assert native.calls == 0
    asyncio.run(run())


@pytest.mark.parametrize("tamper", ["unchanged_disk", "other_comp_moved", "pad_net_changed", "non_pcb_file_changed", "pad_mismatch"])
def test_move_pcb_component_persistence_catches_tamper(tamper):
    async def run():
        m, state, _, _, _ = pcb_harness()
        disk_before = copy.deepcopy(state["atoms"])
        op = ChangeOperation(action="move_pcb_component", component_id="c1", x=1500.0, y=1200.0, rotation=90)
        preview = await m.preview("b", op)
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        await m.apply("b", req)
        if tamper == "unchanged_disk":
            state["atoms"] = disk_before
        elif tamper == "other_comp_moved":
            state["snapshot"]["components"][1]["x"] = 9999.0
        elif tamper == "pad_net_changed":
            state["atoms"][("pcb/PCB1.epcb2", "pcb1", "PAD_NET", '["PAD_NET","c1","2","e12"]')]["padNet"] = "BAD"
        elif tamper == "non_pcb_file_changed":
            state["atoms"][("sch/Schematic1/P1.esch2", "sch1", "COMPONENT", "s1")] = {"x": 1}
        elif tamper == "pad_mismatch":
            state["snapshot"]["components"][0]["pins"][0]["x"] = 0.0
        with pytest.raises(EdaError) as exc:
            await m.save("b", req)
        assert exc.value.code == "PERSISTENCE_UNVERIFIED"
    asyncio.run(run())


def test_sync_schematic_to_pcb_full_lifecycle():
    async def run():
        m, state, native, _, _ = pcb_harness(synced=False, extra_r3=True)
        before = copy.deepcopy(state)
        op = ChangeOperation(action="sync_schematic_to_pcb")
        preview = await m.preview("b", op)
        assert state == before and native.calls == 0 and preview["source_modified"] is False
        assert preview["expected_difference"]["parity_before"]["status"] == "mismatch"
        assert len(preview["expected_difference"]["parity_before"]["missing_on_pcb"]) == 3
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        applied = await m.apply("b", req)
        assert applied["execution_status"] == "executed" and applied["persistence_status"] == "unverified"
        saved = await m.save("b", req)
        assert saved["persistence_status"] == "verified"
        assert saved["sync_verified"]["parity_status"] == "matched"
        assert saved["sync_verified"]["summary"]["schematic_component_count"] == 3
    asyncio.run(run())


@pytest.mark.parametrize("bad_case", ["no_sch_netlist", "stale_sch_netlist", "no_board_schematic"])
def test_sync_schematic_to_pcb_rejections(bad_case):
    async def run():
        m, state, native, _, _ = pcb_harness(
            synced=False,
            sch_nl_available=(bad_case != "no_sch_netlist"),
            sch_nl_stale=(bad_case == "stale_sch_netlist"),
        )
        if bad_case == "no_board_schematic":
            state["snapshot"]["board"] = None
        with pytest.raises(EdaError) as exc:
            await m.preview("b", ChangeOperation(action="sync_schematic_to_pcb"))
        expected = "SOURCE_CHANGED" if bad_case == "stale_sch_netlist" else "UNSUPPORTED_CAPABILITY"
        assert exc.value.code == expected and native.calls == 0
    asyncio.run(run())


@pytest.mark.parametrize("tamper", ["unchanged_disk", "parity_still_bad", "preserved_comp_moved", "sch_file_touched", "disk_pad_net_wrong"])
def test_sync_schematic_to_pcb_persistence_catches_tamper(tamper):
    async def run():
        m, state, _, _, _ = pcb_harness(synced=True, extra_r3=True)
        disk_before = copy.deepcopy(state["atoms"])
        preview = await m.preview("b", ChangeOperation(action="sync_schematic_to_pcb"))
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        await m.apply("b", req)
        if tamper == "unchanged_disk":
            state["atoms"] = disk_before
        elif tamper == "parity_still_bad":
            state["snapshot"]["components"][-1]["pins"][0]["net"] = ""
        elif tamper == "preserved_comp_moved":
            state["snapshot"]["components"][0]["x"] = 4321.0
        elif tamper == "sch_file_touched":
            state["atoms"][("sch/Schematic1/P1.esch2", "sch1", "COMPONENT", "s9")] = {"x": 1}
        elif tamper == "disk_pad_net_wrong":
            for k, v in state["atoms"].items():
                if k[2] == "PAD_NET" and v.get("padNet") == "SIG_NEW":
                    v["padNet"] = "CORRUPT"
        with pytest.raises(EdaError) as exc:
            await m.save("b", req)
        assert exc.value.code == "PERSISTENCE_UNVERIFIED"
    asyncio.run(run())
