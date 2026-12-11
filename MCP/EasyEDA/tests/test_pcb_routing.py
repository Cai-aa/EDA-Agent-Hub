"""Unit tests for deterministic 2-layer PCB routing, open-connection diagnostics,
copper pour planning, structured Stuck Report, and immutable session rip/rollback."""
from __future__ import annotations

import asyncio
import copy
import json
import math
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from easyeda_agent_mcp.models import EdaError, Target
from easyeda_agent_mcp.persistence import ApplyRequest, ChangeManager, ChangeOperation
from easyeda_agent_mcp.routing import (
    RoutingAdvice,
    RoutingHistory,
    build_drc_stuck_report,
    inspect_open_connections,
    plan_pcb_pour,
    plan_pcb_route,
)
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports.native128 import digest, pcb_snapshot_digest


def _board_snapshot(
    *,
    extra_pads: list[dict] | None = None,
    lines: list[dict] | None = None,
    vias: list[dict] | None = None,
    pours: list[dict] | None = None,
    poured: list[dict] | None = None,
    ratlines: dict | None = None,
    with_outline: bool = True,
    pad_layer: int = 1,
    r2_x: float = 400.0,
    r2_y: float = 200.0,
) -> dict:
    """Clean 1000x800 mil (25.4x20.32 mm) 2-layer test board with R1(SIG_A) and R2(SIG_A)."""
    r1_pins = [
        {"primitiveId": "p_r1_1", "parentComponentId": "c1", "padNumber": "1", "net": "OTHER_NET",
         "layer": pad_layer, "x": 160.0, "y": 200.0, "rotation": 0, "pad": ["RECT", 22.0, 22.0, 0],
         "hole": None, "padType": 0, "locked": False, "connectedPrimitives": []},
        {"primitiveId": "p_r1_2", "parentComponentId": "c1", "padNumber": "2", "net": "SIG_A",
         "layer": pad_layer, "x": 200.0, "y": 200.0, "rotation": 0, "pad": ["RECT", 22.0, 22.0, 0],
         "hole": None, "padType": 0, "locked": False, "connectedPrimitives": []},
    ]
    r2_pins = [
        {"primitiveId": "p_r2_1", "parentComponentId": "c2", "padNumber": "1", "net": "SIG_A",
         "layer": pad_layer, "x": r2_x, "y": r2_y, "rotation": 0, "pad": ["RECT", 22.0, 22.0, 0],
         "hole": None, "padType": 0, "locked": False, "connectedPrimitives": []},
        {"primitiveId": "p_r2_2", "parentComponentId": "c2", "padNumber": "2", "net": "OTHER_NET",
         "layer": pad_layer, "x": r2_x + 40.0, "y": r2_y, "rotation": 0, "pad": ["RECT", 22.0, 22.0, 0],
         "hole": None, "padType": 0, "locked": False, "connectedPrimitives": []},
    ]
    comps = [
        {"primitiveId": "c1", "designator": "R1", "name": "10k", "uniqueId": "gge1",
         "footprint": {"uuid": "fp1", "libraryUuid": "p", "name": "R0402"},
         "layer": 1, "x": 180.0, "y": 200.0, "rotation": 0, "locked": False, "pins": r1_pins},
        {"primitiveId": "c2", "designator": "R2", "name": "10k", "uniqueId": "gge2",
         "footprint": {"uuid": "fp1", "libraryUuid": "p", "name": "R0402"},
         "layer": 1, "x": r2_x + 20.0, "y": r2_y, "rotation": 0, "locked": False, "pins": r2_pins},
    ]
    outlines = (
        [{"primitiveId": "o1", "layer": 11, "width": 10.0,
          "source": [0.0, 0.0, "L", 1000.0, 0.0, 1000.0, 800.0, 0.0, 800.0, 0.0, 0.0], "points": None}]
        if with_outline else []
    )
    free_pads = list(extra_pads or [])
    nets = sorted({p["net"] for c in comps for p in c["pins"] if p["net"]}
                  | {p["net"] for p in free_pads if p.get("net")})
    snap = {
        "current": {"uuid": "pcb1", "documentType": 3},
        "pcb": {"uuid": "pcb1", "name": "PCB1", "parentBoardName": "Board1"},
        "board": {"uuid": "b1", "name": "Board1", "schematicUuid": "sch1", "schematicName": "Schematic1"},
        "origin": {"offsetX": 0, "offsetY": 0},
        "layers": [
            {"id": 1, "name": "Top Layer", "type": "SIGNAL", "status": 1, "locked": False},
            {"id": 2, "name": "Bottom Layer", "type": "SIGNAL", "status": 1, "locked": False},
            {"id": 11, "name": "Board Outline Layer", "type": "OTHER", "status": 1, "locked": False},
        ],
        "components": comps,
        "freePads": free_pads,
        "lines": list(lines or []),
        "arcs": [],
        "vias": list(vias or []),
        "outlines": outlines,
        "pours": list(pours or []),
        "poured": list(poured or []),
        "nets": [{"net": n, "length": 0.0} for n in nets],
        "pcbNetlist": "{}",
    }
    if ratlines is not None:
        snap["ratlines"] = ratlines
    return snap


# ---------------------------------------------------------------------------
# 1. Open connections observation & DRC cross-check
# ---------------------------------------------------------------------------

