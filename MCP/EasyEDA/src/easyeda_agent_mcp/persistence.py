"""Controlled two-phase write policy and fail-closed persistence verification.

No arbitrary operation/template enters this module. Four measured 4.1.128
schematic actions are supported behind explicit controlled_write + confirm=true:
set_component_properties, move_component, place_component, and connect_pins.
"""
from __future__ import annotations

import asyncio
import copy
from decimal import Decimal
import hashlib
import json
import math
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal
from pydantic import Field, StrictBool, field_validator
from .models import EdaError, StrictModel, Target
from .operations import guard
from .pcb import (board_outline_summary, compare_schematic_pcb_parity, extract_outline_geometry,
                  parse_schematic_netlist_components, point_in_closed_polygons)
from .project import manifest, project_path
from .routing import (PcbPadRef, RoutingAdvice, RoutingHistory, build_drc_stuck_report,
                      plan_pcb_pour, plan_pcb_route)
from .eprj3.records import read_records, _pairs, check_depth
from .transports.native128 import (digest, format_decimal, mil_to_mm_decimal, mm_to_mil_decimal,
                                   normalize_netlist, normalize_pcb_angle, normalize_pcb_layer,
                                   placement_eligibility, transform_pcb_pad, transform_pin)

RESERVED = {"Symbol", "SymbolName", "Symbols", "Device", "DeviceName", "Devices", "Footprint",
            "FootprintName", "Footprints", "Unique ID", "Designator", "Reuse Block", "Group ID", "Channel ID", "Multi-Part Group"}
DESIGNATOR_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,63}$")
NET_NAME_RE = re.compile(r"^[A-Za-z0-9_+\-][A-Za-z0-9_+\-./:#]{0,127}$")
SIDE_VECTORS = {"left": (-1.0, 0.0), "right": (1.0, 0.0), "top": (0.0, 1.0), "bottom": (0.0, -1.0)}
ALLOWED_ACTION_FIELDS = {
    "set_component_properties": {"action", "component_id", "properties"},
    "move_component": {"action", "component_id", "x", "y"},
    "place_component": {"action", "library_uuid", "device_uuid", "x", "y", "rotation", "mirror", "designator", "properties"},
    "connect_pins": {"action", "from_pin", "to_pin", "net", "strategy", "waypoints"},
    "move_pcb_component": {"action", "component_id", "x", "y", "unit", "rotation", "layer"},
    "sync_schematic_to_pcb": {"action"},
    "route_pcb_net": {"action", "net", "from_pad", "to_pad", "advice", "verify_mode", "commit"},
    "pour_pcb_copper": {"action", "net", "layer", "inset_mm", "polygon_mm", "fill_method",
                        "preserve_silos", "pour_name", "pour_priority", "line_width_mm", "verify_mode", "commit"},
    "rip_pcb_net": {"action", "net", "include_pours"},
    "rollback_routing_state": {"action", "state_id"},
}


class PinRef(StrictModel):
    component_id: str = Field(min_length=1, max_length=512)
    pin: str = Field(min_length=1, max_length=128)
    unit: str | None = Field(default=None, min_length=1, max_length=128)
    page: str | None = Field(default=None, min_length=1, max_length=512)