def test_inspect_open_connections_geometry_ratlines_and_drc_cross_check():
    snap = _board_snapshot(
        ratlines={
            "items": [{
                "primitiveId": "rat1", "net": "SIG_A",
                "startId": "p_r1_2", "endId": "p_r2_1",
                "start": {"x": 200.0, "y": 200.0}, "end": {"x": 400.0, "y": 200.0},
                "length": 200.0, "locked": False,
            }],
            "total": 1, "truncated": False,
        },
    )
    drc = {
        "status": "findings", "complete": True,
        "findings": [
            {"errorType": "No Connection", "obj1": "p_r1_2", "obj1Type": "SMD Pad", "position": {"x": 200.0, "y": 200.0}},
            {"errorType": "No Connection", "obj1": "p_r2_1", "obj1Type": "SMD Pad", "position": {"x": 400.0, "y": 200.0}},
        ],
    }
    report = inspect_open_connections(snap, drc_check=drc, net="SIG_A")
    assert report["source_mode"] == "native_ratlines_and_geometry"
    assert report["open_connection_count"] == 1
    assert report["open_nets"] == ["SIG_A"]
    conn = report["open_connections"][0]
    assert conn["manhattan_mil"] == 200.0
    assert conn["manhattan_mm"] == "5.08"
    assert conn["from_pad"]["primitive_id"] == "p_r1_2"
    assert conn["to_pad"]["primitive_id"] == "p_r2_1"
    assert report["drc_cross_check"]["status"] == "checked"
    assert report["drc_cross_check"]["consistent_with_open_connections"] is True
    assert report["drc_cross_check"]["drc_no_connection_count"] == 2

    # Once routed with a connecting track, geometric open count drops to 0.
    routed_snap = _board_snapshot(lines=[{
        "primitiveId": "l1", "net": "SIG_A", "layer": 1,
        "startX": 200.0, "startY": 200.0, "endX": 400.0, "endY": 200.0,
        "width": 10.0, "locked": False,
    }])
    report_after = inspect_open_connections(routed_snap, net="SIG_A")
    assert report_after["geometric_open_pair_count"] == 0
    assert report_after["open_connection_count"] == 0


# ---------------------------------------------------------------------------
# 2. Deterministic 2-layer A* routing planner + advice + Stuck Report
# ---------------------------------------------------------------------------

def test_router_single_layer_detour_and_determinism():
    # Place a blocking foreign pad right in the middle of (200, 200) -> (400, 200)
    blocker = {
        "primitiveId": "p_blk", "parentComponentId": None, "padNumber": "1", "net": "CLK",
        "layer": 1, "x": 300.0, "y": 200.0, "rotation": 0, "pad": ["RECT", 40.0, 40.0, 0],
        "hole": None, "padType": 0, "locked": False,
    }
    snap = _board_snapshot(extra_pads=[blocker])
    adv = RoutingAdvice(track_width_mm=0.254, clearance_mm=0.2032, work_budget=15_000, allow_45_degree=True)
    r1 = plan_pcb_route(snap, net="SIG_A", advice=adv)
    r2 = plan_pcb_route(snap, net="SIG_A", advice=adv)
    assert r1["ok"] is True
    assert r1 == r2  # 100% deterministic for identical input + work_budget
    assert r1["total_via_count"] == 0
    assert r1["total_line_count"] >= 2  # must detour around blocker!
    # Verify start and end coordinates match pads exactly
    assert math.isclose(r1["lines"][0]["startX"], 200.0, abs_tol=1e-3)
    assert math.isclose(r1["lines"][0]["startY"], 200.0, abs_tol=1e-3)
    assert math.isclose(r1["lines"][-1]["endX"], 400.0, abs_tol=1e-3)
    assert math.isclose(r1["lines"][-1]["endY"], 200.0, abs_tol=1e-3)
    # Verify route never enters blocker pad clearance zone
    for ln in r1["lines"]:
        assert ln["layer"] == 1
        # Must not pass directly through (300, 200)
        assert not (min(ln["startX"], ln["endX"]) <= 300.0 <= max(ln["startX"], ln["endX"])
                    and math.isclose(ln["startY"], 200.0, abs_tol=25.0)
                    and math.isclose(ln["endY"], 200.0, abs_tol=25.0))


def test_router_two_layer_via_crossing_and_layer_limit_stuck_report():
    # Vertical foreign wall on Top Layer (x=300, y=10..790) completely separating R1 and R2 on Top!
    wall = {
        "primitiveId": "l_wall", "net": "BUS_WALL", "layer": 1,
        "startX": 300.0, "startY": 10.0, "endX": 300.0, "endY": 790.0,
        "width": 15.0, "locked": False,
    }
    snap = _board_snapshot(lines=[wall])

    # 1. With both layers allowed -> crosses under wall via Bottom Layer with 2 vias!
    res = plan_pcb_route(snap, net="SIG_A")
    assert res["ok"] is True
    assert res["total_via_count"] == 2
    assert any(l["layer"] == 2 for l in res["lines"])
    assert any(l["layer"] == 1 for l in res["lines"])

    # 2. Restricting to Top Layer only -> MUST return structured stuck_report with layer_limit + blocker_nets!
    stuck = plan_pcb_route(snap, net="SIG_A", advice={"allowed_layers": ["top"], "work_budget": 10_000})
    assert stuck["ok"] is False
    sr = stuck["stuck_report"]
    assert sr["reason_code"] == "layer_limit"
    assert "BUS_WALL" in sr["blocker_nets"]
    assert sr["congested_region_mm"] is not None
    assert any(s["action"] == "allow_both_layers" for s in sr["suggested_next_steps"])


def test_router_advice_preferred_layer_and_avoid_regions():
    # Through-hole pads (layer=12) allow routing on either Top or Bottom without vias
    snap = _board_snapshot(pad_layer=12)
    bottom_pref = plan_pcb_route(snap, net="SIG_A", advice={"preferred_layer": "bottom"})
    assert bottom_pref["ok"] is True
    assert bottom_pref["total_via_count"] == 0
    assert all(l["layer"] == 2 for l in bottom_pref["lines"])

    # Hard avoid region covering y in [4.5mm, 5.6mm] (y=200mil = 5.08mm) across x in [6mm, 9mm]
    avoid = plan_pcb_route(snap, net="SIG_A", advice={
        "preferred_layer": "top",
        "allowed_layers": ["top"],
        "avoid_regions": [{
            "min_x_mm": 6.0, "max_x_mm": 9.0, "min_y_mm": 4.5, "max_y_mm": 5.6,
            "layer": "top", "mode": "hard",
        }],
    })
    assert avoid["ok"] is True
    assert avoid["total_line_count"] >= 2
    # Must detour outside y=200 mil (5.08 mm) in the avoided x band
    assert any(abs(l["startY"] - 200.0) > 10.0 or abs(l["endY"] - 200.0) > 10.0 for l in avoid["lines"])


def test_router_stuck_reports_boxed_in_no_legal_path_out_of_budget_and_unsupported():
    # A. Boxed-in: 4 foreign tracks tightly enclosing pad p_r1_2 at (200, 200) on layer 1
    box_lines = [
        {"primitiveId": "b1", "net": "CAGE_NET", "layer": 1, "startX": 182.0, "startY": 182.0, "endX": 218.0, "endY": 182.0, "width": 12.0, "locked": False},
        {"primitiveId": "b2", "net": "CAGE_NET", "layer": 1, "startX": 218.0, "startY": 182.0, "endX": 218.0, "endY": 218.0, "width": 12.0, "locked": False},
        {"primitiveId": "b3", "net": "CAGE_NET", "layer": 1, "startX": 218.0, "startY": 218.0, "endX": 182.0, "endY": 218.0, "width": 12.0, "locked": False},
        {"primitiveId": "b4", "net": "CAGE_NET", "layer": 1, "startX": 182.0, "startY": 218.0, "endX": 182.0, "endY": 182.0, "width": 12.0, "locked": False},
    ]
    boxed = plan_pcb_route(_board_snapshot(lines=box_lines), net="SIG_A")
    assert boxed["ok"] is False
    assert boxed["stuck_report"]["reason_code"] == "boxed_in"
    assert "CAGE_NET" in boxed["stuck_report"]["blocker_nets"]

    # B. No legal path across both layers: solid walls on BOTH layer 1 and layer 2
    dual_wall = [
        {"primitiveId": "w1", "net": "TOP_WALL", "layer": 1, "startX": 300.0, "startY": 5.0, "endX": 300.0, "endY": 795.0, "width": 20.0, "locked": False},
        {"primitiveId": "w2", "net": "BOT_WALL", "layer": 2, "startX": 300.0, "startY": 5.0, "endX": 300.0, "endY": 795.0, "width": 20.0, "locked": False},
    ]
    no_path = plan_pcb_route(_board_snapshot(lines=dual_wall), net="SIG_A", advice={"grid_step_mm": 0.5, "work_budget": 30_000})
    assert no_path["ok"] is False
    assert no_path["stuck_report"]["reason_code"] == "no_legal_path"
    assert set(no_path["stuck_report"]["blocker_nets"]) >= {"TOP_WALL", "BOT_WALL"}

    # C. Out of budget: tiny work_budget=100 on a long detour
    tall_wall = [{"primitiveId": "tw", "net": "LONG_WALL", "layer": 1, "startX": 300.0, "startY": 5.0, "endX": 300.0, "endY": 720.0, "width": 15.0, "locked": False}]
    oob = plan_pcb_route(_board_snapshot(lines=tall_wall), net="SIG_A",
                         advice={"allowed_layers": ["top"], "grid_step_mm": 0.127, "work_budget": 100})
    assert oob["ok"] is False
    assert oob["stuck_report"]["reason_code"] == "out_of_budget"
    assert oob["stuck_report"]["constraints"]["nodes_expanded"] == 100

    # D. Unsupported topology: net with < 2 pads
    unsup = plan_pcb_route(_board_snapshot(), net="SINGLE_PAD_NET")
    assert unsup["ok"] is False
    assert unsup["stuck_report"]["reason_code"] == "unsupported_topology"

    # E. DRC violation Stuck Report builder resolves blocker nets from snapshot
    drc_sr = build_drc_stuck_report(
        _board_snapshot(),
        net="SIG_A",
        introduced_violations=[{
            "ruleName": "copperThickness1oz", "errorType": "Safe Spacing",
            "obj1": "new_line_1", "obj2": "p_r1_1", "position": {"x": 175.0, "y": 200.0},
        }],
        constraints={"track_width_mm": 0.254},
    )
    assert drc_sr["reason_code"] == "drc_violation"
    assert drc_sr["blocker_nets"] == ["OTHER_NET"]
    assert drc_sr["congested_region_mm"] is not None


# ---------------------------------------------------------------------------
# 3. Copper pour planner
# ---------------------------------------------------------------------------