class ChangeOperation(StrictModel):
    action: Literal["set_component_properties", "move_component", "place_component",
                    "connect_pins", "move_pcb_component", "sync_schematic_to_pcb",
                    "route_pcb_net", "pour_pcb_copper", "rip_pcb_net", "rollback_routing_state"]
    component_id: str | None = Field(default=None, min_length=1, max_length=512)
    properties: dict[str, str] | None = None
    x: float | None = Field(default=None, strict=True)
    y: float | None = Field(default=None, strict=True)
    unit: Literal["mil", "mm"] | None = None
    layer: Literal[1, 2, "top", "bottom"] | None = None
    library_uuid: str | None = Field(default=None, min_length=1, max_length=512)
    device_uuid: str | None = Field(default=None, min_length=1, max_length=512)
    rotation: float | None = Field(default=None, strict=True)
    mirror: StrictBool | None = None
    designator: str | None = Field(default=None, min_length=1, max_length=64)
    from_pin: PinRef | None = None
    to_pin: PinRef | None = None
    net: str | None = Field(default=None, min_length=1, max_length=128)
    strategy: Literal["auto", "wire", "net_label"] | None = None
    waypoints: list[tuple[float, float]] | None = None
    from_pad: PcbPadRef | None = None
    to_pad: PcbPadRef | None = None
    advice: RoutingAdvice | None = None
    verify_mode: Literal["refuse", "report"] | None = None
    commit: StrictBool | None = None
    inset_mm: float | None = Field(default=None, strict=True)
    polygon_mm: list[tuple[float, float]] | None = None
    fill_method: Literal["solid", "45grid", "90grid"] | None = None
    preserve_silos: StrictBool | None = None
    pour_name: str | None = Field(default=None, min_length=1, max_length=64)
    pour_priority: int | None = Field(default=None, strict=True)
    line_width_mm: float | None = Field(default=None, strict=True)
    include_pours: StrictBool | None = None
    state_id: str | None = Field(default=None, min_length=1, max_length=64)

    @field_validator("rotation", mode="before")
    @classmethod
    def strict_rotation(cls, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError("Rotation must be a finite number in degrees")
        return value

    @field_validator("inset_mm", "line_width_mm", mode="before")
    @classmethod
    def strict_positive_mm(cls, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
            raise ValueError("Millimeter dimension must be a finite positive number")
        return float(value)

    @field_validator("pour_priority", mode="before")
    @classmethod
    def strict_pour_priority(cls, value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or not (0 <= value <= 100):
            raise ValueError("pour_priority must be an integer in [0, 100]")
        return value

    @field_validator("polygon_mm", mode="before")
    @classmethod
    def strict_polygon_mm(cls, value):
        if value is None:
            return None
        if not isinstance(value, list) or not (3 <= len(value) <= 128):
            raise ValueError("polygon_mm must contain between 3 and 128 [x_mm, y_mm] vertices")
        checked = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("Each polygon_mm vertex must be a [x_mm, y_mm] pair")
            px, py = item
            if (isinstance(px, bool) or isinstance(py, bool)
                    or not isinstance(px, (int, float)) or not isinstance(py, (int, float))
                    or not math.isfinite(px) or not math.isfinite(py)
                    or abs(px) > 10_000 or abs(py) > 10_000):
                raise ValueError("polygon_mm coordinates must be bounded finite numbers")
            checked.append((float(px), float(py)))
        return checked

    @field_validator("layer", mode="before")
    @classmethod
    def strict_layer(cls, value):
        if isinstance(value, bool):
            raise ValueError("Layer must be 1, 2, 'top', or 'bottom'")
        return value

    @field_validator("waypoints", mode="before")
    @classmethod
    def strict_waypoints(cls, value):
        if value is None:
            return value
        if not isinstance(value, list) or len(value) > 16:
            raise ValueError("Waypoints must be a list of at most 16 coordinate pairs")
        checked = []
        for item in value:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise ValueError("Each waypoint must be a [x, y] pair")
            px, py = item
            if (isinstance(px, bool) or isinstance(py, bool)
                    or not isinstance(px, (int, float)) or not isinstance(py, (int, float))
                    or not math.isfinite(px) or not math.isfinite(py)
                    or abs(px) > 1_000_000 or abs(py) > 1_000_000):
                raise ValueError("Waypoint coordinates must be bounded finite numbers")
            checked.append((float(px), float(py)))
        return checked


class ChangePreview(StrictModel):
    preview_id: str
    target: Target
    target_digest: str
    base_revision: str
    operations_hash: str
    expires_at: str


class ApplyRequest(StrictModel):
    preview_id: str = Field(min_length=1, max_length=128)
    target_digest: str = Field(min_length=1, max_length=512)
    base_revision: str = Field(min_length=1, max_length=512)
    confirm: Literal[True]

    @field_validator("confirm", mode="before")
    @classmethod
    def exact_confirmation(cls, value):
        if value is not True:
            raise ValueError("Explicit boolean true is required")
        return value


class PersistenceState(StrictModel):
    execution_status: str = "not_started"
    verification_status: str = "unavailable"
    persistence_status: str = "unavailable"
    engineering_check_status: str = "unavailable"
    stages: list[str] = Field(default_factory=lambda: ["save", "disk_barrier", "canvas_barrier", "reload", "fresh_readback"])


@dataclass
class Plan:
    preview: ChangePreview
    operation: dict
    baseline: dict
    deadline: float
    state: str = "previewed"
    applied_snapshot: dict | None = None
    meta: dict = field(default_factory=dict)
    meta_hash: str = ""
    applied_result: dict | None = None


def _close(a: float, b: float) -> bool:
    return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=1e-6)


def _pt_close(p: tuple[float, float], q: tuple[float, float]) -> bool:
    return _close(p[0], q[0]) and _close(p[1], q[1])


def _point_on_orth_segment(pt: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> bool:
    px, py = pt
    ax, ay = a
    bx, by = b
    if _close(ax, bx):
        return _close(px, ax) and min(ay, by) - 1e-6 <= py <= max(ay, by) + 1e-6
    if _close(ay, by):
        return _close(py, ay) and min(ax, bx) - 1e-6 <= px <= max(ax, bx) + 1e-6
    return False


def _segments_overlap_collinear(a1: tuple[float, float], a2: tuple[float, float],
                                b1: tuple[float, float], b2: tuple[float, float]) -> bool:
    if _close(a1[0], a2[0]) and _close(b1[0], b2[0]) and _close(a1[0], b1[0]):
        lo = max(min(a1[1], a2[1]), min(b1[1], b2[1]))
        hi = min(max(a1[1], a2[1]), max(b1[1], b2[1]))
        return hi - lo > 1e-6
    if _close(a1[1], a2[1]) and _close(b1[1], b2[1]) and _close(a1[1], b1[1]):
        lo = max(min(a1[0], a2[0]), min(b1[0], b2[0]))
        hi = min(max(a1[0], a2[0]), max(b1[0], b2[0]))
        return hi - lo > 1e-6
    return False


def _simplify_orthogonal(points: list[tuple[float, float]]) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    for pt in points:
        if not cleaned or not _pt_close(cleaned[-1], pt):
            cleaned.append((float(pt[0]), float(pt[1])))
    if len(cleaned) < 2:
        raise EdaError("INVALID_ARGUMENT", "Wire route must contain at least two distinct endpoints")
    for a, b in zip(cleaned, cleaned[1:]):
        horizontal = _close(a[1], b[1])
        vertical = _close(a[0], b[0])
        if horizontal == vertical:
            raise EdaError("INVALID_ARGUMENT", "Wire segments must be strictly horizontal or vertical")
    out = [cleaned[0]]
    for idx in range(1, len(cleaned) - 1):
        prev, cur, nxt = out[-1], cleaned[idx], cleaned[idx + 1]
        same_x = _close(prev[0], cur[0]) and _close(cur[0], nxt[0])
        same_y = _close(prev[1], cur[1]) and _close(cur[1], nxt[1])
        if same_x or same_y:
            # Reject fold-back (reversing onto the previous segment).
            if same_x and (cur[1] - prev[1]) * (nxt[1] - cur[1]) < 0:
                raise EdaError("INVALID_ARGUMENT", "Wire route folds back onto itself")
            if same_y and (cur[0] - prev[0]) * (nxt[0] - cur[0]) < 0:
                raise EdaError("INVALID_ARGUMENT", "Wire route folds back onto itself")
            continue
        out.append(cur)
    out.append(cleaned[-1])
    if len(out) < 2 or _pt_close(out[0], out[-1]):
        raise EdaError("INVALID_ARGUMENT", "Wire route degenerated to zero length")
    return out


def _route_collision_reason(points: list[tuple[float, float]], other_pins: list[tuple[float, float]],
                            existing_segments: list[tuple[tuple[float, float], tuple[float, float]]],
                            allowed_endpoints: list[tuple[float, float]]) -> str | None:
    segments = list(zip(points, points[1:]))
    for i, (a, b) in enumerate(segments):
        for pin in other_pins:
            if _point_on_orth_segment(pin, a, b):
                return "Route passes through another component pin"
        for ea, eb in existing_segments:
            if _segments_overlap_collinear(a, b, ea, eb):
                return "Route overlaps an existing wire segment"
        for j in range(i + 1, len(segments)):
            c, d = segments[j]
            if _segments_overlap_collinear(a, b, c, d):
                return "Route overlaps itself"
    for vertex in points:
        if any(_pt_close(vertex, allowed) for allowed in allowed_endpoints):
            continue
        for ea, eb in existing_segments:
            if _point_on_orth_segment(vertex, ea, eb):
                return "Route vertex touches an existing wire"
    return None


def _side_offset(pin: dict, distance: float) -> tuple[float, float] | None:
    vec = SIDE_VECTORS.get(pin.get("side"))
    if vec is None:
        return None
    return float(pin["x"]) + vec[0] * distance, float(pin["y"]) + vec[1] * distance


def _plan_orthogonal_wire(pin_a: dict, pin_b: dict, other_pins: list[tuple[float, float]],
                          existing_segments: list[tuple[tuple[float, float], tuple[float, float]]],
                          waypoints: list[tuple[float, float]] | None = None) -> list[list[float]] | None:
    p1 = (float(pin_a["x"]), float(pin_a["y"]))
    p2 = (float(pin_b["x"]), float(pin_b["y"]))
    allowed = [p1, p2]
    if waypoints is not None:
        route = _simplify_orthogonal([p1, *waypoints, p2])
        reason = _route_collision_reason(route, other_pins, existing_segments, allowed)
        if reason:
            raise EdaError("UNSUPPORTED_CAPABILITY", f"Explicit wire waypoints are unsafe: {reason}")
        return [[pt[0], pt[1]] for pt in route]

    candidates: list[list[tuple[float, float]]] = []
    if _close(p1[0], p2[0]) or _close(p1[1], p2[1]):
        candidates.append([p1, p2])
    candidates.append([p1, (p2[0], p1[1]), p2])
    candidates.append([p1, (p1[0], p2[1]), p2])
    mid_x = round((p1[0] + p2[0]) / 2.0, 4)
    mid_y = round((p1[1] + p2[1]) / 2.0, 4)
    candidates.extend([
        [p1, (mid_x, p1[1]), (mid_x, p2[1]), p2],
        [p1, (p1[0], mid_y), (p2[0], mid_y), p2],
    ])
    for d in (20.0, 40.0, 60.0):
        s1 = _side_offset(pin_a, d)
        s2 = _side_offset(pin_b, d)
        if s1 and s2:
            candidates.extend([
                [p1, s1, (s2[0], s1[1]), s2, p2],
                [p1, s1, (s1[0], s2[1]), s2, p2],
            ])
        for offset in (d, -d):
            y_bar = (max(p1[1], p2[1]) + offset) if offset > 0 else (min(p1[1], p2[1]) + offset)
            x_bar = (max(p1[0], p2[0]) + offset) if offset > 0 else (min(p1[0], p2[0]) + offset)
            candidates.append([p1, (p1[0], y_bar), (p2[0], y_bar), p2])
            candidates.append([p1, (x_bar, p1[1]), (x_bar, p2[1]), p2])
    for raw in candidates:
        try:
            route = _simplify_orthogonal(raw)
        except EdaError:
            continue
        if _route_collision_reason(route, other_pins, existing_segments, allowed) is None:
            return [[pt[0], pt[1]] for pt in route]
    return None


def _plan_stub_wire(pin: dict, other_pins: list[tuple[float, float]],
                    existing_segments: list[tuple[tuple[float, float], tuple[float, float]]]) -> list[list[float]] | None:
    p = (float(pin["x"]), float(pin["y"]))
    for dist in (20.0, 30.0, 10.0):
        end = _side_offset(pin, dist)
        if end is None:
            return None
        route = [p, end]
        if _route_collision_reason(route, other_pins, existing_segments, [p]) is None:
            return [[p[0], p[1]], [end[0], end[1]]]
    return None


def _validate_business_properties(props: dict[str, str] | None, *, required: bool) -> None:
    if props is None:
        if required:
            raise EdaError("INVALID_ARGUMENT", "Provide 1-50 bounded business properties; reserved bindings/designator are immutable")
        return
    if (not props or len(props) > 50
            or any(not k or len(k) > 100 or len(v) > 4000 or k.startswith("@") or k in RESERVED
                   or k in {"__proto__", "constructor", "prototype"} for k, v in props.items())):
        raise EdaError("INVALID_ARGUMENT", "Provide 1-50 bounded business properties; reserved bindings/designator are immutable")


def _stable_snapshot(snapshot: dict) -> dict:
    value = copy.deepcopy(snapshot)
    value["netlist"] = json.loads(value["netlist"])
    value["components"].sort(key=lambda c: c["primitiveId"])
    for component in value["components"]:
        component["pins"].sort(key=lambda p: p["pinId"])
        for key in ("@Update Date", "@Update Time"):
            component["properties"].pop(key, None)
    return value


def _expected_snapshot(snapshot: dict, operation: dict) -> dict:
    value = _stable_snapshot(snapshot)
    c = next(c for c in value["components"] if c["primitiveId"] == operation["component_id"])
    if operation["action"] == "move_component":
        dx, dy = operation["x"] - c["x"], operation["y"] - c["y"]
        c.update(x=operation["x"], y=operation["y"])
        for pin in c["pins"]:
            pin.update(x=pin["x"] + dx, y=pin["y"] + dy)
    else:
        c["properties"].update(operation["properties"])
        unique = c["properties"].get("Unique ID")
        if unique:
            value["netlist"]["components"][unique]["props"].update(operation["properties"])
    return value


def _pcb_approx_equal(a, b, tol: float = 1e-3) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return math.isclose(float(a), float(b), rel_tol=0.0, abs_tol=tol)
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_pcb_approx_equal(a[k], b[k], tol) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_pcb_approx_equal(x, y, tol) for x, y in zip(a, b))
    return a == b


def _canonical_pcb_components_without_connected(components: list[dict] | None) -> list[dict]:
    """Compare PCB component & pad identity/pose/net strictly while ignoring dynamic connectedPrimitives."""
    out = []
    for comp in components or []:
        c = {k: v for k, v in comp.items() if k != "pins"}
        des = c.get("designator") or ""
        if des and c.get("uniqueId") == f"UNIQUE{des}":
            c["uniqueId"] = ""
        c["pins"] = [{k: v for k, v in p.items() if k != "connectedPrimitives"} for p in (comp.get("pins") or [])]
        out.append(c)
    return out


def _verify_pcb_snapshot(before_raw: dict, after_raw: dict, plan: Plan) -> dict:
    op = plan.operation
    action = op["action"]
    target = plan.preview.target

    if action == "move_pcb_component":
        cid = op["component_id"]
        before_by_id = {c["primitiveId"]: c for c in before_raw.get("components") or []}
        after_by_id = {c["primitiveId"]: c for c in after_raw.get("components") or []}
        if set(after_by_id) != set(before_by_id) or cid not in after_by_id:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB component inventory changed unexpectedly during move_pcb_component")
        for other_id, old_comp in before_by_id.items():
            if other_id == cid:
                continue
            if not _pcb_approx_equal(after_by_id[other_id], old_comp):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned change to non-target PCB component detected")
        for field_name in ("freePads", "lines", "arcs", "vias", "outlines", "nets"):
            if not _pcb_approx_equal(after_raw.get(field_name), before_raw.get(field_name)):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned PCB {field_name} change detected during move_pcb_component")
        moved = after_by_id[cid]
        tx, ty = float(plan.meta["target_x_mil"]), float(plan.meta["target_y_mil"])
        trot, tlayer = float(plan.meta["target_rotation"]), int(plan.meta["target_layer"])
        if (not math.isclose(float(moved["x"]), tx, abs_tol=1e-2)
                or not math.isclose(float(moved["y"]), ty, abs_tol=1e-2)
                or not math.isclose(normalize_pcb_angle(moved.get("rotation", 0)), trot, abs_tol=1e-2)
                or int(moved.get("layer", 0)) != tlayer):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB component pose does not match planned move_pcb_component")
        exp_pads = {p["primitiveId"]: p for p in plan.meta["expected_pads"]}
        act_pads = {p["primitiveId"]: p for p in moved.get("pins") or []}
        if set(act_pads) != set(exp_pads):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB component pad set changed unexpectedly")
        for pid, exp in exp_pads.items():
            act = act_pads[pid]
            if (act.get("padNumber") != exp["padNumber"] or act.get("net") != exp["net"]
                    or int(act.get("layer", 0)) != int(exp["layer"])
                    or not math.isclose(float(act["x"]), float(exp["x"]), abs_tol=0.3)
                    or not math.isclose(float(act["y"]), float(exp["y"]), abs_tol=0.3)):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB component pad coordinates/layer/net do not match plan")
        return {"moved_pcb_component": {
            "primitive_id": cid, "designator": moved.get("designator", ""),
            "x_mil": moved["x"], "y_mil": moved["y"],
            "x_mm": format_decimal(mil_to_mm_decimal(moved["x"]), 4),
            "y_mm": format_decimal(mil_to_mm_decimal(moved["y"]), 4),
            "rotation": moved.get("rotation", 0), "layer": moved.get("layer"),
            "pad_count": len(act_pads),
        }}

    if action == "sync_schematic_to_pcb":
        parity_after = compare_schematic_pcb_parity(
            plan.meta["schematic_netlist_raw"], after_raw, project_id=target.project_id
        )
        if parity_after["status"] != "matched":
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB after sync_schematic_to_pcb does not match authoritative schematic netlist")
        after_by_uid = {c.get("uniqueId"): c for c in after_raw.get("components") or [] if c.get("uniqueId")}
        for uid, prev in (plan.meta.get("preserved_components") or {}).items():
            act = after_by_uid.get(uid)
            if (not act or act.get("primitiveId") != prev["primitiveId"]
                    or not math.isclose(float(act["x"]), float(prev["x"]), abs_tol=1e-2)
                    or not math.isclose(float(act["y"]), float(prev["y"]), abs_tol=1e-2)
                    or not math.isclose(normalize_pcb_angle(act.get("rotation", 0)), float(prev["rotation"]), abs_tol=1e-2)
                    or int(act.get("layer", 0)) != int(prev["layer"])):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Existing matched PCB component pose changed unexpectedly during sync")
        for field_name in ("lines", "arcs", "vias", "outlines"):
            if not _pcb_approx_equal(after_raw.get(field_name), before_raw.get(field_name)):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Existing PCB {field_name} changed unexpectedly during sync")
        return {"sync_verified": {
            "authoritative_schematic_source": "eda.sch_Netlist",
            "parity_status": parity_after["status"],
            "summary": parity_after["summary"],
            "preserved_existing_component_count": len(plan.meta.get("preserved_components") or {}),
        }}

    if action == "route_pcb_net":
        applied = plan.applied_result or {}
        created_lines = applied.get("createdLines") or []
        created_vias = applied.get("createdVias") or []
        if not _pcb_approx_equal(
            _canonical_pcb_components_without_connected(after_raw.get("components")),
            _canonical_pcb_components_without_connected(before_raw.get("components")),
        ):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned PCB component/pad change detected during route_pcb_net")
        for field_name in ("freePads", "arcs", "outlines", "pours"):
            if not _pcb_approx_equal(after_raw.get(field_name), before_raw.get(field_name)):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned PCB {field_name} change detected during route_pcb_net")
        before_lines = {l["primitiveId"]: l for l in before_raw.get("lines") or []}
        after_lines = {l["primitiveId"]: l for l in after_raw.get("lines") or []}
        before_vias = {v["primitiveId"]: v for v in before_raw.get("vias") or []}
        after_vias = {v["primitiveId"]: v for v in after_raw.get("vias") or []}
        created_line_ids = {l["primitiveId"] for l in created_lines}
        created_via_ids = {v["primitiveId"] for v in created_vias}
        if set(after_lines) != set(before_lines) | created_line_ids:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB line inventory does not match routed segments")
        if set(after_vias) != set(before_vias) | created_via_ids:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB via inventory does not match routed vias")
        for pid, old_ln in before_lines.items():
            if not _pcb_approx_equal(after_lines[pid], old_ln):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Pre-existing PCB track modified unexpectedly during route_pcb_net")
        for pid, old_v in before_vias.items():
            if not _pcb_approx_equal(after_vias[pid], old_v):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Pre-existing PCB via modified unexpectedly during route_pcb_net")
        for exp in created_lines:
            act = after_lines[exp["primitiveId"]]
            if (act.get("net") != plan.meta["net"] or int(act.get("layer", 0)) != int(exp["layer"])
                    or not math.isclose(float(act["startX"]), float(exp["startX"]), abs_tol=0.1)
                    or not math.isclose(float(act["startY"]), float(exp["startY"]), abs_tol=0.1)
                    or not math.isclose(float(act["endX"]), float(exp["endX"]), abs_tol=0.1)
                    or not math.isclose(float(act["endY"]), float(exp["endY"]), abs_tol=0.1)):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh routed PCB track geometry/net does not match applied route")
        for exp in created_vias:
            act = after_vias[exp["primitiveId"]]
            if (act.get("net") != plan.meta["net"]
                    or not math.isclose(float(act["x"]), float(exp["x"]), abs_tol=0.1)
                    or not math.isclose(float(act["y"]), float(exp["y"]), abs_tol=0.1)):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh routed PCB via geometry/net does not match applied route")
        return {"routed_pcb_net": {
            "net": plan.meta["net"],
            "created_line_count": len(created_lines),
            "created_via_count": len(created_vias),
            "created_line_ids": sorted(created_line_ids),
            "created_via_ids": sorted(created_via_ids),
            "drc_delta": {
                "drc_before": applied.get("drcBefore"),
                "drc_after": applied.get("drcAfter"),
                "introduced_count": len(applied.get("introducedViolations") or []),
                "resolved_count": len(applied.get("resolvedViolations") or []),
            },
        }}

    if action == "pour_pcb_copper":
        applied = plan.applied_result or {}
        pour_info = applied.get("pour") or {}
        pour_id = pour_info.get("primitiveId")
        if not pour_id:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Missing applied copper pour primitiveId")
        if not _pcb_approx_equal(
            _canonical_pcb_components_without_connected(after_raw.get("components")),
            _canonical_pcb_components_without_connected(before_raw.get("components")),
        ):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned PCB component/pad change detected during pour_pcb_copper")
        for field_name in ("freePads", "lines", "arcs", "vias", "outlines"):
            if not _pcb_approx_equal(after_raw.get(field_name), before_raw.get(field_name)):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned PCB {field_name} change detected during pour_pcb_copper")
        before_pours = {p["primitiveId"]: p for p in before_raw.get("pours") or []}
        after_pours = {p["primitiveId"]: p for p in after_raw.get("pours") or []}
        if set(after_pours) != set(before_pours) | {pour_id}:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB pour inventory does not match single created pour")
        for pid, old_p in before_pours.items():
            if not _pcb_approx_equal(after_pours[pid], old_p):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Pre-existing PCB pour modified unexpectedly during pour_pcb_copper")
        act_pour = after_pours[pour_id]
        if act_pour.get("net") != plan.meta["net"] or int(act_pour.get("layer", 0)) != int(plan.meta["layer"]):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh PCB pour net/layer does not match plan")
        matched_poured = [p for p in after_raw.get("poured") or [] if p.get("pourPrimitiveId") == pour_id]
        fill_count = sum(int(p.get("fillCount") or 0) for p in matched_poured)
        return {"poured_pcb_copper": {
            "net": plan.meta["net"],
            "layer": plan.meta["layer"],
            "pour_id": pour_id,
            "pour_name": act_pour.get("pourName"),
            "fill_method": act_pour.get("pourFillMethod"),
            "rebuilt_fill_count": fill_count,
            "drc_delta": {
                "drc_before": applied.get("drcBefore"),
                "drc_after": applied.get("drcAfter"),
                "introduced_count": len(applied.get("introducedViolations") or []),
                "resolved_count": len(applied.get("resolvedViolations") or []),
            },
        }}

    if action in {"rip_pcb_net", "rollback_routing_state"}:
        applied = plan.applied_result or {}
        del_lines = set(plan.meta.get("delete_line_ids") or [])
        del_vias = set(plan.meta.get("delete_via_ids") or [])
        del_pours = set(plan.meta.get("delete_pour_ids") or [])
        res_lines = {l["primitiveId"]: l for l in applied.get("restoredLines") or []}
        res_vias = {v["primitiveId"]: v for v in applied.get("restoredVias") or []}
        res_pours = {p["primitiveId"]: p for p in applied.get("restoredPours") or []}
        if not _pcb_approx_equal(
            _canonical_pcb_components_without_connected(after_raw.get("components")),
            _canonical_pcb_components_without_connected(before_raw.get("components")),
        ):
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned PCB component/pad change detected during {action}")
        for field_name in ("freePads", "arcs", "outlines"):
            if not _pcb_approx_equal(after_raw.get(field_name), before_raw.get(field_name)):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned PCB {field_name} change detected during {action}")
        before_lines = {l["primitiveId"]: l for l in before_raw.get("lines") or []}
        after_lines = {l["primitiveId"]: l for l in after_raw.get("lines") or []}
        before_vias = {v["primitiveId"]: v for v in before_raw.get("vias") or []}
        after_vias = {v["primitiveId"]: v for v in after_raw.get("vias") or []}
        before_pours = {p["primitiveId"]: p for p in before_raw.get("pours") or []}
        after_pours = {p["primitiveId"]: p for p in after_raw.get("pours") or []}
        if set(after_lines) != (set(before_lines) - del_lines) | set(res_lines):
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Fresh PCB lines do not match planned {action}")
        if set(after_vias) != (set(before_vias) - del_vias) | set(res_vias):
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Fresh PCB vias do not match planned {action}")
        if set(after_pours) != (set(before_pours) - del_pours) | set(res_pours):
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Fresh PCB pours do not match planned {action}")
        for pid in set(before_lines) - del_lines:
            if not _pcb_approx_equal(after_lines[pid], before_lines[pid]):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Protected PCB track {pid} changed unexpectedly during {action}")
        for pid in set(before_vias) - del_vias:
            if not _pcb_approx_equal(after_vias[pid], before_vias[pid]):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Protected PCB via {pid} changed unexpectedly during {action}")
        for pid in set(before_pours) - del_pours:
            if not _pcb_approx_equal(after_pours[pid], before_pours[pid]):
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Protected PCB pour {pid} changed unexpectedly during {action}")
        # Ensure deleted pours no longer have active poured fills in live canvas
        if any(p.get("pourPrimitiveId") in del_pours for p in after_raw.get("poured") or []):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Deleted pour still has active poured fill on live PCB")
        key_name = "ripped_pcb_net" if action == "rip_pcb_net" else "rolled_back_routing_state"
        return {key_name: {
            "deleted_line_ids": sorted(del_lines),
            "deleted_via_ids": sorted(del_vias),
            "deleted_pour_ids": sorted(del_pours),
            "restored_line_ids": sorted(res_lines),
            "restored_via_ids": sorted(res_vias),
            "restored_pour_ids": sorted(res_pours),
        }}

    raise EdaError("UNSUPPORTED_CAPABILITY", "Unrecognized PCB action during snapshot verification")


def _verify_snapshot(before_raw: dict, after_raw: dict, plan: Plan) -> dict:
    op = plan.operation
    action = op["action"]
    target = plan.preview.target
    if action in {"move_pcb_component", "sync_schematic_to_pcb", "route_pcb_net",
                  "pour_pcb_copper", "rip_pcb_net", "rollback_routing_state"}:
        return _verify_pcb_snapshot(before_raw, after_raw, plan)
    if action in {"set_component_properties", "move_component"}:
        if _stable_snapshot(after_raw) != _expected_snapshot(before_raw, op):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh target/other-object readback does not match expected state")
        return {}

    before = _stable_snapshot(before_raw)
    after = _stable_snapshot(after_raw)

    if action == "place_component":
        applied = plan.applied_result or {}
        new_id = applied.get("primitiveId")
        new_des = applied.get("designator")
        if not new_id or not new_des:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Missing applied placement identity")
        before_by_id = {c["primitiveId"]: c for c in before["components"]}
        after_by_id = {c["primitiveId"]: c for c in after["components"]}
        if set(after_by_id) != set(before_by_id) | {new_id}:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh component inventory does not match single planned placement")
        for cid, comp in before_by_id.items():
            if after_by_id[cid] != comp:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Existing schematic component changed during placement")
        placed = after_by_id[new_id]
        if (placed.get("designator") != new_des
                or not _close(placed["x"], op["x"]) or not _close(placed["y"], op["y"])
                or placed.get("rotation") != op.get("rotation", 0)
                or placed.get("mirror") is not op.get("mirror", False)):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh placed component pose/designator does not match plan")
        expected_sub = plan.meta.get("sub_part_name")
        if expected_sub and placed.get("subPartName") != expected_sub:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh placed component subPartName does not match verified library device")
        props = placed.get("properties") or {}
        unique_id = props.get("Unique ID")
        if (not isinstance(unique_id, str) or not unique_id or unique_id in before["netlist"]["components"]
                or props.get("Designator") != new_des
                or not props.get("Symbol") or not props.get("Device")):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh placed component identity/library bindings are invalid")
        if plan.meta.get("footprint_source") and not props.get("Footprint"):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh placed component is missing verified footprint association")
        for k, v in (op.get("properties") or {}).items():
            if props.get(k) != v:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh placed component properties do not match plan")
        expected_pins = sorted(plan.meta["expected_pins"], key=lambda p: p["pinNumber"])
        actual_pins = sorted(placed.get("pins") or [], key=lambda p: p["pinNumber"])
        if len(actual_pins) != len(expected_pins):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh placed component pin count does not match library symbol geometry")
        for exp, act in zip(expected_pins, actual_pins):
            if (act.get("pinNumber") != exp["pinNumber"] or act.get("pinName") != exp["pinName"]
                    or not _close(act["x"], exp["x"]) or not _close(act["y"], exp["y"])):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh placed component pins do not match planned geometry")
        # Verify authoritative SCH_Netlist: existing components/nets unchanged; new component present & unconnected.
        normalize_netlist(after_raw["netlist"], target, after_raw["components"])
        before_nl = before["netlist"]["components"]
        after_nl = after["netlist"]["components"]
        if set(after_nl) != set(before_nl) | {unique_id}:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist component set does not match planned placement")
        for uid, entry in before_nl.items():
            if after_nl[uid] != entry:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Existing netlist component/connectivity changed during placement")
        new_nl = after_nl[unique_id]
        if new_nl.get("props", {}).get("Designator") != new_des:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist designator mismatch for placed component")
        for k, v in (op.get("properties") or {}).items():
            if new_nl.get("props", {}).get(k) != v:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist properties mismatch for placed component")
        pin_map = new_nl.get("pinInfoMap") or {}
        if set(pin_map) != {p["pinNumber"] for p in expected_pins}:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist pin set mismatch for placed component")
        if any(info.get("net") != "" for info in pin_map.values()):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Newly placed component unexpectedly shorted to an existing net")
        return {"placed_component": {"primitive_id": new_id, "designator": new_des, "unique_id": unique_id,
                                     "x": placed["x"], "y": placed["y"], "rotation": placed["rotation"],
                                     "mirror": placed["mirror"], "pins": placed["pins"]}}

    if action == "connect_pins":
        if after["components"] != before["components"]:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Existing schematic components changed during connect_pins")
        before_endpoints = normalize_netlist(before_raw["netlist"], target, before_raw["components"])
        after_endpoints = normalize_netlist(after_raw["netlist"], target, after_raw["components"])
        before_map = {(e["page"], e["component"], e["pin"], e["unit"]): e["net"] for e in before_endpoints}
        after_map = {(e["page"], e["component"], e["pin"], e["unit"]): e["net"] for e in after_endpoints}
        if set(before_map) != set(after_map):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist pin universe changed unexpectedly")
        from_key = tuple(plan.meta["from_key"])
        to_key = tuple(plan.meta["to_key"])
        net_a = after_map.get(from_key, "")
        net_b = after_map.get(to_key, "")
        if not net_a or net_a != net_b:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative SCH_Netlist did not verify electrical connectivity between target pins")
        applied_wires = (plan.applied_result or {}).get("wires") or []
        written_nets = [w.get("net", "") for w in applied_wires if w.get("net")]
        expected_net = written_nets[0] if written_nets else plan.meta.get("expected_net")
        if expected_net and net_a != expected_net:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist net name does not match the planned net")
        for key, old_net in before_map.items():
            if key in {from_key, to_key}:
                continue
            if after_map[key] != old_net:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned electrical net change on non-target pin detected")
        # Also verify component props in netlist did not change.
        if set(before["netlist"]["components"]) != set(after["netlist"]["components"]):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist component set changed during connect_pins")
        for uid, comp in before["netlist"]["components"].items():
            if after["netlist"]["components"][uid].get("props") != comp.get("props"):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Authoritative netlist component properties changed during connect_pins")
        return {"connectivity_verified": {
            "authoritative": True,
            "api": "eda.sch_Netlist",
            "net": net_a,
            "endpoints": [
                {"page": from_key[0], "component": from_key[1], "pin": from_key[2], "unit": from_key[3], "net": net_a},
                {"page": to_key[0], "component": to_key[1], "pin": to_key[2], "unit": to_key[3], "net": net_b},
            ],
        }}

    raise EdaError("UNSUPPORTED_CAPABILITY", "Unrecognized action during snapshot verification")


def _disk_records(root, settings, target: Target | None = None) -> dict:
    """Compare every saved atom, including opaque content, not just components."""
    result = {}
    seen = set()
    files, _ = manifest(root, settings)
    for item in files:
        path = root / item["path"]
        if path.suffix.lower() in {".esch2", ".epcb2", ".epan2", ".ecfg"}:
            for r in read_records(path, root, settings):
                if target and r.scope == target.document_id:
                    if target.document_kind == "PCB":
                        if ((r.kind == "DOCHEAD" and (r.dialect != "vendor" or r.opaque or r.document_kind != "PCB"))
                                or (r.kind in {"COMPONENT", "ATTR", "PAD_NET"} and r.opaque)):
                            raise EdaError("UNSUPPORTED_CAPABILITY", "Target PCB component/attribute/pad-net storage profile is not certified")
                    elif ((r.kind == "DOCHEAD" and (r.dialect != "vendor" or r.opaque or r.document_kind != "SCH_PAGE"))
                            or (r.kind in {"COMPONENT", "ATTR", "WIRE", "LINE"} and r.opaque)):
                        raise EdaError("UNSUPPORTED_CAPABILITY", "Target component/attribute/wire storage profile is not certified")
                key = (r.file, r.scope, r.kind, r.entity_id)
                if key in seen:
                    raise EdaError("UNSUPPORTED_CAPABILITY", "Repeated atom history needs a certified consistency resolver")
                seen.add(key)
                if r.dialect == "vendor":
                    extension = {k: v for k, v in r.raw["header"].items()
                                 if k not in {"type", "id", "ticket", "firstTicket", "client"}}
                    if extension:
                        # Preserve unknown outer-header semantics too. A tuple ID
                        # cannot collide with the vendor's string IDs.
                        result[(r.file, r.scope, "_HEADER_EXTENSION", (r.kind, r.entity_id))] = extension
                if r.kind == "DOCHEAD":
                    # Only documented writer metadata is ignored, not identity/type.
                    data = {k: v for k, v in (r.payload or {}).items() if k not in
                            {"ticket", "firstTicket", "updateTime", "version", "editVersion", "client", "user"}}
                elif r.deleted:
                    continue
                else:
                    data = r.raw.get("data") if r.dialect == "vendor" else r.raw
                result[key] = data
        elif path.suffix.lower() == ".eprj3":
            data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_pairs,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
            check_depth(data, settings.max_depth)
            for group in data.get("profile", {}).values():
                if isinstance(group, dict):
                    for entry in group.values():
                        if isinstance(entry, dict):
                            entry.pop("version", None)
                            entry.pop("updateTime", None)
            result[(item["path"], "manifest", "manifest", None)] = data
        else:
            result[(item["path"], "file", "opaque", None)] = item["sha256"]
    return result


def _direct_component(atoms: dict, target: Target, component_id: str):
    matches = [(k, v) for k, v in atoms.items() if k[1:] == (target.document_id, "COMPONENT", component_id)]
    if len(matches) != 1 or not isinstance(matches[0][1], dict):
        raise EdaError("UNSUPPORTED_CAPABILITY", "Exactly one direct native component atom is required")
    attributes = {k: v for k, v in atoms.items() if k[1] == target.document_id and k[2] == "ATTR"
                  and isinstance(v, dict) and v.get("parentId") == component_id}
    return matches[0][0], matches[0][1], attributes


def _target_file(atoms: dict, target: Target) -> str:
    files = {k[0] for k in atoms if k[1] == target.document_id and k[2] == "DOCHEAD"}
    if not files:
        files = {k[0] for k in atoms if k[1] == target.document_id}
    if len(files) != 1:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Target schematic page file identity is ambiguous")
    return next(iter(files))


def _is_timestamp_update(key: tuple, old, new, target: Target) -> bool:
    _, scope, kind, _ = key
    return (scope == target.document_id and kind == "ATTR" and isinstance(old, dict) and isinstance(new, dict)
            and old.get("key") in {"@Update Time", "@Update Date"} and new == {**old, "value": new.get("value")})


def _verify_disk_place(before: dict, after: dict, plan: Plan) -> list[str]:
    op, target = plan.operation, plan.preview.target
    applied = plan.applied_result or {}
    new_id = applied.get("primitiveId")
    new_des = applied.get("designator")
    if not new_id or not new_des:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Missing applied placement identity")
    tfile = _target_file(before, target)
    try:
        comp_key, disk_comp, attributes = _direct_component(after, target, new_id)
    except EdaError as exc:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk does not contain the newly placed component atom") from exc
    if comp_key[0] != tfile or comp_key in before:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Newly placed component atom file/identity is invalid")
    if (not _close(disk_comp.get("x", math.nan), op["x"]) or not _close(disk_comp.get("y", math.nan), op["y"])
            or disk_comp.get("rotation") != op.get("rotation", 0)
            or disk_comp.get("isMirror") is not op.get("mirror", False)
            or disk_comp.get("yAxisDirection") != "up"):
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk placed component geometry does not match plan")
    expected_sub = plan.meta.get("sub_part_name")
    if expected_sub and disk_comp.get("partId") != expected_sub:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk placed component partId does not match plan")

    by_attr_key: dict[str, list[dict]] = {}
    for attr in attributes.values():
        k = attr.get("key")
        if isinstance(k, str):
            by_attr_key.setdefault(k, []).append(attr)

    def single_attr(name: str) -> str:
        items = by_attr_key.get(name) or []
        if len(items) != 1 or not isinstance(items[0].get("value"), str) or not items[0]["value"]:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Fresh disk placed component missing unique {name} attribute")
        return items[0]["value"]

    if single_attr("Designator") != new_des:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk placed component designator mismatch")
    single_attr("Unique ID")
    local_symbol = single_attr("Symbol")
    local_device = single_attr("Device")
    for k, v in (op.get("properties") or {}).items():
        items = by_attr_key.get(k) or []
        if len(items) != 1 or items[0].get("value") != v:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Fresh disk placed property {k} does not match plan")

    # Verify imported library dependency scopes (if newly added) strictly by source provenance.
    before_scopes = {k[1] for k in before if k[0] == tfile}
    allowed_lib_scopes: dict[str, str] = {}
    device_meta = after.get((tfile, local_device, "META", "META"))
    device_head = after.get((tfile, local_device, "DOCHEAD", local_device))
    if local_device not in before_scopes:
        if (not isinstance(device_head, dict) or device_head.get("docType") != "DEVICE"
                or not isinstance(device_meta, dict)
                or device_meta.get("title") != plan.meta["device_name"]
                or device_meta.get("source") != plan.meta["device_source"]):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Imported DEVICE library copy does not match verified library provenance")
        dev_attrs = device_meta.get("attributes") or {}
        if dev_attrs.get("Symbol") != local_symbol:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Imported DEVICE does not reference the placed component symbol copy")
        allowed_lib_scopes[local_device] = "DEVICE"

    if local_symbol not in before_scopes:
        sym_head = after.get((tfile, local_symbol, "DOCHEAD", local_symbol))
        sym_meta = after.get((tfile, local_symbol, "META", "META"))
        sym_pins = [k for k in after if k[0] == tfile and k[1] == local_symbol and k[2] == "PIN"]
        if (not isinstance(sym_head, dict) or sym_head.get("docType") != "SYMBOL"
                or not isinstance(sym_meta, dict)
                or sym_meta.get("source") != plan.meta["symbol_source"]
                or len(sym_pins) != len(plan.meta["expected_pins"])):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Imported SYMBOL library copy does not match verified symbol provenance/pins")
        allowed_lib_scopes[local_symbol] = "SYMBOL"

    local_footprint = None
    if isinstance(device_meta, dict) and isinstance(device_meta.get("attributes"), dict):
        fp_val = device_meta["attributes"].get("Footprint")
        if isinstance(fp_val, str) and fp_val:
            local_footprint = fp_val
    if local_footprint and local_footprint not in before_scopes:
        expected_fp_source = plan.meta.get("footprint_source")
        fp_head = after.get((tfile, local_footprint, "DOCHEAD", local_footprint))
        fp_meta = after.get((tfile, local_footprint, "META", "META"))
        if (not expected_fp_source or not isinstance(fp_head, dict) or fp_head.get("docType") != "FOOTPRINT"
                or not isinstance(fp_meta, dict) or fp_meta.get("source") != expected_fp_source):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Imported FOOTPRINT library copy does not match verified library provenance")
        allowed_lib_scopes[local_footprint] = "FOOTPRINT"

    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        file_name, scope, kind, entity_id = key
        if _is_timestamp_update(key, old, new, target):
            continue
        if file_name != tfile or old is not None:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned file or existing atom modification detected during placement")
        if scope == target.document_id:
            if kind == "COMPONENT" and entity_id == new_id:
                continue
            if kind == "ATTR" and isinstance(new, dict) and new.get("parentId") == new_id:
                continue
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned schematic page atom created during placement")
        lib_doc_type = allowed_lib_scopes.get(scope)
        if lib_doc_type == "DEVICE" and kind in {"DOCHEAD", "META"}:
            continue
        if lib_doc_type in {"SYMBOL", "FOOTPRINT"} and kind not in {"COMPONENT", "WIRE"}:
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned library or unrelated atom created during placement")
    return sorted(allowed_lib_scopes)


def _segment_match(seg_a: tuple[tuple[float, float], tuple[float, float]],
                   seg_b: tuple[tuple[float, float], tuple[float, float]]) -> bool:
    return ((_pt_close(seg_a[0], seg_b[0]) and _pt_close(seg_a[1], seg_b[1]))
            or (_pt_close(seg_a[0], seg_b[1]) and _pt_close(seg_a[1], seg_b[0])))


def _verify_disk_connect(before: dict, after: dict, plan: Plan) -> None:
    target = plan.preview.target
    tfile = _target_file(before, target)
    planned_wires = plan.meta["wires"]
    created_wires = (plan.applied_result or {}).get("wires") or []
    if len(created_wires) != len(planned_wires):
        raise EdaError("PERSISTENCE_UNVERIFIED", "Created wire count does not match plan")

    allowed_new_keys: set[tuple] = set()
    for spec, created in zip(planned_wires, created_wires):
        wire_id = created["primitiveId"]
        written_net = created.get("net") or ""
        wire_key = (tfile, target.document_id, "WIRE", wire_id)
        if wire_key in before or wire_key not in after or not isinstance(after[wire_key], dict):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk does not contain the planned WIRE atom")
        allowed_new_keys.add(wire_key)

        expected_pts = [(float(p[0]), float(p[1])) for p in spec["line"]]
        expected_segs = list(zip(expected_pts, expected_pts[1:]))
        line_entries = [(k, v) for k, v in after.items()
                        if k[0] == tfile and k[1] == target.document_id and k[2] == "LINE"
                        and k not in before and isinstance(v, dict) and v.get("lineGroup") == wire_id]
        if len(line_entries) != len(expected_segs):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk LINE segment count does not match planned wire")
        unmatched = list(expected_segs)
        for line_key, line_val in line_entries:
            if line_val.get("yAxisDirection") != "up":
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk LINE atom yAxisDirection is not certified")
            actual_seg = ((float(line_val["startX"]), float(line_val["startY"])),
                          (float(line_val["endX"]), float(line_val["endY"])))
            match_idx = next((idx for idx, exp in enumerate(unmatched) if _segment_match(actual_seg, exp)), None)
            if match_idx is None:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk LINE segment geometry does not match planned wire")
            unmatched.pop(match_idx)
            allowed_new_keys.add(line_key)

        attr_entries = [(k, v) for k, v in after.items()
                        if k[0] == tfile and k[1] == target.document_id and k[2] == "ATTR"
                        and k not in before and isinstance(v, dict) and v.get("parentId") == wire_id]
        if written_net:
            if (len(attr_entries) != 1 or attr_entries[0][1].get("key") != "NET"
                    or attr_entries[0][1].get("value") != written_net
                    or attr_entries[0][1].get("yAxisDirection") != "up"):
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk NET attribute does not match planned wire net")
            allowed_new_keys.add(attr_entries[0][0])
        elif attr_entries:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned attribute created on unnamed wire")

    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        if _is_timestamp_update(key, old, new, target):
            continue
        if old is None and key in allowed_new_keys:
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned file or saved atom change detected during connect_pins")


def _verify_disk_pcb_move(before: dict, after: dict, plan: Plan) -> list[str]:
    op, target = plan.operation, plan.preview.target
    cid = op["component_id"]
    tfile = _target_file(before, target)
    old_key, old_comp, old_attrs = _direct_component(before, target, cid)
    try:
        new_key, new_comp, new_attrs = _direct_component(after, target, cid)
    except EdaError as exc:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk PCB component atom is missing") from exc
    if new_key != old_key or new_key[0] != tfile:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Target PCB component moved to another file")
    tx, ty = float(plan.meta["target_x_mil"]), float(plan.meta["target_y_mil"])
    trot, tlayer = float(plan.meta["target_rotation"]), int(plan.meta["target_layer"])
    if (not math.isclose(float(new_comp.get("x", math.nan)), tx, abs_tol=1e-2)
            or not math.isclose(float(new_comp.get("y", math.nan)), ty, abs_tol=1e-2)
            or not math.isclose(normalize_pcb_angle(new_comp.get("angle", 0)), trot, abs_tol=1e-2)
            or int(new_comp.get("layerId", 0)) != tlayer):
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk PCB component pose does not match plan")
    if new_comp == old_comp:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk PCB component atom did not change; persistence unverified")
    # Ensure non-pose fields on the target COMPONENT atom did not change.
    pose_fields = {"x", "y", "angle", "layerId"}
    if {k: v for k, v in old_comp.items() if k not in pose_fields} != {k: v for k, v in new_comp.items() if k not in pose_fields}:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned non-pose field change on target PCB component")
    # Verify across whole project: only target COMPONENT, its child ATTRs (pose/layer/mirror only), and DOCHEAD changed.
    attr_pose_fields = {"x", "y", "angle", "layerId", "mirror"}
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        file_name, scope, kind, entity_id = key
        if file_name != tfile or scope != target.document_id or not isinstance(old, dict) or not isinstance(new, dict):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned file or saved atom change detected during move_pcb_component")
        if kind == "COMPONENT" and entity_id == cid:
            continue
        if (kind == "ATTR" and old.get("parentId") == cid and new.get("parentId") == cid
                and {k: v for k, v in old.items() if k not in attr_pose_fields}
                == {k: v for k, v in new.items() if k not in attr_pose_fields}):
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned saved PCB atom change detected during move_pcb_component")
    return []


def _verify_disk_pcb_sync(before: dict, after: dict, plan: Plan) -> list[str]:
    target = plan.preview.target
    tfile = _target_file(before, target)
    sch_comps = parse_schematic_netlist_components(plan.meta["schematic_netlist_raw"], project_id=target.project_id)

    # Verify every expected schematic component exists on fresh disk .epcb2 with matching Unique ID, Designator, and PAD_NET.
    disk_comps_by_uid: dict[str, tuple[str, dict]] = {}
    for key, val in after.items():
        if key[0] == tfile and key[1] == target.document_id and key[2] == "COMPONENT" and isinstance(val, dict):
            attrs = val.get("attrs") if isinstance(val.get("attrs"), dict) else {}
            uid = str(attrs.get("Unique ID") or "")
            if not uid or uid in disk_comps_by_uid:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk PCB component Unique ID is missing or duplicated after sync")
            disk_comps_by_uid[uid] = (key[3], val)
    if set(disk_comps_by_uid) != set(sch_comps):
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk PCB component set does not match authoritative schematic netlist")

    for uid, sch in sch_comps.items():
        comp_id, _ = disk_comps_by_uid[uid]
        des_attrs = [v for k, v in after.items()
                     if k[0] == tfile and k[1] == target.document_id and k[2] == "ATTR"
                     and isinstance(v, dict) and v.get("parentId") == comp_id and v.get("key") == "Designator"]
        if len(des_attrs) != 1 or des_attrs[0].get("value") != sch["designator"]:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Fresh disk PCB designator mismatch for {uid}")
        pad_nets: dict[str, set[str]] = {}
        for k, v in after.items():
            if k[0] == tfile and k[1] == target.document_id and k[2] == "PAD_NET" and isinstance(v, dict):
                keyed = json.loads(k[3])
                if keyed[1] == comp_id:
                    pad_nets.setdefault(keyed[2], set()).add(str(v.get("padNet") or ""))
        for pin_num, expected_net in sch["pins"].items():
            actual = sorted(pad_nets.get(pin_num, set()))
            if len(actual) != 1 or actual[0] != expected_net:
                raise EdaError("PERSISTENCE_UNVERIFIED", f"Fresh disk PCB PAD_NET mismatch for {sch['designator']}.{pin_num}")

    # Allow only target .epcb2 PCB-scope COMPONENT/ATTR/PAD_NET/NET/FOOTPRINT_NET/DOCHEAD and newly imported library scopes.
    before_scopes = {k[1] for k in before if k[0] == tfile}
    imported_scopes: set[str] = set()
    for key, val in after.items():
        if key[0] == tfile and key[2] == "DOCHEAD" and key[1] not in before_scopes:
            if isinstance(val, dict) and val.get("docType") in {"SYMBOL", "FOOTPRINT", "DEVICE"}:
                imported_scopes.add(key[1])

    changed_engineering_atoms = 0
    allowed_pcb_sync_kinds = {"COMPONENT", "ATTR", "PAD_NET", "NET", "FOOTPRINT_NET", "DOCHEAD"}
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        file_name, scope, kind, _ = key
        if file_name != tfile:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned non-PCB project file change detected during sync_schematic_to_pcb")
        if scope == target.document_id and kind in allowed_pcb_sync_kinds:
            if kind != "DOCHEAD":
                changed_engineering_atoms += 1
            continue
        if old is None and scope in imported_scopes:
            changed_engineering_atoms += 1
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned PCB atom change ({scope}/{kind}) detected during sync_schematic_to_pcb")

    if plan.meta.get("parity_before_status") == "mismatch" and changed_engineering_atoms == 0:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk PCB file did not change despite expected schematic sync diff")
    return sorted(imported_scopes)


def _verify_disk_pcb_route(before: dict, after: dict, plan: Plan) -> list[str]:
    target = plan.preview.target
    tfile = _target_file(before, target)
    applied = plan.applied_result or {}
    created_lines = {l["primitiveId"]: l for l in applied.get("createdLines") or []}
    created_vias = {v["primitiveId"]: v for v in applied.get("createdVias") or []}
    for lid, exp in created_lines.items():
        key = (tfile, target.document_id, "LINE", lid)
        if key in before or key not in after or not isinstance(after[key], dict):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk does not contain newly routed PCB LINE atom")
        val = after[key]
        if (val.get("netName") != plan.meta["net"] or int(val.get("layerId", 0)) != int(exp["layer"])
                or val.get("locked") is True):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk routed PCB LINE atom does not match applied route")
    for vid, exp in created_vias.items():
        key = (tfile, target.document_id, "VIA", vid)
        if key in before or key not in after or not isinstance(after[key], dict):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk does not contain newly routed PCB VIA atom")
        val = after[key]
        if (val.get("netName") != plan.meta["net"] or val.get("locked") is True
                or not math.isclose(float(val.get("centerX", math.nan)), float(exp["x"]), abs_tol=0.1)
                or not math.isclose(float(val.get("centerY", math.nan)), float(exp["y"]), abs_tol=0.1)):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk routed PCB VIA atom does not match applied route")
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        file_name, scope, kind, entity_id = key
        if file_name != tfile or scope != target.document_id:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned file or scope change detected during route_pcb_net")
        if kind in {"DOCHEAD", "NET"}:
            continue
        if old is None and kind == "LINE" and entity_id in created_lines:
            continue
        if old is None and kind == "VIA" and entity_id in created_vias:
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned saved PCB atom change ({kind}/{entity_id}) detected during route_pcb_net")
    return []


def _verify_disk_pcb_pour(before: dict, after: dict, plan: Plan) -> list[str]:
    target = plan.preview.target
    tfile = _target_file(before, target)
    applied = plan.applied_result or {}
    pour = applied.get("pour") or {}
    pour_id = pour.get("primitiveId")
    if not pour_id:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Missing created pour primitiveId")
    pour_key = (tfile, target.document_id, "POUR", pour_id)
    if pour_key in before or pour_key not in after or not isinstance(after[pour_key], dict):
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk does not contain newly created PCB POUR atom")
    val = after[pour_key]
    if val.get("netName") != plan.meta["net"] or int(val.get("layerId", 0)) != int(plan.meta["layer"]):
        raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk PCB POUR atom net/layer does not match plan")
    same_layer_pour_ids = {
        p["primitiveId"] for p in (plan.baseline["snapshot"].get("pours") or [])
        if int(p.get("layer", 0)) == int(plan.meta["layer"])
    } | {pour_id}
    allowed_poured_ids = {json.dumps(["POURED", pid], separators=(",", ":")) for pid in same_layer_pour_ids}
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        file_name, scope, kind, entity_id = key
        if file_name != tfile or scope != target.document_id:
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned file or scope change detected during pour_pcb_copper")
        if kind in {"DOCHEAD", "NET"}:
            continue
        if old is None and kind == "POUR" and entity_id == pour_id:
            continue
        if kind == "POURED" and entity_id in allowed_poured_ids:
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned saved PCB atom change ({kind}/{entity_id}) detected during pour_pcb_copper")
    return []


def _verify_disk_pcb_rip_or_rollback(before: dict, after: dict, plan: Plan) -> list[str]:
    target = plan.preview.target
    tfile = _target_file(before, target)
    applied = plan.applied_result or {}
    del_lines = set(plan.meta.get("delete_line_ids") or [])
    del_vias = set(plan.meta.get("delete_via_ids") or [])
    del_pours = set(plan.meta.get("delete_pour_ids") or [])
    res_lines = {l["primitiveId"]: l for l in applied.get("restoredLines") or []}
    res_vias = {v["primitiveId"]: v for v in applied.get("restoredVias") or []}
    res_pours = {p["primitiveId"]: p for p in applied.get("restoredPours") or []}
    for lid in del_lines:
        if (tfile, target.document_id, "LINE", lid) in after:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Deleted LINE atom {lid} is still active on fresh disk")
    for vid in del_vias:
        if (tfile, target.document_id, "VIA", vid) in after:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Deleted VIA atom {vid} is still active on fresh disk")
    for pid in del_pours:
        if (tfile, target.document_id, "POUR", pid) in after:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Deleted POUR atom {pid} is still active on fresh disk")
    for lid in res_lines:
        if (tfile, target.document_id, "LINE", lid) not in after:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Restored LINE atom {lid} is missing on fresh disk")
    for vid in res_vias:
        if (tfile, target.document_id, "VIA", vid) not in after:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Restored VIA atom {vid} is missing on fresh disk")
    for pid in res_pours:
        if (tfile, target.document_id, "POUR", pid) not in after:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Restored POUR atom {pid} is missing on fresh disk")
    rebuild_layers = set(plan.meta.get("rebuild_layers") or [])
    rebuilt_pour_ids = (
        del_pours | set(res_pours)
        | {p["primitiveId"] for p in (plan.baseline["snapshot"].get("pours") or []) if int(p.get("layer", 0)) in rebuild_layers}
    )
    allowed_poured_ids = {json.dumps(["POURED", pid], separators=(",", ":")) for pid in rebuilt_pour_ids}
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        file_name, scope, kind, entity_id = key
        if file_name != tfile or scope != target.document_id:
            raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned file or scope change detected during {plan.operation['action']}")
        if kind in {"DOCHEAD", "NET"}:
            continue
        if new is None and ((kind == "LINE" and entity_id in del_lines)
                            or (kind == "VIA" and entity_id in del_vias)
                            or (kind == "POUR" and entity_id in del_pours)):
            continue
        if old is None and ((kind == "LINE" and entity_id in res_lines)
                            or (kind == "VIA" and entity_id in res_vias)
                            or (kind == "POUR" and entity_id in res_pours)):
            continue
        if kind == "POURED" and entity_id in allowed_poured_ids:
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", f"Unplanned saved PCB atom change ({kind}/{entity_id}) detected during {plan.operation['action']}")
    return []


def _verify_disk(before: dict, after: dict, plan: Plan) -> list[str]:
    op, target = plan.operation, plan.preview.target
    if op["action"] == "place_component":
        return _verify_disk_place(before, after, plan)
    if op["action"] == "connect_pins":
        _verify_disk_connect(before, after, plan)
        return []
    if op["action"] == "move_pcb_component":
        return _verify_disk_pcb_move(before, after, plan)
    if op["action"] == "sync_schematic_to_pcb":
        return _verify_disk_pcb_sync(before, after, plan)
    if op["action"] == "route_pcb_net":
        return _verify_disk_pcb_route(before, after, plan)
    if op["action"] == "pour_pcb_copper":
        return _verify_disk_pcb_pour(before, after, plan)
    if op["action"] in {"rip_pcb_net", "rollback_routing_state"}:
        return _verify_disk_pcb_rip_or_rollback(before, after, plan)
    baseline_component = next(c for c in plan.baseline["snapshot"]["components"] if c["primitiveId"] == op["component_id"])
    requested = op.get("properties") or {}
    inherited = baseline_component.get("properties", {})
    expected_values = {**inherited, **requested}
    component_key, disk_component, attributes = _direct_component(after, target, op["component_id"])
    old_key, old_component, old_attributes = _direct_component(before, target, op["component_id"])
    if component_key != old_key:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Target atom moved to another file")
    if op["action"] == "move_component":
        if disk_component.get("x") != op["x"] or disk_component.get("y") != op["y"] or disk_component.get("yAxisDirection") != "up":
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk target coordinates do not match the plan")
        dx, dy = op["x"] - baseline_component["x"], op["y"] - baseline_component["y"]
        for key, old in old_attributes.items():
            new = attributes.get(key)
            expected_x = old["x"] + dx if old.get("x") is not None else None
            expected_y = old["y"] + dy if old.get("y") is not None else None
            if new is None or new.get("x") != expected_x or new.get("y") != expected_y:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk target attributes did not follow the planned movement")
    else:
        for key, value in requested.items():
            matches = [a for a in attributes.values() if a.get("key") == key]
            if len(matches) != 1 or matches[0].get("value") != value:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk target property does not match the plan")
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        _, scope, kind, entity_id = key
        if scope != target.document_id or not isinstance(new, dict):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned file/atom change detected")
        if op["action"] == "move_component" and isinstance(old, dict):
            dx, dy = op["x"] - baseline_component["x"], op["y"] - baseline_component["y"]
            if (kind == "COMPONENT" and entity_id == op["component_id"]) or (kind == "ATTR" and old.get("parentId") == op["component_id"]):
                expected = {**old, "x": old["x"] + dx if old.get("x") is not None else None,
                            "y": old["y"] + dy if old.get("y") is not None else None}
                if new == expected:
                    continue
        if op["action"] == "set_component_properties" and kind == "ATTR" and new.get("parentId") == op["component_id"] and new.get("key") in expected_values:
            prop = new["key"]
            # Source properties is a whole-table write. It materializes inherited
            # library values previously stored as null; preview lists these too.
            if (new.get("value") == expected_values[prop] and
                    (old is None or ((prop in requested or old.get("value") is None)
                     and new == {**old, "value": new["value"]}))):
                continue
        # Save may update only these documented drawing timestamp values.
        if _is_timestamp_update(key, old, new, target):
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned saved object change detected")
    return []


class ChangeManager:
    def __init__(self, sessions, *, clock=time.monotonic, ttl: float = 300):
        self.sessions = sessions
        self.settings = sessions.settings
        self.clock, self.ttl = clock, ttl
        self.plans: dict[str, Plan] = {}
        self.locks: dict[tuple, asyncio.Lock] = {}
        self.write_admission = asyncio.Lock()
        self.fences: dict[tuple, str] = {}
        self.outcome_unknown = False
        self.routing_histories: dict[tuple, RoutingHistory] = {}

    def _ensure_routing_history(self, target: Target, snapshot: dict, revision: str) -> RoutingHistory:
        k = self.key(target)
        history = self.routing_histories.get(k)
        if history is None:
            history = RoutingHistory(snapshot, revision)
            self.routing_histories[k] = history
        return history

    async def get_routing_history(self, binding_id: str) -> dict:
        target = self.sessions.target(binding_id)
        if target.document_kind != "PCB":
            raise EdaError("TARGET_MISMATCH", "PCB routing history requires a bound PCB document")
        history = self.routing_histories.get(self.key(target))
        if history is not None:
            return {"target": target.model_dump(), "initialized": True, **history.export_view()}
        if target.transport == "gateway":
            raise EdaError(
                "UNSUPPORTED_CAPABILITY",
                "Gateway compatibility track currently allows read-only diagnosis and review only; "
                "PCB routing history/writes require host-certified persistence barriers on V3.2+/web targets",
            )
        if target.transport != "native":
            raise EdaError("UNSUPPORTED_CAPABILITY", "PCB routing history requires a native PCB binding")
        read = await self.sessions.read(binding_id, "inspect_document")
        snap = read.get("snapshot") or {}
        return {
            "target": target.model_dump(),
            "initialized": False,
            "current_state_id": None,
            "state_count": 0,
            "protected_preexisting": {
                "line_count": len(snap.get("lines") or []),
                "via_count": len(snap.get("vias") or []),
                "pour_count": len(snap.get("pours") or []),
            },
            "active_tracked_counts": {"lines": 0, "vias": 0, "pours": 0},
            "tracked_copper_by_net": {},
            "states": [],
        }

    @staticmethod
    def key(target):
        return target.project_id, target.document_id

    def _fence(self, target):
        if self.outcome_unknown:
            raise EdaError("OUTCOME_UNKNOWN", "An uncertain native write blocks all subsequent writes; investigate before establishing a new baseline")
        reason = self.fences.get(self.key(target))
        if not reason and any(key[0] == target.project_id for key in self.fences):
            reason = "PERSISTENCE_UNVERIFIED"  # whole-project baselines cannot overlap unsettled edits
        if reason:
            raise EdaError(reason, "Further writes to this document are blocked pending outcome/persistence investigation")

    async def _capture(self, binding_id):
        target = self.sessions.target(binding_id)
        if target.transport != "native" or not target.local_path:
            raise EdaError("UNSUPPORTED_CAPABILITY", "V1 requires a real local folder project and native schematic profile")
        root = project_path(target.local_path, self.settings)
        # Measured local 4.1.128 identity is SHA-256 of the canonical folder path,
        # not manifest.uuid. Never verify persistence against an unrelated path
        # merely because a session echoed some path text (or a relative alias).
        if hashlib.sha256(str(root).encode("utf-8")).hexdigest() != target.project_id:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Local project/path identity could not be certified; no write permitted")
        files, revision = manifest(root, self.settings)
        read = await self.sessions.read(binding_id, "inspect_document")
        atoms = _disk_records(root, self.settings, target)
        after, end = manifest(root, self.settings)
        if files != after or revision != end:
            raise EdaError("SOURCE_CHANGED", "Project files changed during preview/preflight readback")
        return {"snapshot": read["snapshot"], "atoms": atoms, "files": files,
                "live_revision": read["revision"],
                "revision": digest({"live": read["revision"], "disk": revision})}

    def _existing_wire_segments(self, atoms: dict, target: Target) -> list[tuple[tuple[float, float], tuple[float, float]]]:
        segments = []
        for key, value in atoms.items():
            if key[1] == target.document_id and key[2] == "LINE" and isinstance(value, dict):
                sx, sy, ex, ey = value.get("startX"), value.get("startY"), value.get("endX"), value.get("endY")
                if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (sx, sy, ex, ey)):
                    segments.append(((float(sx), float(sy)), (float(ex), float(ey))))
        return segments

    async def _plan_place(self, binding_id: str, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        if any(k not in op for k in ("library_uuid", "device_uuid", "x", "y")):
            raise EdaError("INVALID_ARGUMENT", "place_component requires library_uuid, device_uuid, x, and y")
        if any(not math.isfinite(op[k]) or abs(op[k]) > 1_000_000 for k in ("x", "y")):
            raise EdaError("INVALID_ARGUMENT", "place_component requires finite x/y in native 0.01-inch units")
        rotation = op.get("rotation", 0)
        if rotation not in {0, 90, 180, 270} or int(rotation) != rotation:
            raise EdaError("INVALID_ARGUMENT", "place_component rotation must be 0, 90, 180, or 270 degrees")
        rotation = int(rotation)
        mirror = op.get("mirror", False)
        designator = op.get("designator")
        if designator is not None:
            if not DESIGNATOR_RE.fullmatch(designator):
                raise EdaError("INVALID_ARGUMENT", "Invalid schematic designator format")
            existing_designators = {c.get("designator") for c in baseline["snapshot"]["components"]}
            nl = json.loads(baseline["snapshot"]["netlist"])
            existing_designators.update(c.get("props", {}).get("Designator") for c in (nl.get("components") or {}).values())
            if designator in existing_designators:
                raise EdaError("TARGET_MISMATCH", "Requested designator already exists in the schematic/netlist")
        _validate_business_properties(op.get("properties"), required=False)

        # Force real library readback bound to this session; reject guessed IDs.
        lib_read = await self.sessions.read(binding_id, "inspect_library_device",
                                            {"device_id": op["device_uuid"], "library_id": op["library_uuid"]})
        if baseline.get("live_revision") and lib_read.get("revision") and lib_read["revision"] != baseline["live_revision"]:
            raise EdaError("SOURCE_CHANGED", "Source revision changed during library readback")
        device = lib_read.get("device")
        geometry = lib_read.get("geometry")
        if (not isinstance(device, dict) or device.get("uuid") != op["device_uuid"]
                or device.get("libraryUuid") != op["library_uuid"] or not isinstance(device.get("name"), str)
                or not device["name"]):
            raise EdaError("TARGET_MISMATCH", "Real library readback did not match requested library_uuid/device_uuid")
        eligibility = placement_eligibility(device, geometry)
        if not eligibility["eligible"]:
            raise EdaError("UNSUPPORTED_CAPABILITY", "; ".join(eligibility["reasons"]))

        symbol = device["association"]["symbol"]
        footprint = device["association"].get("footprint")
        expected_pins = []
        for pin in eligibility["pins"]:
            px, py = transform_pin(pin["x"], pin["y"], op["x"], op["y"], rotation, mirror)
            expected_pins.append({"pinNumber": pin["pinNumber"], "pinName": pin["pinName"],
                                  "x": px, "y": py, "side": pin["side"]})

        # Ensure baseline netlist is certifiable and placement does not collide with existing pins or wires.
        normalize_netlist(baseline["snapshot"]["netlist"], target, baseline["snapshot"]["components"])
        existing_pins = [(float(p["x"]), float(p["y"]))
                         for c in baseline["snapshot"]["components"] for p in c.get("pins", [])]
        existing_segments = self._existing_wire_segments(baseline["atoms"], target)
        for pin in expected_pins:
            pt = (float(pin["x"]), float(pin["y"]))
            if any(_pt_close(pt, ep) for ep in existing_pins):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Placement pin collides with an existing schematic pin")
            if any(_point_on_orth_segment(pt, a, b) for a, b in existing_segments):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Placement pin lands on an existing schematic wire")

        footprint_source = (f"{footprint['uuid']}|{footprint['libraryUuid']}"
                            if isinstance(footprint, dict) and footprint.get("uuid") and footprint.get("libraryUuid") else None)
        meta = {
            "device_name": device["name"],
            "device_source": f"{device['uuid']}|{device['libraryUuid']}",
            "symbol_source": f"{symbol['uuid']}|{symbol['libraryUuid']}",
            "footprint_source": footprint_source,
            "sub_part_name": eligibility["sub_part_name"],
            "expected_pins": expected_pins,
            "rotation": rotation,
            "mirror": mirror,
        }
        expected_diff = {
            "action": "place_component",
            "page": target.document_id,
            "device": {
                "library_uuid": device["libraryUuid"],
                "device_uuid": device["uuid"],
                "name": device["name"],
                "symbol_uuid": symbol["uuid"],
                "symbol_library_uuid": symbol["libraryUuid"],
                "footprint_uuid": footprint["uuid"] if footprint_source else None,
                "footprint_library_uuid": footprint["libraryUuid"] if footprint_source else None,
                "sub_part_name": eligibility["sub_part_name"],
            },
            "placement": {
                "x": op["x"], "y": op["y"], "units": "0.01_inch", "y_axis_direction": "up",
                "rotation": rotation, "mirror": mirror,
                "designator": designator or "auto_assigned",
                "properties": op.get("properties") or {},
            },
            "expected_pins": expected_pins,
            "allowed_new_atom_categories": [
                "COMPONENT (1 new atom in target SCH_PAGE)",
                "ATTR (child attributes with parentId == new component primitiveId)",
                "Optional project-library copies in target .esch2 matching exact source UUID|libraryUuid (DEVICE, SYMBOL, optional FOOTPRINT)",
            ],
            "existing_entities_modified": False,
            "risks": [
                "Non-project library devices import local SYMBOL/FOOTPRINT/DEVICE copies into the schematic file",
                "Unique ID (gge<N>) and auto-assigned designator (when omitted) are allocated by JLCEDA Source",
            ],
            "metadata_policy": "Document writer clocks/client/user and drawing update timestamps may refresh; identity/type and unknown header extensions remain checked",
        }
        return meta, expected_diff

    async def _plan_connect(self, binding_id: str, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        from_ref = op.get("from_pin")
        to_ref = op.get("to_pin")
        if not isinstance(from_ref, dict) or not isinstance(to_ref, dict):
            raise EdaError("INVALID_ARGUMENT", "connect_pins requires explicit from_pin and to_pin endpoint references")
        if from_ref.get("page") and to_ref.get("page") and from_ref["page"] != to_ref["page"]:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Cross-page connect_pins is not certified; both pins must belong to the bound page")
        for ref in (from_ref, to_ref):
            if ref.get("page") and ref["page"] != target.document_id:
                raise EdaError("TARGET_MISMATCH", "Pin page does not match the bound schematic document")

        requested_net = op.get("net")
        if requested_net is not None:
            if not NET_NAME_RE.fullmatch(requested_net):
                raise EdaError("INVALID_ARGUMENT", "Net name must be 1-128 valid non-auto characters (cannot start with $)")
        strategy = op.get("strategy") or "auto"
        waypoints = op.get("waypoints")
        if waypoints is not None and strategy == "net_label":
            raise EdaError("INVALID_ARGUMENT", "waypoints cannot be combined with strategy=net_label")

        components = baseline["snapshot"]["components"]
        endpoints = normalize_netlist(baseline["snapshot"]["netlist"], target, components)
        net_by_key = {(e["page"], e["component"], e["pin"], e["unit"]): e["net"] for e in endpoints}

        pin_geom_cache: dict[str, list[dict]] = {}
        for cid in dict.fromkeys((from_ref["component_id"], to_ref["component_id"])):
            matches = [c for c in components if c["primitiveId"] == cid]
            if len(matches) != 1 or not matches[0].get("properties", {}).get("Unique ID"):
                raise EdaError("TARGET_MISMATCH", f"Referenced electrical component {cid} does not exist on the bound page")
            comp = matches[0]
            unique = comp["properties"]["Unique ID"]
            if ("Multi-Part Group" in comp["properties"]
                    or sum(c.get("properties", {}).get("Unique ID") == unique for c in components) != 1):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Multi-part/group component pin wiring is not certified")
            pin_read = await self.sessions.read(binding_id, "inspect_pins", {"component_id": cid})
            if baseline.get("live_revision") and pin_read.get("revision") and pin_read["revision"] != baseline["live_revision"]:
                raise EdaError("SOURCE_CHANGED", "Source revision changed during real pin geometry readback")
            pins = pin_read.get("pins")
            if not isinstance(pins, list) or not pins:
                raise EdaError("UNSUPPORTED_CAPABILITY", "Real pin geometry readback is unavailable for target component")
            pin_geom_cache[cid] = pins

        def resolve(ref: dict) -> tuple[dict, dict, tuple[str, str, str, str], str]:
            comp = next(c for c in components if c["primitiveId"] == ref["component_id"])
            unit = comp.get("subPartName") or "1"
            if ref.get("unit") and ref["unit"] != unit:
                raise EdaError("TARGET_MISMATCH", "Specified component unit/subPartName does not match bound component")
            comp_pins = [p for p in comp.get("pins", []) if p.get("pinNumber") == ref["pin"]]
            geom_pins = [p for p in pin_geom_cache[ref["component_id"]] if p.get("pinNumber") == ref["pin"]]
            if not comp_pins or not geom_pins:
                raise EdaError("TARGET_MISMATCH", f"Pin {ref['pin']} does not exist on component {ref['component_id']}")
            if len(comp_pins) > 1 or len(geom_pins) > 1:
                raise EdaError("UNSUPPORTED_CAPABILITY", f"Ambiguous pin {ref['pin']} on component {ref['component_id']}")
            cp, gp = comp_pins[0], geom_pins[0]
            if not _pt_close((cp["x"], cp["y"]), (gp["x"], gp["y"])):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Component Source pin coordinate disagrees with pin geometry readback")
            key = (target.document_id, comp["primitiveId"], ref["pin"], unit)
            if key not in net_by_key:
                raise EdaError("UNSUPPORTED_CAPABILITY", "Target pin is missing from authoritative SCH_Netlist")
            return comp, gp, key, net_by_key[key]

        comp_a, gp_a, key_a, net_a = resolve(from_ref)
        comp_b, gp_b, key_b, net_b = resolve(to_ref)
        if key_a == key_b:
            raise EdaError("INVALID_ARGUMENT", "Cannot connect a pin to itself")
        if _pt_close((gp_a["x"], gp_a["y"]), (gp_b["x"], gp_b["y"])):
            raise EdaError("INVALID_ARGUMENT", "Target pins share identical coordinates")

        # Net conflict and unnamed-net safety rules.
        if net_a and net_b:
            if net_a == net_b:
                raise EdaError("INVALID_ARGUMENT", f"Endpoints are already connected on authoritative net {net_a}")
            raise EdaError("UNSUPPORTED_CAPABILITY", f"Endpoints belong to conflicting existing nets ({net_a} vs {net_b})")
        existing_net = net_a or net_b
        if existing_net.startswith("$"):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Connecting to an unnamed auto-generated net ($...) is not certified")
        if existing_net and requested_net and requested_net.upper() != existing_net.upper():
            raise EdaError("UNSUPPORTED_CAPABILITY", f"Requested net {requested_net} conflicts with existing authoritative net {existing_net}")
        effective_net = existing_net or requested_net

        # Collect collision obstacles across the page.
        target_coords = [(float(gp_a["x"]), float(gp_a["y"])), (float(gp_b["x"]), float(gp_b["y"]))]
        other_pins = []
        for comp in components:
            for pin in comp.get("pins", []):
                pt = (float(pin["x"]), float(pin["y"]))
                if any(_pt_close(pt, tc) for tc in target_coords):
                    continue
                other_pins.append(pt)
        existing_segments = self._existing_wire_segments(baseline["atoms"], target)

        chosen_strategy = strategy
        planned_wires: list[dict] = []
        if strategy == "net_label" or (strategy == "auto" and existing_net and waypoints is None):
            if not effective_net:
                raise EdaError("INVALID_ARGUMENT", "net_label strategy requires an explicit net name when both pins are unconnected")
            chosen_strategy = "net_label"
            targets_needing_stub = []
            if not net_a:
                targets_needing_stub.append(gp_a)
            if not net_b:
                targets_needing_stub.append(gp_b)
            added_segs: list[tuple[tuple[float, float], tuple[float, float]]] = []
            for gp in targets_needing_stub:
                stub = _plan_stub_wire(gp, other_pins, existing_segments + added_segs)
                if stub is None:
                    raise EdaError("UNSUPPORTED_CAPABILITY", "No collision-free net-label stub placement available at target pin")
                added_segs.append(((stub[0][0], stub[0][1]), (stub[1][0], stub[1][1])))
                planned_wires.append({"line": stub, "net": effective_net})
        else:
            chosen_strategy = "wire"
            route = _plan_orthogonal_wire(gp_a, gp_b, other_pins, existing_segments, waypoints=waypoints)
            if route is not None:
                spec = {"line": route}
                if effective_net:
                    spec["net"] = effective_net
                planned_wires.append(spec)
            elif strategy == "auto" and effective_net:
                chosen_strategy = "net_label"
                added_segs = []
                for gp, existing in ((gp_a, net_a), (gp_b, net_b)):
                    if existing:
                        continue
                    stub = _plan_stub_wire(gp, other_pins, existing_segments + added_segs)
                    if stub is None:
                        raise EdaError("UNSUPPORTED_CAPABILITY", "No collision-free wire route or net-label stub found between endpoints")
                    added_segs.append(((stub[0][0], stub[0][1]), (stub[1][0], stub[1][1])))
                    planned_wires.append({"line": stub, "net": effective_net})
            else:
                raise EdaError("UNSUPPORTED_CAPABILITY", "No collision-free orthogonal wire route found; supply explicit waypoints or net_label strategy with a net name")

        existing_members = ([e for e in endpoints if effective_net and e["net"].upper() == effective_net.upper()]
                            if effective_net else [])
        meta = {
            "strategy": chosen_strategy,
            "wires": planned_wires,
            "from_key": list(key_a),
            "to_key": list(key_b),
            "expected_net": effective_net.upper() if effective_net else None,
        }
        expected_diff = {
            "action": "connect_pins",
            "page": target.document_id,
            "strategy": chosen_strategy,
            "from_endpoint": {"component_id": comp_a["primitiveId"], "designator": comp_a["designator"],
                              "pin": from_ref["pin"], "unit": key_a[3], "x": gp_a["x"], "y": gp_a["y"],
                              "side": gp_a.get("side"), "current_net": net_a},
            "to_endpoint": {"component_id": comp_b["primitiveId"], "designator": comp_b["designator"],
                            "pin": to_ref["pin"], "unit": key_b[3], "x": gp_b["x"], "y": gp_b["y"],
                            "side": gp_b.get("side"), "current_net": net_b},
            "planned_net": effective_net or "auto_assigned_by_netlist",
            "existing_net_members": existing_members,
            "planned_wires": planned_wires,
            "units": "0.01_inch",
            "y_axis_direction": "up",
            "allowed_new_atom_categories": [
                f"WIRE ({len(planned_wires)} new wire group(s) in target SCH_PAGE)",
                "LINE (exact planned orthogonal segments bound to new WIRE group(s))",
                "ATTR (key=NET bound to new WIRE group when net is named)",
            ],
            "existing_entities_modified": False,
            "post_save_authority": "Official eda.sch_Netlist.getNetlist('JLCEDA') pinInfoMap connectivity verification",
            "risks": [
                "Net names may be normalized to uppercase by JLCEDA canvas settings",
                "Run easyeda_check_design / easyeda_review_design separately for post-edit DRC delta",
            ],
            "metadata_policy": "Document writer clocks/client/user and drawing update timestamps may refresh; identity/type and unknown header extensions remain checked",
        }
        return meta, expected_diff

    async def _plan_pcb_move(self, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        if target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "move_pcb_component requires a bound PCB document")
        if any(k not in op for k in ("component_id", "x", "y")):
            raise EdaError("INVALID_ARGUMENT", "move_pcb_component requires component_id, x, and y")
        if any(not math.isfinite(op[k]) for k in ("x", "y")):
            raise EdaError("INVALID_ARGUMENT", "move_pcb_component requires finite x/y coordinates")
        unit = op.get("unit") or "mil"
        if unit == "mm":
            x_mil_dec = mm_to_mil_decimal(op["x"])
            y_mil_dec = mm_to_mil_decimal(op["y"])
            x_mm_str = format_decimal(Decimal(str(op["x"])), 6)
            y_mm_str = format_decimal(Decimal(str(op["y"])), 6)
            x_mil = round(float(x_mil_dec), 4)
            y_mil = round(float(y_mil_dec), 4)
        else:
            x_mil_dec = Decimal(str(op["x"]))
            y_mil_dec = Decimal(str(op["y"]))
            x_mm_str = format_decimal(mil_to_mm_decimal(x_mil_dec), 6)
            y_mm_str = format_decimal(mil_to_mm_decimal(y_mil_dec), 6)
            x_mil = float(op["x"])
            y_mil = float(op["y"])
        if abs(x_mil) > 1_000_000 or abs(y_mil) > 1_000_000:
            raise EdaError("INVALID_ARGUMENT", "Target PCB coordinates exceed safe bounds")

        cid = op["component_id"]
        comps = [c for c in baseline["snapshot"].get("components") or [] if c["primitiveId"] == cid]
        if len(comps) != 1:
            raise EdaError("TARGET_MISMATCH", f"PCB component {cid} was not found uniquely on the bound board")
        comp = comps[0]
        _, raw_comp, _ = _direct_component(baseline["atoms"], target, cid)

        # Safety Guard 1: Refuse locked PCB components.
        if comp.get("locked") is True or raw_comp.get("locked") is True:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Locked PCB component cannot be moved; unlock explicitly before editing")

        # Safety Guard 2: Refuse components with connected copper tracks/arcs/vias on any pad.
        pins = comp.get("pins") or []
        if any(p.get("connectedPrimitives") for p in pins):
            raise EdaError("UNSUPPORTED_CAPABILITY", "PCB component has connected copper tracks/vias; moving would break routing")
        # Cross-check copper track endpoints against pad centers on matching layer.
        for p in pins:
            px, py, pl = float(p["x"]), float(p["y"]), p.get("layer")
            for track in (*(baseline["snapshot"].get("lines") or []), *(baseline["snapshot"].get("arcs") or [])):
                tl = track.get("layer")
                if pl != 12 and tl != 12 and tl != pl:
                    continue
                if (math.hypot(px - float(track["startX"]), py - float(track["startY"])) <= 0.5
                        or math.hypot(px - float(track["endX"]), py - float(track["endY"])) <= 0.5):
                    raise EdaError("UNSUPPORTED_CAPABILITY", "PCB component pad touches a copper track endpoint; moving would break routing")

        # Safety Guard 3: Validate board outline containment when a closed outline exists.
        outline_geom = extract_outline_geometry(baseline["snapshot"].get("outlines") or [])
        inside_outline = point_in_closed_polygons(x_mil, y_mil, outline_geom["closed_polygons"], outline_geom["segments"])
        if inside_outline is False:
            raise EdaError("INVALID_ARGUMENT", "Target PCB coordinates lie outside the closed board outline")

        cur_x, cur_y = float(comp["x"]), float(comp["y"])
        cur_rot = normalize_pcb_angle(comp.get("rotation", 0))
        cur_layer = int(comp.get("layer", 1))
        if cur_layer not in {1, 2}:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Only Top (1) and Bottom (2) PCB component placement layers are certified")
        target_rot = normalize_pcb_angle(op["rotation"]) if "rotation" in op else cur_rot
        target_layer = normalize_pcb_layer(op["layer"]) if "layer" in op else cur_layer

        if (math.isclose(x_mil, cur_x, abs_tol=1e-4) and math.isclose(y_mil, cur_y, abs_tol=1e-4)
                and math.isclose(target_rot, cur_rot, abs_tol=1e-4) and target_layer == cur_layer):
            raise EdaError("INVALID_ARGUMENT", "Target pose is identical to the current PCB component pose")

        expected_pads = []
        for p in pins:
            nx, ny = transform_pcb_pad(p["x"], p["y"], cur_x, cur_y, cur_rot, cur_layer, x_mil, y_mil, target_rot, target_layer)
            old_pl = int(p.get("layer", cur_layer))
            new_pl = old_pl if old_pl not in {1, 2} else target_layer
            expected_pads.append({
                "primitiveId": p["primitiveId"],
                "padNumber": str(p.get("padNumber", "")),
                "net": str(p.get("net", "")),
                "layer": new_pl,
                "x": round(nx, 4),
                "y": round(ny, 4),
                "x_mm": format_decimal(mil_to_mm_decimal(nx), 4),
                "y_mm": format_decimal(mil_to_mm_decimal(ny), 4),
            })

        meta = {
            "component_id": cid,
            "designator": comp.get("designator", ""),
            "target_x_mil": x_mil,
            "target_y_mil": y_mil,
            "target_rotation": target_rot,
            "target_layer": target_layer,
            "expected_pads": expected_pads,
        }
        expected_diff = {
            "action": "move_pcb_component",
            "pcb": target.document_id,
            "component_id": cid,
            "designator": comp.get("designator", ""),
            "input_unit": unit,
            "units": {"native": "mil", "mm_per_mil": "0.0254", "angle": "degrees_ccw"},
            "before": {
                "x_mil": cur_x, "y_mil": cur_y,
                "x_mm": format_decimal(mil_to_mm_decimal(cur_x), 6),
                "y_mm": format_decimal(mil_to_mm_decimal(cur_y), 6),
                "rotation": cur_rot, "layer": cur_layer,
            },
            "after": {
                "x_mil": x_mil, "y_mil": y_mil,
                "x_mil_exact": format_decimal(x_mil_dec, 6),
                "y_mil_exact": format_decimal(y_mil_dec, 6),
                "x_mm": x_mm_str, "y_mm": y_mm_str,
                "rotation": target_rot, "layer": target_layer,
            },
            "expected_pads": expected_pads,
            "safety_guards": {
                "locked": False,
                "connected_copper_count": 0,
                "board_outline_checked": outline_geom["closed_polygon_count"] > 0,
                "inside_board_outline": inside_outline,
            },
            "metadata_policy": "Only target PCB COMPONENT pose/layer, child ATTR pose/layer/mirror, and PCB DOCHEAD timestamps may update",
        }
        return meta, expected_diff

    async def _plan_pcb_sync(self, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        if target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "sync_schematic_to_pcb requires a bound PCB document")
        board = baseline["snapshot"].get("board") or {}
        schematic_uuid = board.get("schematicUuid")
        if not schematic_uuid:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Bound PCB is not associated with a schematic in a Board")
        raw_sch, reason = self.sessions.native.fresh_schematic_netlist(target)
        if raw_sch is None:
            code = "SOURCE_CHANGED" if reason and "changed on disk" in reason else "UNSUPPORTED_CAPABILITY"
            raise EdaError(code, reason or "Authoritative schematic netlist is required before sync_schematic_to_pcb")
        parity_before = compare_schematic_pcb_parity(raw_sch, baseline["snapshot"], project_id=target.project_id)
        pcb_by_uid = {c.get("uniqueId"): c for c in baseline["snapshot"].get("components") or [] if c.get("uniqueId")}
        preserved = {}
        for item in parity_before["matched_components"]:
            uid = item["unique_id"]
            c = pcb_by_uid[uid]
            preserved[uid] = {
                "primitiveId": c["primitiveId"],
                "designator": c.get("designator", ""),
                "x": float(c["x"]),
                "y": float(c["y"]),
                "rotation": normalize_pcb_angle(c.get("rotation", 0)),
                "layer": int(c.get("layer", 1)),
            }
        meta = {
            "schematic_uuid": schematic_uuid,
            "schematic_name": board.get("schematicName"),
            "schematic_netlist_raw": raw_sch if isinstance(raw_sch, str) else json.dumps(raw_sch, sort_keys=True),
            "parity_before_status": parity_before["status"],
            "preserved_components": preserved,
        }
        expected_diff = {
            "action": "sync_schematic_to_pcb",
            "pcb": target.document_id,
            "schematic_uuid": schematic_uuid,
            "schematic_name": board.get("schematicName"),
            "already_in_sync": parity_before["status"] == "matched",
            "parity_before": parity_before,
            "preserved_existing_components": sorted(preserved),
            "board_outline": board_outline_summary(baseline["snapshot"].get("outlines") or []),
            "post_save_authority": "Authoritative eda.sch_Netlist parity + fresh disk .epcb2 COMPONENT/ATTR/PAD_NET verification",
            "metadata_policy": "Only target .epcb2 COMPONENT/ATTR/PAD_NET/NET/FOOTPRINT_NET/DOCHEAD and newly imported SYMBOL/FOOTPRINT/DEVICE scopes may change",
        }
        return meta, expected_diff

    async def preview(self, binding_id: str, operation: ChangeOperation) -> dict:
        target = self.sessions.target(binding_id)
        if target.transport == "gateway":
            raise EdaError(
                "UNSUPPORTED_CAPABILITY",
                "Gateway compatibility track currently allows read-only diagnosis and review only; "
                "design writes require host-certified persistence barriers on V3.2+/web targets before unlocking",
            )
        self._fence(target)
        for identifier, previous in list(self.plans.items()):
            if previous.state in {"verified", "rejected"} or (previous.state == "previewed" and self.clock() >= previous.deadline):
                del self.plans[identifier]
        if len(self.plans) >= 16:
            raise EdaError("RESULT_TOO_LARGE", "Active preview limit reached; settle or expire existing changes")
        op = operation.model_dump(exclude_none=True)
        action = op["action"]
        caps = await self.sessions.native.write_capabilities(target)
        if caps.get(action) is not True:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Requested action was not capability-probed")
        if set(op) - ALLOWED_ACTION_FIELDS[action]:
            raise EdaError("INVALID_ARGUMENT", f"Unsupported operation fields for {action}")
        baseline = await self._capture(binding_id)
        meta: dict = {}
        if action in {"set_component_properties", "move_component"}:
            if not op.get("component_id"):
                raise EdaError("INVALID_ARGUMENT", f"{action} requires component_id")
            component = [c for c in baseline["snapshot"]["components"] if c["primitiveId"] == op["component_id"]]
            if len(component) != 1 or not component[0].get("properties", {}).get("Unique ID"):
                raise EdaError("TARGET_MISMATCH", "Exactly one real electrical component must be selected")
            unique = component[0]["properties"]["Unique ID"]
            if ("Multi-Part Group" in component[0]["properties"] or
                    sum(c.get("properties", {}).get("Unique ID") == unique for c in baseline["snapshot"]["components"]) != 1):
                raise EdaError("UNSUPPORTED_CAPABILITY", "V1 multipart/group propagation is not certified")
            _, raw_component, raw_attributes = _direct_component(baseline["atoms"], target, op["component_id"])
            c = component[0]
            if (raw_component.get("yAxisDirection") != "up" or raw_component.get("partId") != c["subPartName"]
                    or raw_component.get("x") != c["x"] or raw_component.get("y") != c["y"]
                    or raw_component.get("rotation") != c["rotation"] or raw_component.get("isMirror") != c["mirror"]):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Target Source/disk identity or coordinate convention is not certified")
            if any((a.get("x") is not None or a.get("y") is not None) and a.get("yAxisDirection") != "up" for a in raw_attributes.values()):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Target attribute coordinate convention is not certified")
            endpoints = normalize_netlist(baseline["snapshot"]["netlist"], target, component)
            if action == "set_component_properties":
                _validate_business_properties(op.get("properties"), required=True)
                props = op["properties"]
                if any(sum(a.get("key") == key for a in raw_attributes.values()) > 1 for key in props):
                    raise EdaError("UNSUPPORTED_CAPABILITY", "Duplicate target attribute keys need a certified resolver")
            else:
                if any(k not in op or not math.isfinite(op[k]) or abs(op[k]) > 1_000_000 for k in ("x", "y")):
                    raise EdaError("INVALID_ARGUMENT", "Move requires finite x/y in native 0.01-inch units")
                if not component[0].get("pins"):
                    raise EdaError("UNSUPPORTED_CAPABILITY", "Move requires certified nonempty real pin membership")
                if any(e["net"] for e in endpoints):
                    raise EdaError("UNSUPPORTED_CAPABILITY", "V1 move is certified only for disconnected components; no implicit wire rerouting")
            expected_diff = {
                "component_id": op["component_id"], "action": action,
                "fields": op.get("properties") or {"x": op.get("x"), "y": op.get("y")},
                "materialized_effective_properties": component[0]["properties"] if action == "set_component_properties" else {},
                "metadata_policy": "Document writer clocks/client/user and drawing update timestamps may refresh; identity/type and unknown header extensions remain checked",
            }
        elif action == "place_component":
            meta, expected_diff = await self._plan_place(binding_id, target, op, baseline)
        elif action == "connect_pins":
            meta, expected_diff = await self._plan_connect(binding_id, target, op, baseline)
        elif action == "move_pcb_component":
            meta, expected_diff = await self._plan_pcb_move(target, op, baseline)
        elif action == "sync_schematic_to_pcb":
            meta, expected_diff = await self._plan_pcb_sync(target, op, baseline)
        elif action == "route_pcb_net":
            meta, expected_diff = await self._plan_pcb_route(target, op, baseline)
        elif action == "pour_pcb_copper":
            meta, expected_diff = await self._plan_pcb_pour(target, op, baseline)
        elif action == "rip_pcb_net":
            meta, expected_diff = await self._plan_pcb_rip(target, op, baseline)
        else:
            meta, expected_diff = await self._plan_pcb_rollback(target, op, baseline)

        self._fence(target)  # a different invocation may have become uncertain during preview reads
        preview = ChangePreview(preview_id=str(uuid.uuid4()), target=target, target_digest=digest(target.model_dump()),
            base_revision=baseline["revision"], operations_hash=digest(op),
            expires_at=datetime.fromtimestamp(time.time() + self.ttl, timezone.utc).isoformat())
        self.plans[preview.preview_id] = Plan(preview, op, baseline, self.clock() + self.ttl,
                                              meta=meta, meta_hash=digest(meta))
        return {**preview.model_dump(), "operation": op, "expected_difference": expected_diff,
                "source_modified": False, "confirmation_required": True}

    async def _plan_pcb_route(self, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        if target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "route_pcb_net requires a bound PCB document")
        net = op.get("net")
        if not net:
            raise EdaError("INVALID_ARGUMENT", "route_pcb_net requires a target net name")
        verify_mode = op.get("verify_mode") or "refuse"
        commit = op.get("commit", True)
        planned = plan_pcb_route(
            baseline["snapshot"],
            net=net,
            from_pad=op.get("from_pad"),
            to_pad=op.get("to_pad"),
            advice=op.get("advice"),
        )
        if not planned["ok"]:
            sr = planned["stuck_report"]
            raise EdaError("ROUTING_STUCK", sr["summary"], details={"stuck_report": sr})
        meta = {
            "net": net,
            "lines": planned["lines"],
            "vias": planned["vias"],
            "connections": planned["connections"],
            "verify_mode": verify_mode,
            "commit": bool(commit),
            "constraints": planned["constraints"],
        }
        expected_diff = {
            "action": "route_pcb_net",
            "pcb": target.document_id,
            "net": net,
            "verify_mode": verify_mode,
            "commit": bool(commit),
            "planned_line_count": planned["total_line_count"],
            "planned_via_count": planned["total_via_count"],
            "planned_length_mm": planned["total_length_mm"],
            "planned_length_mil": planned["total_length_mil"],
            "nodes_expanded": planned["total_nodes_expanded"],
            "connections": planned["connections"],
            "planned_lines": planned["lines"],
            "planned_vias": planned["vias"],
            "constraints": planned["constraints"],
            "preexisting_copper_modified": False,
            "post_apply_gate": "Native eda.pcb_Drc.checkDetailed baseline Delta (auto-refuse and rollback on any introduced violation when verify_mode='refuse')",
            "metadata_policy": "Only newly created LINE/VIA atoms and PCB DOCHEAD/NET metadata may change; pre-existing copper and components remain untouched",
        }
        return meta, expected_diff

    async def _plan_pcb_pour(self, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        if target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "pour_pcb_copper requires a bound PCB document")
        if not op.get("net") or "layer" not in op:
            raise EdaError("INVALID_ARGUMENT", "pour_pcb_copper requires net and layer")
        verify_mode = op.get("verify_mode") or "refuse"
        commit = op.get("commit", True)
        planned = plan_pcb_pour(
            baseline["snapshot"],
            net=op["net"],
            layer=op["layer"],
            inset_mm=op.get("inset_mm", 0.5),
            polygon_mm=op.get("polygon_mm"),
            fill_method=op.get("fill_method", "solid"),
            preserve_silos=op.get("preserve_silos", False),
            pour_name=op.get("pour_name"),
            pour_priority=op.get("pour_priority", 1),
            line_width_mm=op.get("line_width_mm", 0.254),
        )
        meta = {
            **planned,
            "verify_mode": verify_mode,
            "commit": bool(commit),
            "constraints": {
                "layer": planned["layer"], "inset_mm": planned["inset_mm"],
                "fill_method": planned["fill_method"], "preserve_silos": planned["preserve_silos"],
                "line_width_mm": planned["line_width_mm"],
            },
        }
        expected_diff = {
            "action": "pour_pcb_copper",
            "pcb": target.document_id,
            "net": planned["net"],
            "layer": planned["layer"],
            "boundary_source": planned["boundary_source"],
            "inset_mm": planned["inset_mm"],
            "bbox_mm": planned["bbox_mm"],
            "polygon_vertices_mm": planned["polygon_vertices_mm"],
            "fill_method": planned["fill_method"],
            "preserve_silos": planned["preserve_silos"],
            "pour_name": planned["pour_name"],
            "pour_priority": planned["pour_priority"],
            "line_width_mm": planned["line_width_mm"],
            "same_net_copper_present_on_layer": planned["same_net_copper_present_on_layer"],
            "warnings": planned["warnings"],
            "verify_mode": verify_mode,
            "commit": bool(commit),
            "preexisting_copper_modified": False,
            "post_apply_gate": "Headless rebuildCopperRegionsByLayer + native eda.pcb_Drc.checkDetailed baseline Delta (auto-refuse and rollback on any introduced violation when verify_mode='refuse')",
            "metadata_policy": "Only newly created POUR/POURED atoms (and same-layer POURED cache) plus PCB DOCHEAD/NET metadata may change",
        }
        return meta, expected_diff

    async def _plan_pcb_rip(self, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        if target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "rip_pcb_net requires a bound PCB document")
        net = op.get("net")
        if not net:
            raise EdaError("INVALID_ARGUMENT", "rip_pcb_net requires a target net name")
        history = self._ensure_routing_history(target, baseline["snapshot"], baseline["revision"])
        rip = history.plan_rip(net, baseline["snapshot"], include_pours=op.get("include_pours", True))
        expected_diff = {
            "action": "rip_pcb_net",
            "pcb": target.document_id,
            "net": net,
            "from_state_id": rip["parent_state_id"],
            "delete_line_ids": rip["delete_line_ids"],
            "delete_via_ids": rip["delete_via_ids"],
            "delete_pour_ids": rip["delete_pour_ids"],
            "preexisting_copper_protected": True,
            "protected_preexisting_counts": {
                "lines": len(history.preexisting_line_ids),
                "vias": len(history.preexisting_via_ids),
                "pours": len(history.preexisting_pour_ids),
            },
            "metadata_policy": "Only session-tracked copper primitives on this net are removed; pre-existing board copper and locked primitives are strictly untouched",
        }
        return rip, expected_diff

    async def _plan_pcb_rollback(self, target: Target, op: dict, baseline: dict) -> tuple[dict, dict]:
        if target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "rollback_routing_state requires a bound PCB document")
        state_id = op.get("state_id")
        if not state_id:
            raise EdaError("INVALID_ARGUMENT", "rollback_routing_state requires a target state_id")
        history = self.routing_histories.get(self.key(target))
        if history is None:
            raise EdaError("TARGET_MISMATCH", "No routing session history exists for this PCB yet")
        rb = history.plan_rollback(state_id, baseline["snapshot"])
        expected_diff = {
            "action": "rollback_routing_state",
            "pcb": target.document_id,
            "from_state_id": rb["rolled_back_from"],
            "target_state_id": rb["target_state_id"],
            "delete_line_ids": rb["delete_line_ids"],
            "delete_via_ids": rb["delete_via_ids"],
            "delete_pour_ids": rb["delete_pour_ids"],
            "restore_line_count": len(rb["restore_lines"]),
            "restore_via_count": len(rb["restore_vias"]),
            "restore_pour_count": len(rb["restore_pours"]),
            "preexisting_copper_protected": True,
            "metadata_policy": "Only session-tracked copper primitives are removed or restored; pre-existing board copper and components are strictly untouched",
        }
        return rb, expected_diff

    def _plan(self, target, request: ApplyRequest) -> Plan:
        plan = self.plans.get(request.preview_id)
        if not plan or plan.preview.target != target or plan.preview.target_digest != request.target_digest or plan.preview.base_revision != request.base_revision:
            raise EdaError("TARGET_MISMATCH", "Preview target/revision/connection epoch does not match")
        if digest(plan.operation) != plan.preview.operations_hash or (plan.meta_hash and digest(plan.meta) != plan.meta_hash):
            raise EdaError("TARGET_MISMATCH", "Stored operation hash no longer matches preview")
        return plan

    def _mutate_payload(self, plan: Plan) -> dict:
        action = plan.operation["action"]
        if action in {"set_component_properties", "move_component"}:
            return plan.operation
        if action == "place_component":
            return {
                "action": "place_component",
                "library_uuid": plan.operation["library_uuid"],
                "device_uuid": plan.operation["device_uuid"],
                "device_name": plan.meta["device_name"],
                "x": plan.operation["x"],
                "y": plan.operation["y"],
                "rotation": plan.meta["rotation"],
                "mirror": plan.meta["mirror"],
                **({"designator": plan.operation["designator"]} if plan.operation.get("designator") else {}),
                **({"properties": plan.operation["properties"]} if plan.operation.get("properties") else {}),
            }
        if action == "connect_pins":
            return {"action": "connect_pins", "wires": plan.meta["wires"]}
        if action == "move_pcb_component":
            return {
                "action": "move_pcb_component",
                "component_id": plan.meta["component_id"],
                "x": plan.meta["target_x_mil"],
                "y": plan.meta["target_y_mil"],
                "rotation": plan.meta["target_rotation"],
                "layer": plan.meta["target_layer"],
            }
        if action == "route_pcb_net":
            return {
                "action": "route_pcb_net",
                "net": plan.meta["net"],
                "lines": plan.meta["lines"],
                "vias": plan.meta["vias"],
                "verify_mode": plan.meta["verify_mode"],
                "commit": plan.meta["commit"],
            }
        if action == "pour_pcb_copper":
            return {
                "action": "pour_pcb_copper",
                "net": plan.meta["net"],
                "layer": plan.meta["layer"],
                "polygon_source": plan.meta["polygon_source"],
                "fill_method": plan.meta["fill_method"],
                "preserve_silos": plan.meta["preserve_silos"],
                "pour_name": plan.meta["pour_name"],
                "pour_priority": plan.meta["pour_priority"],
                "line_width_mil": plan.meta["line_width_mil"],
                "verify_mode": plan.meta["verify_mode"],
                "commit": plan.meta["commit"],
            }
        if action in {"rip_pcb_net", "rollback_routing_state"}:
            return {
                "action": action,
                "delete_line_ids": plan.meta["delete_line_ids"],
                "delete_via_ids": plan.meta["delete_via_ids"],
                "delete_pour_ids": plan.meta["delete_pour_ids"],
                "restore_lines": plan.meta.get("restore_lines") or [],
                "restore_vias": plan.meta.get("restore_vias") or [],
                "restore_pours": plan.meta.get("restore_pours") or [],
                "rebuild_layers": plan.meta.get("rebuild_layers") or [],
            }
        return {"action": "sync_schematic_to_pcb", "schematic_uuid": plan.meta["schematic_uuid"]}

    async def apply(self, binding_id: str, request: ApplyRequest) -> dict:
        guard("apply_change", mode=self.settings.mode, confirm=request.confirm)
        target = self.sessions.target(binding_id)
        if target.transport == "gateway":
            raise EdaError(
                "UNSUPPORTED_CAPABILITY",
                "Gateway compatibility track currently allows read-only diagnosis and review only; "
                "design writes require host-certified persistence barriers on V3.2+/web targets before unlocking",
            )
        async with self.write_admission, self.locks.setdefault(self.key(target), asyncio.Lock()):
            self._fence(target)
            plan = self._plan(target, request)
            if plan.state != "previewed" or self.clock() >= plan.deadline:
                raise EdaError("STALE_PREVIEW", "Preview is expired or already consumed")
            current = await self._capture(binding_id)
            if current["revision"] != plan.preview.base_revision:
                raise EdaError("SOURCE_CHANGED", "Source revision changed since preview; no write was sent")
            caps = await self.sessions.native.write_capabilities(target)
            if caps.get(plan.operation["action"]) is not True:
                raise EdaError("UNSUPPORTED_CAPABILITY", "Requested action capability is no longer available")
            if self.clock() >= plan.deadline or self.plans.get(request.preview_id) is not plan:
                raise EdaError("STALE_PREVIEW", "Preview expired during preflight; no write was sent")
            plan.state = "applying"
            try:
                result = await self.sessions.native.mutate(target, self._mutate_payload(plan), plan.baseline["snapshot"],
                                                          expires_at=plan.preview.expires_at)
            except EdaError as exc:
                if exc.code in {"TARGET_MISMATCH", "SOURCE_CHANGED", "STALE_PREVIEW"}:
                    plan.state = "rejected"
                    raise
                plan.state = "outcome_unknown"
                self.outcome_unknown = True
                self.fences[self.key(target)] = "OUTCOME_UNKNOWN"
                raise EdaError("OUTCOME_UNKNOWN", "Write may still execute; never retry automatically") from exc
            except BaseException as exc:
                plan.state = "outcome_unknown"
                self.outcome_unknown = True
                self.fences[self.key(target)] = "OUTCOME_UNKNOWN"
                raise EdaError("OUTCOME_UNKNOWN", "Write interrupted; never retry automatically") from exc

            action = plan.operation["action"]
            if action in {"route_pcb_net", "pour_pcb_copper"} and result.get("committed") is False:
                drc_delta = {
                    "drc_before": result.get("drcBefore"),
                    "drc_after": result.get("drcAfter"),
                    "introduced_violations": result.get("introducedViolations") or [],
                    "resolved_violations": result.get("resolvedViolations") or [],
                }
                conns = plan.meta.get("connections") or []
                from_pad = conns[0].get("from_pad") if conns else None
                to_pad = conns[0].get("to_pad") if conns else None
                stuck = (
                    build_drc_stuck_report(
                        plan.baseline["snapshot"],
                        net=plan.meta["net"],
                        from_pad=from_pad,
                        to_pad=to_pad,
                        introduced_violations=drc_delta["introduced_violations"],
                        constraints=plan.meta.get("constraints") or {},
                        action=action,
                    )
                    if result.get("wouldRefuse") or result.get("refused")
                    else None
                )
                if result.get("dryRun") is True:
                    plan.state = "verified"  # dry-run cleanly rolled back; no persistence fence
                    plan.baseline.clear()
                    return {
                        "ok": True,
                        "preview_id": request.preview_id,
                        "dry_run": True,
                        "committed": False,
                        "rolled_back": True,
                        "would_refuse": bool(result.get("wouldRefuse", False)),
                        "execution_status": "dry_run_rolled_back",
                        "persistence_status": "not_applicable",
                        "drc_delta": drc_delta,
                        **({"rebuilt_fill_count": result.get("rebuiltFillCount")} if action == "pour_pcb_copper" else {}),
                        **({"stuck_report": stuck} if stuck is not None else {}),
                    }
                plan.state = "rejected"
                plan.baseline.clear()
                assert stuck is not None
                raise EdaError(
                    "DRC_REFUSED",
                    stuck["summary"],
                    details={"rolled_back": True, "drc_delta": drc_delta, "stuck_report": stuck},
                )

            plan.state = "applied"
            plan.applied_result = result
            self.fences[self.key(target)] = "PERSISTENCE_UNVERIFIED"
            return {"ok": True, "preview_id": request.preview_id, "execution_status": "executed",
                    "persistence_status": "unverified", "verification_status": "pending", "result": result}

    def _record_routing_state(self, target: Target, plan: Plan, after_revision: str) -> dict:
        action = plan.operation["action"]
        if action not in {"route_pcb_net", "pour_pcb_copper", "rip_pcb_net", "rollback_routing_state"}:
            return {}
        history = self._ensure_routing_history(target, plan.baseline["snapshot"], plan.baseline["revision"])
        applied = plan.applied_result or {}
        if action == "route_pcb_net":
            state = history.record_added(
                action=action,
                revision=after_revision,
                summary={
                    "net": plan.meta["net"],
                    "added_lines": len(applied.get("createdLines") or []),
                    "added_vias": len(applied.get("createdVias") or []),
                },
                lines=applied.get("createdLines") or [],
                vias=applied.get("createdVias") or [],
            )
        elif action == "pour_pcb_copper":
            pour = applied.get("pour") or {}
            state = history.record_added(
                action=action,
                revision=after_revision,
                summary={
                    "net": plan.meta["net"],
                    "layer": plan.meta["layer"],
                    "pour_id": pour.get("primitiveId"),
                    "rebuilt_fill_count": applied.get("rebuiltFillCount", 0),
                },
                pours=[{
                    "primitiveId": pour["primitiveId"],
                    "net": plan.meta["net"],
                    "layer": plan.meta["layer"],
                    "polygon_source": plan.meta["polygon_source"],
                    "fill_method": plan.meta["fill_method"],
                    "preserve_silos": plan.meta["preserve_silos"],
                    "pour_name": plan.meta["pour_name"],
                    "pour_priority": plan.meta["pour_priority"],
                    "line_width_mil": plan.meta["line_width_mil"],
                }],
            )
        elif action == "rip_pcb_net":
            state = history.record_transition(
                action=action,
                parent_state_id=plan.meta["parent_state_id"],
                revision=after_revision,
                summary={
                    "net": plan.meta["net"],
                    "deleted_lines": len(plan.meta["delete_line_ids"]),
                    "deleted_vias": len(plan.meta["delete_via_ids"]),
                    "deleted_pours": len(plan.meta["delete_pour_ids"]),
                },
                deleted_item_keys=plan.meta["deleted_item_keys"],
                restored_items={},
            )
        else:
            restored_items: dict[str, dict] = {}
            restore_pours_by_key = {s["item_key"]: s for s in plan.meta.get("restore_pours") or []}
            for ln in applied.get("restoredLines") or []:
                k = ln["item_key"]
                restored_items[k] = {
                    "item_key": k, "kind": "line", "net": str(ln["net"]), "layer": int(ln["layer"]),
                    "primitive_id": ln["primitiveId"],
                    "geometry": {
                        "net": str(ln["net"]), "layer": int(ln["layer"]),
                        "startX": float(ln["startX"]), "startY": float(ln["startY"]),
                        "endX": float(ln["endX"]), "endY": float(ln["endY"]), "width": float(ln["width"]),
                    },
                }
            for v in applied.get("restoredVias") or []:
                k = v["item_key"]
                restored_items[k] = {
                    "item_key": k, "kind": "via", "net": str(v["net"]), "layer": None,
                    "primitive_id": v["primitiveId"],
                    "geometry": {
                        "net": str(v["net"]), "x": float(v["x"]), "y": float(v["y"]),
                        "holeDiameter": float(v["holeDiameter"]), "diameter": float(v["diameter"]),
                    },
                }
            for p in applied.get("restoredPours") or []:
                k = p["item_key"]
                spec = restore_pours_by_key[k]
                restored_items[k] = {
                    "item_key": k, "kind": "pour", "net": str(spec["net"]), "layer": int(spec["layer"]),
                    "primitive_id": p["primitiveId"],
                    "geometry": {k2: v2 for k2, v2 in spec.items() if k2 != "item_key"},
                }
            state = history.record_transition(
                action=action,
                parent_state_id=plan.meta["target_state_id"],
                revision=after_revision,
                summary={
                    "rolled_back_from": plan.meta["rolled_back_from"],
                    "target_state_id": plan.meta["target_state_id"],
                    "deleted_count": len(plan.meta["deleted_item_keys"]),
                    "restored_count": len(restored_items),
                },
                deleted_item_keys=plan.meta["deleted_item_keys"],
                restored_items=restored_items,
            )
        return {"routing_state_id": state.state_id, "routing_history_summary": history.export_view()}

    async def save(self, binding_id: str, request: ApplyRequest) -> dict:
        guard("save_and_verify", mode=self.settings.mode, confirm=request.confirm)
        target = self.sessions.target(binding_id)
        if target.transport == "gateway":
            raise EdaError(
                "UNSUPPORTED_CAPABILITY",
                "Gateway compatibility track currently allows read-only diagnosis and review only; "
                "save/reload persistence verification requires host-certified barriers on V3.2+/web targets before unlocking",
            )
        async with self.write_admission, self.locks.setdefault(self.key(target), asyncio.Lock()):
            if self.outcome_unknown:
                raise EdaError("OUTCOME_UNKNOWN", "An uncertain native write blocks save/reload too; no automatic retry")
            plan = self._plan(target, request)
            if plan.state != "applied" or self.fences.get(self.key(target)) == "OUTCOME_UNKNOWN":
                raise EdaError("PERSISTENCE_UNVERIFIED", "Only a known executed change may enter persistence verification")
            try:
                evidence = await self.sessions.native.persist(target)
                after = await self._capture(binding_id)  # no transport/parser cache exists
                details = _verify_snapshot(plan.baseline["snapshot"], after["snapshot"], plan)
                imported_scopes = _verify_disk(plan.baseline["atoms"], after["atoms"], plan)
                if "placed_component" in details:
                    details["placed_component"]["imported_library_scopes"] = imported_scopes
                if "sync_verified" in details:
                    details["sync_verified"]["imported_library_scopes"] = imported_scopes
                routing_meta = self._record_routing_state(target, plan, after["revision"])
            except BaseException as exc:
                plan.state = "persistence_unverified"
                self.fences[self.key(target)] = "PERSISTENCE_UNVERIFIED"
                raise EdaError("PERSISTENCE_UNVERIFIED", "Save/Barrier/reload/fresh whole-project verification is incomplete") from exc
            plan.state = "verified"
            plan.baseline.clear()  # settled plans must not retain whole-project snapshots
            self.fences.pop(self.key(target), None)
            return {"ok": True, "preview_id": request.preview_id, "execution_status": "executed", "verification_status": "verified",
                    "persistence_status": "verified", "engineering_check_status": "unavailable", "revision": after["revision"],
                    "stages": PersistenceState().stages, "evidence": evidence, **details, **routing_meta,
                    "scope": "Current local folder project atoms and fresh snapshot; not manufacturing sign-off"}


def save_and_verify(*, confirm: bool = False):
    """Legacy direct helper cannot bypass the manager or its preview binding."""
    guard("save_and_verify", confirm=confirm)