def test_plan_pcb_pour_inset_and_validation():
    snap = _board_snapshot()
    pour = plan_pcb_pour(snap, net="SIG_A", layer="top", inset_mm=0.5)
    assert pour["layer"] == 1 and pour["boundary_source"] == "board_outline_inset"
    assert pour["polygon_source"][2] == "L"
    assert pour["same_net_copper_present_on_layer"] is True
    assert pour["warnings"] == []

    # Layer 2 has no SIG_A pads/vias -> warns about preserve_silos=False
    pour_bot = plan_pcb_pour(snap, net="SIG_A", layer="bottom", inset_mm=0.5, preserve_silos=False)
    assert pour_bot["layer"] == 2 and pour_bot["same_net_copper_present_on_layer"] is False
    assert len(pour_bot["warnings"]) == 1

    # Nonexistent net rejected
    with pytest.raises(EdaError) as exc:
        plan_pcb_pour(snap, net="NO_SUCH_NET", layer="top")
    assert exc.value.code == "TARGET_MISMATCH"

    # Explicit polygon outside outline rejected
    with pytest.raises(EdaError) as exc2:
        plan_pcb_pour(snap, net="SIG_A", layer="top", polygon_mm=[[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [0.0, 50.0]])
    assert exc2.value.code == "INVALID_ARGUMENT"


# ---------------------------------------------------------------------------
# 4. Transaction lifecycle: route / pour / DRC refuse rollback / dry-run / rip / rollback / fences
# ---------------------------------------------------------------------------

def routing_harness(*, mode="controlled_write", ttl=300, preexisting_lines=None, preexisting_vias=None,
                    force_drc_violation=False, timeout_mutate=False):
    target = Target(project_id="p", document_id="pcb1", document_kind="PCB",
                    session_id="s", transport="native", connection_epoch="epoch-1", local_path="unused.eprj3")
    snap = _board_snapshot(lines=preexisting_lines, vias=preexisting_vias)
    atoms: dict = {
        ("pcb/PCB1.epcb2", "pcb1", "DOCHEAD", "pcb1"): {"docType": "PCB", "uuid": "pcb1"},
        ("pcb/PCB1.epcb2", "pcb1", "COMPONENT", "c1"): {"layerId": 1, "x": 180.0, "y": 200.0, "angle": 0, "locked": False},
        ("pcb/PCB1.epcb2", "pcb1", "COMPONENT", "c2"): {"layerId": 1, "x": 420.0, "y": 200.0, "angle": 0, "locked": False},
    }
    for ln in preexisting_lines or []:
        atoms[("pcb/PCB1.epcb2", "pcb1", "LINE", ln["primitiveId"])] = {
            "netName": ln["net"], "layerId": ln["layer"], "startX": ln["startX"], "startY": ln["startY"],
            "endX": ln["endX"], "endY": ln["endY"], "width": ln["width"], "locked": ln.get("locked", False),
        }
    for v in preexisting_vias or []:
        atoms[("pcb/PCB1.epcb2", "pcb1", "VIA", v["primitiveId"])] = {
            "netName": v["net"], "centerX": v["x"], "centerY": v["y"],
            "holeDiameter": v["holeDiameter"], "viaDiameter": v["diameter"], "locked": v.get("locked", False),
        }

    state = {
        "snap": snap,
        "atoms": atoms,
        "pending_snap": None,
        "pending_atoms": None,
        "seq": 0,
        "now": 1000.0,
        "force_drc_violation": force_drc_violation,
        "timeout_mutate": timeout_mutate,
    }

    def next_id(prefix):
        state["seq"] += 1
        return f"{prefix}_{state['seq']:04d}"

    class FakeNative:
        async def write_capabilities(self, _target):
            return {
                "move_pcb_component": True, "sync_schematic_to_pcb": True,
                "route_pcb_net": True, "pour_pcb_copper": True,
                "rip_pcb_net": True, "rollback_routing_state": True,
            }

        async def mutate(self, _target, op, _expected, *, expires_at):
            if state["timeout_mutate"]:
                raise EdaError("OUTCOME_UNKNOWN", "Simulated timeout")
            action = op["action"]
            if action == "route_pcb_net":
                intro = (
                    [{"ruleName": "copperThickness1oz", "errorType": "Safe Spacing",
                      "obj1": "line_bad", "obj2": "p_r1_1", "position": {"x": 175.0, "y": 200.0}}]
                    if state["force_drc_violation"] else []
                )
                drc_rejected = bool(intro)
                must_rb = (op["commit"] is False) or (op["verify_mode"] == "refuse" and drc_rejected)
                if must_rb:
                    return {
                        "committed": False, "dryRun": op["commit"] is False,
                        "refused": op["commit"] is not False and drc_rejected,
                        "rolledBack": True, "wouldRefuse": drc_rejected,
                        "drcBefore": {"state": "failed", "totalCount": 2, "complete": True},
                        "drcAfter": {"state": "failed" if drc_rejected else "passed", "totalCount": len(intro), "complete": True},
                        "introducedViolations": intro, "resolvedViolations": [],
                        "createdLines": [], "createdVias": [],
                    }
                ns = copy.deepcopy(state["snap"])
                na = copy.deepcopy(state["atoms"])
                created_lines, created_vias = [], []
                for ln in op["lines"]:
                    lid = next_id("ln")
                    rec = {"primitiveId": lid, **ln, "locked": False}
                    ns["lines"].append(rec)
                    na[("pcb/PCB1.epcb2", "pcb1", "LINE", lid)] = {
                        "netName": ln["net"], "layerId": ln["layer"], "startX": ln["startX"], "startY": ln["startY"],
                        "endX": ln["endX"], "endY": ln["endY"], "width": ln["width"], "locked": False,
                    }
                    created_lines.append({"primitiveId": lid, **ln})
                for v in op["vias"]:
                    vid = next_id("via")
                    rec = {"primitiveId": vid, **v, "viaType": 0, "locked": False}
                    ns["vias"].append(rec)
                    na[("pcb/PCB1.epcb2", "pcb1", "VIA", vid)] = {
                        "netName": v["net"], "centerX": v["x"], "centerY": v["y"],
                        "holeDiameter": v["holeDiameter"], "viaDiameter": v["diameter"], "locked": False,
                    }
                    created_vias.append({"primitiveId": vid, **v})
                state["pending_snap"], state["pending_atoms"] = ns, na
                return {
                    "committed": True, "dryRun": False, "refused": False, "rolledBack": False,
                    "wouldRefuse": False,
                    "drcBefore": {"state": "failed", "totalCount": 2, "complete": True},
                    "drcAfter": {"state": "passed", "totalCount": 0, "complete": True},
                    "introducedViolations": [], "resolvedViolations": [],
                    "createdLines": created_lines, "createdVias": created_vias,
                }

            if action == "pour_pcb_copper":
                intro = (
                    [{"ruleName": "copperThickness1oz", "errorType": "Safe Spacing",
                      "obj1": "pour_bad", "obj2": "p_r1_1", "position": {"x": 160.0, "y": 200.0}}]
                    if state["force_drc_violation"] else []
                )
                drc_rejected = bool(intro)
                must_rb = (op["commit"] is False) or (op["verify_mode"] == "refuse" and drc_rejected)
                if must_rb:
                    return {
                        "committed": False, "dryRun": op["commit"] is False,
                        "refused": op["commit"] is not False and drc_rejected,
                        "rolledBack": True, "wouldRefuse": drc_rejected, "rebuiltFillCount": 4,
                        "drcBefore": {"state": "passed", "totalCount": 0, "complete": True},
                        "drcAfter": {"state": "failed" if drc_rejected else "passed", "totalCount": len(intro), "complete": True},
                        "introducedViolations": intro, "resolvedViolations": [], "pour": None,
                    }
                ns = copy.deepcopy(state["snap"])
                na = copy.deepcopy(state["atoms"])
                pid = next_id("pour")
                ns["pours"].append({
                    "primitiveId": pid, "net": op["net"], "layer": op["layer"],
                    "pourName": op["pour_name"], "pourFillMethod": op["fill_method"],
                    "pourPriority": op["pour_priority"], "preserveSilos": op["preserve_silos"],
                    "lineWidth": op["line_width_mil"], "locked": False, "source": op["polygon_source"],
                })
                ns["poured"].append({"primitiveId": pid, "pourPrimitiveId": pid, "fillCount": 5})
                na[("pcb/PCB1.epcb2", "pcb1", "POUR", pid)] = {
                    "netName": op["net"], "layerId": op["layer"], "name": op["pour_name"], "locked": False,
                }
                na[("pcb/PCB1.epcb2", "pcb1", "POURED", json.dumps(["POURED", pid], separators=(",", ":")))] = {
                    "pourFill": [{"fill": True}],
                }
                state["pending_snap"], state["pending_atoms"] = ns, na
                return {
                    "committed": True, "dryRun": False, "refused": False, "rolledBack": False,
                    "wouldRefuse": False, "rebuiltFillCount": 5,
                    "drcBefore": {"state": "passed", "totalCount": 0, "complete": True},
                    "drcAfter": {"state": "passed", "totalCount": 0, "complete": True},
                    "introducedViolations": [], "resolvedViolations": [],
                    "pour": {"primitiveId": pid, "net": op["net"], "layer": op["layer"],
                             "fillMethod": op["fill_method"], "pourName": op["pour_name"],
                             "pourPriority": op["pour_priority"], "preserveSilos": op["preserve_silos"],
                             "lineWidth": op["line_width_mil"]},
                }

            if action in {"rip_pcb_net", "rollback_routing_state"}:
                ns = copy.deepcopy(state["snap"])
                na = copy.deepcopy(state["atoms"])
                del_l = set(op["delete_line_ids"])
                del_v = set(op["delete_via_ids"])
                del_p = set(op["delete_pour_ids"])
                ns["lines"] = [l for l in ns["lines"] if l["primitiveId"] not in del_l]
                ns["vias"] = [v for v in ns["vias"] if v["primitiveId"] not in del_v]
                ns["pours"] = [p for p in ns["pours"] if p["primitiveId"] not in del_p]
                ns["poured"] = [p for p in ns["poured"] if p["pourPrimitiveId"] not in del_p]
                for lid in del_l:
                    na.pop(("pcb/PCB1.epcb2", "pcb1", "LINE", lid), None)
                for vid in del_v:
                    na.pop(("pcb/PCB1.epcb2", "pcb1", "VIA", vid), None)
                for pid in del_p:
                    na.pop(("pcb/PCB1.epcb2", "pcb1", "POUR", pid), None)
                    na.pop(("pcb/PCB1.epcb2", "pcb1", "POURED", json.dumps(["POURED", pid], separators=(",", ":"))), None)
                restored_lines, restored_vias, restored_pours = [], [], []
                for spec in op.get("restore_lines") or []:
                    lid = next_id("ln")
                    body = {k: v for k, v in spec.items() if k != "item_key"}
                    ns["lines"].append({"primitiveId": lid, **body, "locked": False})
                    na[("pcb/PCB1.epcb2", "pcb1", "LINE", lid)] = {
                        "netName": body["net"], "layerId": body["layer"], "startX": body["startX"], "startY": body["startY"],
                        "endX": body["endX"], "endY": body["endY"], "width": body["width"], "locked": False,
                    }
                    restored_lines.append({"item_key": spec["item_key"], "primitiveId": lid, **body})
                for spec in op.get("restore_vias") or []:
                    vid = next_id("via")
                    body = {k: v for k, v in spec.items() if k != "item_key"}
                    ns["vias"].append({"primitiveId": vid, **body, "viaType": 0, "locked": False})
                    na[("pcb/PCB1.epcb2", "pcb1", "VIA", vid)] = {
                        "netName": body["net"], "centerX": body["x"], "centerY": body["y"],
                        "holeDiameter": body["holeDiameter"], "viaDiameter": body["diameter"], "locked": False,
                    }
                    restored_vias.append({"item_key": spec["item_key"], "primitiveId": vid, **body})
                for spec in op.get("restore_pours") or []:
                    pid = next_id("pour")
                    ns["pours"].append({
                        "primitiveId": pid, "net": spec["net"], "layer": spec["layer"],
                        "pourName": spec["pour_name"], "pourFillMethod": spec["fill_method"],
                        "pourPriority": spec["pour_priority"], "preserveSilos": spec["preserve_silos"],
                        "lineWidth": spec["line_width_mil"], "locked": False, "source": spec["polygon_source"],
                    })
                    ns["poured"].append({"primitiveId": pid, "pourPrimitiveId": pid, "fillCount": 5})
                    na[("pcb/PCB1.epcb2", "pcb1", "POUR", pid)] = {
                        "netName": spec["net"], "layerId": spec["layer"], "name": spec["pour_name"], "locked": False,
                    }
                    na[("pcb/PCB1.epcb2", "pcb1", "POURED", json.dumps(["POURED", pid], separators=(",", ":")))] = {
                        "pourFill": [{"fill": True}],
                    }
                    restored_pours.append({"item_key": spec["item_key"], "primitiveId": pid, "net": spec["net"], "layer": spec["layer"]})
                state["pending_snap"], state["pending_atoms"] = ns, na
                return {
                    "deletedLineIds": sorted(del_l), "deletedViaIds": sorted(del_v), "deletedPourIds": sorted(del_p),
                    "restoredLines": restored_lines, "restoredVias": restored_vias, "restoredPours": restored_pours,
                }
            raise AssertionError(f"Unexpected action {action}")

        async def persist(self, _target):
            if state["pending_snap"] is not None:
                state["snap"] = state["pending_snap"]
                state["atoms"] = state["pending_atoms"]
                state["pending_snap"] = state["pending_atoms"] = None
            return {"saved": True, "reloaded": True}

    sessions = SimpleNamespace(
        settings=Settings(mode=mode),
        target=lambda bid: target if bid == "b1" else (_ for _ in ()).throw(EdaError("TARGET_MISMATCH", "bad binding")),
        native=FakeNative(),
        read=lambda bid, op, params=None: asyncio.sleep(0, result={"snapshot": copy.deepcopy(state["snap"]),
                                                                   "revision": pcb_snapshot_digest(state["snap"])}),
    )
    manager = ChangeManager(sessions, clock=lambda: state["now"], ttl=ttl)

    async def fake_capture(bid):
        assert bid == "b1"
        live = pcb_snapshot_digest(state["snap"])
        disk = digest({str(k): v for k, v in state["atoms"].items()})
        return {
            "snapshot": copy.deepcopy(state["snap"]),
            "atoms": copy.deepcopy(state["atoms"]),
            "files": [],
            "live_revision": live,
            "revision": digest({"live": live, "disk": disk}),
        }

    manager._capture = fake_capture
    return manager, state


def test_transaction_route_pour_rip_rollback_and_preexisting_protection():
    pre_line = {
        "primitiveId": "pre_ln_1", "net": "OTHER_NET", "layer": 1,
        "startX": 160.0, "startY": 200.0, "endX": 160.0, "endY": 500.0,
        "width": 10.0, "locked": False,
    }
    pre_same_net_stub = {
        "primitiveId": "pre_sig_a_stub", "net": "SIG_A", "layer": 1,
        "startX": 200.0, "startY": 200.0, "endX": 200.0, "endY": 215.0,
        "width": 10.0, "locked": False,
    }
    manager, state = routing_harness(preexisting_lines=[pre_line, pre_same_net_stub])

    async def run():
        # 0. Pre-routing history shows 2 protected pre-existing lines
        h0 = await manager.get_routing_history("b1")
        assert h0["initialized"] is False
        assert h0["protected_preexisting"]["line_count"] == 2

        # 1. Refusal to rip pre-existing copper on OTHER_NET or SIG_A before any session route
        with pytest.raises(EdaError) as rip_pre:
            await manager.preview("b1", ChangeOperation(action="rip_pcb_net", net="OTHER_NET"))
        assert rip_pre.value.code == "UNSUPPORTED_CAPABILITY"
        assert "protected" in str(rip_pre.value).lower()

        # 2. Dry-run (commit=False) route_pcb_net leaves canvas clean and no fence
        dry_prev = await manager.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A", commit=False))
        dry_req = ApplyRequest(preview_id=dry_prev["preview_id"], target_digest=dry_prev["target_digest"],
                               base_revision=dry_prev["base_revision"], confirm=True)
        dry_res = await manager.apply("b1", dry_req)
        assert dry_res["ok"] is True and dry_res["dry_run"] is True and dry_res["rolled_back"] is True
        assert len(state["snap"]["lines"]) == 2  # untouched

        # 3. Full committed route_pcb_net -> save_and_verify -> rt-0001
        p1 = await manager.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A"))
        r1 = ApplyRequest(preview_id=p1["preview_id"], target_digest=p1["target_digest"],
                          base_revision=p1["base_revision"], confirm=True)
        a1 = await manager.apply("b1", r1)
        assert a1["execution_status"] == "executed"
        s1 = await manager.save("b1", r1)
        assert s1["persistence_status"] == "verified"
        assert s1["routing_state_id"] == "rt-0001"
        routed_ids = set(s1["routed_pcb_net"]["created_line_ids"])
        assert len(routed_ids) >= 1
        assert {"pre_ln_1", "pre_sig_a_stub"}.issubset({l["primitiveId"] for l in state["snap"]["lines"]})

        # 4. Full committed pour_pcb_copper -> save_and_verify -> rt-0002
        p2 = await manager.preview("b1", ChangeOperation(action="pour_pcb_copper", net="SIG_A", layer="top", inset_mm=0.5))
        r2 = ApplyRequest(preview_id=p2["preview_id"], target_digest=p2["target_digest"],
                          base_revision=p2["base_revision"], confirm=True)
        await manager.apply("b1", r2)
        s2 = await manager.save("b1", r2)
        assert s2["persistence_status"] == "verified"
        assert s2["routing_state_id"] == "rt-0002"
        pour_id = s2["poured_pcb_copper"]["pour_id"]
        assert any(p["primitiveId"] == pour_id for p in state["snap"]["pours"])

        # 5. Rip SIG_A -> MUST delete ONLY session-created SIG_A lines & pour, NEVER pre_sig_a_stub or pre_ln_1!
        p3 = await manager.preview("b1", ChangeOperation(action="rip_pcb_net", net="SIG_A"))
        assert set(p3["expected_difference"]["delete_line_ids"]) == routed_ids
        assert p3["expected_difference"]["delete_pour_ids"] == [pour_id]
        assert "pre_sig_a_stub" not in p3["expected_difference"]["delete_line_ids"]
        r3 = ApplyRequest(preview_id=p3["preview_id"], target_digest=p3["target_digest"],
                          base_revision=p3["base_revision"], confirm=True)
        await manager.apply("b1", r3)
        s3 = await manager.save("b1", r3)
        assert s3["persistence_status"] == "verified"
        assert s3["routing_state_id"] == "rt-0003"
        assert {l["primitiveId"] for l in state["snap"]["lines"]} == {"pre_ln_1", "pre_sig_a_stub"}
        assert state["snap"]["pours"] == []

        # 6. Branch rollback from rt-0003 -> rt-0001 restores ONLY the routed lines (not the pour), creates rt-0004!
        p4 = await manager.preview("b1", ChangeOperation(action="rollback_routing_state", state_id="rt-0001"))
        assert p4["expected_difference"]["restore_line_count"] == len(routed_ids)
        assert p4["expected_difference"]["restore_pour_count"] == 0
        r4 = ApplyRequest(preview_id=p4["preview_id"], target_digest=p4["target_digest"],
                          base_revision=p4["base_revision"], confirm=True)
        await manager.apply("b1", r4)
        s4 = await manager.save("b1", r4)
        assert s4["persistence_status"] == "verified"
        assert s4["routing_state_id"] == "rt-0004"
        assert len(state["snap"]["lines"]) == 2 + len(routed_ids)
        assert {"pre_ln_1", "pre_sig_a_stub"}.issubset({l["primitiveId"] for l in state["snap"]["lines"]})

        # 7. Rollback from rt-0004 -> rt-0000 deletes restored session copper, leaves pre-existing copper intact -> rt-0005
        p5 = await manager.preview("b1", ChangeOperation(action="rollback_routing_state", state_id="rt-0000"))
        r5 = ApplyRequest(preview_id=p5["preview_id"], target_digest=p5["target_digest"],
                          base_revision=p5["base_revision"], confirm=True)
        await manager.apply("b1", r5)
        s5 = await manager.save("b1", r5)
        assert s5["routing_state_id"] == "rt-0005"
        assert {l["primitiveId"] for l in state["snap"]["lines"]} == {"pre_ln_1", "pre_sig_a_stub"}

        # 8. Immutable append-only history has all 6 states rt-0000..rt-0005
        hist = await manager.get_routing_history("b1")
        assert hist["initialized"] is True
        assert hist["current_state_id"] == "rt-0005"
        assert [st["state_id"] for st in hist["states"]] == ["rt-0000", "rt-0001", "rt-0002", "rt-0003", "rt-0004", "rt-0005"]
        assert hist["states"][4]["parent_state_id"] == "rt-0001"

    asyncio.run(run())


def test_drc_refuse_auto_rollback_and_security_fences():
    # 1. DRC refuse rollback on route_pcb_net & pour_pcb_copper
    manager, state = routing_harness(force_drc_violation=True)

    async def run_refuse():
        p = await manager.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A", verify_mode="refuse"))
        req = ApplyRequest(preview_id=p["preview_id"], target_digest=p["target_digest"],
                           base_revision=p["base_revision"], confirm=True)
        with pytest.raises(EdaError) as exc:
            await manager.apply("b1", req)
        assert exc.value.code == "DRC_REFUSED"
        res = exc.value.result()
        assert res["rolled_back"] is True
        assert res["stuck_report"]["reason_code"] == "drc_violation"
        assert res["stuck_report"]["blocker_nets"] == ["OTHER_NET"]
        assert state["snap"]["lines"] == []  # zero dirty copper!

        # Because rollback succeeded cleanly, no fence blocks a subsequent preview/pour!
        pp = await manager.preview("b1", ChangeOperation(action="pour_pcb_copper", net="SIG_A", layer="top"))
        preq = ApplyRequest(preview_id=pp["preview_id"], target_digest=pp["target_digest"],
                            base_revision=pp["base_revision"], confirm=True)
        with pytest.raises(EdaError) as pexc:
            await manager.apply("b1", preq)
        assert pexc.value.code == "DRC_REFUSED"
        assert pexc.value.result()["rolled_back"] is True
        assert state["snap"]["pours"] == []

    asyncio.run(run_refuse())

    # 2. Read-only mode, expiry, drift, and timeout OUTCOME_UNKNOWN fence
    ro_mgr, _ = routing_harness(mode="read_only")
    async def run_guards():
        p = await ro_mgr.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A"))
        req = ApplyRequest(preview_id=p["preview_id"], target_digest=p["target_digest"],
                           base_revision=p["base_revision"], confirm=True)
        with pytest.raises(EdaError) as e_ro:
            await ro_mgr.apply("b1", req)
        assert e_ro.value.code == "READ_ONLY_MODE"

    asyncio.run(run_guards())

    # Stale preview + drift + timeout fence
    to_mgr, to_state = routing_harness(timeout_mutate=True, ttl=10)
    async def run_timeout_and_expiry():
        p_exp = await to_mgr.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A"))
        to_state["now"] += 20.0
        with pytest.raises(EdaError) as e_exp:
            await to_mgr.apply("b1", ApplyRequest(preview_id=p_exp["preview_id"], target_digest=p_exp["target_digest"],
                                                  base_revision=p_exp["base_revision"], confirm=True))
        assert e_exp.value.code == "STALE_PREVIEW"

        p_to = await to_mgr.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A"))
        with pytest.raises(EdaError) as e_to:
            await to_mgr.apply("b1", ApplyRequest(preview_id=p_to["preview_id"], target_digest=p_to["target_digest"],
                                                  base_revision=p_to["base_revision"], confirm=True))
        assert e_to.value.code == "OUTCOME_UNKNOWN"
        # Subsequent preview is fenced server-wide!
        with pytest.raises(EdaError) as e_fence:
            await to_mgr.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A"))
        assert e_fence.value.code == "OUTCOME_UNKNOWN"

    asyncio.run(run_timeout_and_expiry())


def test_routing_operation_strict_validation():
    # Irrelevant fields for action rejected
    manager, _ = routing_harness()
    async def run_bad_fields():
        with pytest.raises(EdaError) as exc:
            await manager.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A", inset_mm=0.5))
        assert exc.value.code == "INVALID_ARGUMENT"
        with pytest.raises(EdaError) as exc2:
            await manager.preview("b1", ChangeOperation(action="rip_pcb_net", net="SIG_A", state_id="rt-0000"))
        assert exc2.value.code == "INVALID_ARGUMENT"
    asyncio.run(run_bad_fields())

    # Strict bools & numeric bounds in RoutingAdvice / ChangeOperation
    with pytest.raises(ValidationError):
        RoutingAdvice(work_budget=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        RoutingAdvice(allow_45_degree="true")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ChangeOperation(action="route_pcb_net", net="SIG_A", commit="false")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ChangeOperation(action="route_pcb_net", net="SIG_A", unknown_js="alert(1)")  # type: ignore[call-arg]


def test_router_board_margin_guard_and_revision_drift_and_locked_rip():
    # Board outline margin guard: pad near bottom edge (y=20 mil), margin 1.5 mm (~59 mil) forces upward detour
    snap_edge = _board_snapshot(r2_x=400.0, r2_y=200.0)
    res_margin = plan_pcb_route(snap_edge, net="SIG_A", advice={"board_margin_mm": 0.5, "clearance_mm": 0.2})
    assert res_margin["ok"] is True
    for ln in res_margin["lines"]:
        assert ln["startY"] >= 20.0 and ln["endY"] >= 20.0
        assert ln["startX"] <= 980.0 and ln["endX"] <= 980.0

    # Revision drift between preview and apply, plus missing confirm=true & locked session track rip refusal
    manager, state = routing_harness()

    async def run_edge_guards():
        # Preview stuck via ChangeManager raises EdaError(ROUTING_STUCK) carrying stuck_report
        state["snap"]["lines"].append({
            "primitiveId": "w_top", "net": "WALL_X", "layer": 1,
            "startX": 300.0, "startY": 5.0, "endX": 300.0, "endY": 795.0, "width": 20.0, "locked": False,
        })
        with pytest.raises(EdaError) as stuck_exc:
            await manager.preview("b1", ChangeOperation(
                action="route_pcb_net", net="SIG_A", advice={"allowed_layers": ["top"], "work_budget": 8000}))
        assert stuck_exc.value.code == "ROUTING_STUCK"
        assert stuck_exc.value.result()["stuck_report"]["reason_code"] == "layer_limit"
        assert "WALL_X" in stuck_exc.value.result()["stuck_report"]["blocker_nets"]
        state["snap"]["lines"].clear()

        # Revision drift after preview -> SOURCE_CHANGED
        p = await manager.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A"))
        state["snap"]["nets"].append({"net": "DRIFT_NET", "length": 0.0})
        with pytest.raises(EdaError) as drift_exc:
            await manager.apply("b1", ApplyRequest(
                preview_id=p["preview_id"], target_digest=p["target_digest"],
                base_revision=p["base_revision"], confirm=True))
        assert drift_exc.value.code == "SOURCE_CHANGED"

        # Route cleanly, then lock the created line -> rip_pcb_net refuses to delete locked line!
        p2 = await manager.preview("b1", ChangeOperation(action="route_pcb_net", net="SIG_A"))
        r2 = ApplyRequest(preview_id=p2["preview_id"], target_digest=p2["target_digest"],
                          base_revision=p2["base_revision"], confirm=True)
        await manager.apply("b1", r2)
        s2 = await manager.save("b1", r2)
        created_id = s2["routed_pcb_net"]["created_line_ids"][0]
        for ln in state["snap"]["lines"]:
            if ln["primitiveId"] == created_id:
                ln["locked"] = True
        with pytest.raises(EdaError) as lock_exc:
            await manager.preview("b1", ChangeOperation(action="rip_pcb_net", net="SIG_A"))
        assert lock_exc.value.code == "UNSUPPORTED_CAPABILITY"
        assert "locked" in str(lock_exc.value).lower()

    asyncio.run(run_edge_guards())

