"""Independent deterministic 2-layer PCB routing planner, open-connection diagnostics,
copper pour planner, structured Stuck Report builder, and immutable session routing history.

100% original Python implementation (no GPL/AGPL code). All board identifiers
(net names, designators, pad IDs) are handled strictly as JSON data values.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import heapq
import math
from typing import Any, Literal
from pydantic import Field, StrictBool, field_validator

from .models import EdaError, StrictModel
from .pcb import (
    _all_snapshot_pads,
    _point_to_segment_dist,
    board_outline_summary,
    extract_outline_geometry,
    point_in_closed_polygons,
    resolve_pcb_component,
)
from .transports.native128 import (
    format_decimal,
    mil_to_mm_decimal,
    mm_to_mil_decimal,
    normalize_pcb_layer,
)

SQRT2 = math.sqrt(2.0)
DEFAULT_TRACK_WIDTH_MM = 0.254  # 10 mil
DEFAULT_CLEARANCE_MM = 0.2032   # 8 mil (above JLCEDA default 6 mil / 0.152 mm)
DEFAULT_VIA_DIAMETER_MM = 0.6096  # 24 mil
DEFAULT_VIA_HOLE_MM = 0.3048      # 12 mil
DEFAULT_BOARD_MARGIN_MM = 0.30    # ~11.8 mil
DEFAULT_VIA_COST = 8.0
DEFAULT_WORK_BUDGET = 25_000
MAX_WORK_BUDGET = 100_000
MIN_WORK_BUDGET = 100
MAX_CONNECTIONS_PER_ROUTE = 8


def _mm_str(mil_val: float) -> str:
    return format_decimal(mil_to_mm_decimal(mil_val), 4)


def _to_mil(mm_val: float) -> float:
    return float(mm_to_mil_decimal(mm_val))


def _finite_number(value: Any, *, name: str, lo: float, hi: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name} must be a finite number")
    val = float(value)
    if val < lo or val > hi:
        raise ValueError(f"{name} must be in [{lo}, {hi}]")
    return val


class PcbPadRef(StrictModel):
    component_id: str | None = Field(default=None, min_length=1, max_length=512)
    pad_number: str | None = Field(default=None, min_length=1, max_length=128)
    pad_primitive_id: str | None = Field(default=None, min_length=1, max_length=512)


class AvoidRegion(StrictModel):
    min_x_mm: float = Field(strict=True)
    min_y_mm: float = Field(strict=True)
    max_x_mm: float = Field(strict=True)
    max_y_mm: float = Field(strict=True)
    layer: Literal["top", "bottom", "both", 1, 2] = "both"
    mode: Literal["hard", "soft"] = "hard"
    penalty: float = Field(default=6.0, strict=True)

    @field_validator("min_x_mm", "min_y_mm", "max_x_mm", "max_y_mm", mode="before")
    @classmethod
    def check_coord(cls, value):
        return _finite_number(value, name="avoid_region coord", lo=-10_000.0, hi=10_000.0)

    @field_validator("penalty", mode="before")
    @classmethod
    def check_penalty(cls, value):
        return _finite_number(value, name="penalty", lo=0.5, hi=500.0)

    @field_validator("layer", mode="before")
    @classmethod
    def check_layer(cls, value):
        if isinstance(value, bool):
            raise ValueError("layer must be 'top', 'bottom', 'both', 1, or 2")
        return value


class RoutingAdvice(StrictModel):
    preferred_layer: Literal["top", "bottom", 1, 2] | None = None
    allowed_layers: list[Literal["top", "bottom", 1, 2]] | None = None
    avoid_regions: list[AvoidRegion] | None = None
    via_cost: float = Field(default=DEFAULT_VIA_COST, strict=True)
    track_width_mm: float = Field(default=DEFAULT_TRACK_WIDTH_MM, strict=True)
    clearance_mm: float = Field(default=DEFAULT_CLEARANCE_MM, strict=True)
    via_diameter_mm: float = Field(default=DEFAULT_VIA_DIAMETER_MM, strict=True)
    via_hole_mm: float = Field(default=DEFAULT_VIA_HOLE_MM, strict=True)
    board_margin_mm: float = Field(default=DEFAULT_BOARD_MARGIN_MM, strict=True)
    grid_step_mm: float | None = Field(default=None, strict=True)
    allow_45_degree: StrictBool = True
    work_budget: int = Field(default=DEFAULT_WORK_BUDGET, strict=True)

    @field_validator("preferred_layer", mode="before")
    @classmethod
    def check_pref_layer(cls, value):
        if isinstance(value, bool):
            raise ValueError("preferred_layer must be 'top', 'bottom', 1, or 2")
        return value

    @field_validator("allowed_layers", mode="before")
    @classmethod
    def check_allowed_layers(cls, value):
        if value is None:
            return None
        if not isinstance(value, list) or not (1 <= len(value) <= 2):
            raise ValueError("allowed_layers must contain 1 or 2 layers")
        for item in value:
            if isinstance(item, bool):
                raise ValueError("allowed_layers entries cannot be boolean")
        return value

    @field_validator("avoid_regions", mode="before")
    @classmethod
    def check_avoid_regions(cls, value):
        if value is None:
            return None
        if not isinstance(value, list) or len(value) > 32:
            raise ValueError("avoid_regions accepts at most 32 regions")
        return value

    @field_validator("via_cost", mode="before")
    @classmethod
    def check_via_cost(cls, value):
        return _finite_number(value, name="via_cost", lo=1.0, hi=200.0)

    @field_validator("track_width_mm", mode="before")
    @classmethod
    def check_track_width(cls, value):
        return _finite_number(value, name="track_width_mm", lo=0.1, hi=5.0)

    @field_validator("clearance_mm", mode="before")
    @classmethod
    def check_clearance(cls, value):
        return _finite_number(value, name="clearance_mm", lo=0.1, hi=2.5)

    @field_validator("via_diameter_mm", mode="before")
    @classmethod
    def check_via_dia(cls, value):
        return _finite_number(value, name="via_diameter_mm", lo=0.3, hi=3.0)

    @field_validator("via_hole_mm", mode="before")
    @classmethod
    def check_via_hole(cls, value):
        return _finite_number(value, name="via_hole_mm", lo=0.15, hi=2.0)

    @field_validator("board_margin_mm", mode="before")
    @classmethod
    def check_margin(cls, value):
        return _finite_number(value, name="board_margin_mm", lo=0.1, hi=5.0)

    @field_validator("grid_step_mm", mode="before")
    @classmethod
    def check_grid_step(cls, value):
        if value is None:
            return None
        return _finite_number(value, name="grid_step_mm", lo=0.05, hi=2.0)

    @field_validator("work_budget", mode="before")
    @classmethod
    def check_work_budget(cls, value):
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError("work_budget must be an integer")
        if value < MIN_WORK_BUDGET or value > MAX_WORK_BUDGET:
            raise ValueError(f"work_budget must be in [{MIN_WORK_BUDGET}, {MAX_WORK_BUDGET}]")
        return value


# ---------------------------------------------------------------------------
# Geometry helpers
# ---------------------------------------------------------------------------

def _pad_half_extents_mil(pad: dict) -> tuple[float, float]:
    """Conservative axis-aligned half-extents (rx, ry) in mil for a JLCEDA pad."""
    shape = pad.get("shape") if "shape" in pad else pad.get("pad")
    rot = float(pad.get("rotation") or 0.0)
    if isinstance(shape, list) and len(shape) >= 3 and isinstance(shape[0], str):
        kind = shape[0].upper()
        if kind in {"RECT", "OVAL", "ELLIPSE"} and isinstance(shape[1], (int, float)) and isinstance(shape[2], (int, float)):
            hw = abs(float(shape[1])) / 2.0
            hh = abs(float(shape[2])) / 2.0
            rad = math.radians(rot)
            c, s = abs(math.cos(rad)), abs(math.sin(rad))
            return max(hw * c + hh * s, 2.0), max(hw * s + hh * c, 2.0)
        if kind == "CIRCLE" and isinstance(shape[1], (int, float)):
            r = max(abs(float(shape[1])) / 2.0, 2.0)
            return r, r
    hole = pad.get("hole")
    if isinstance(hole, list) and len(hole) >= 2 and isinstance(hole[1], (int, float)):
        r = max(abs(float(hole[1])) / 2.0 + 6.0, 12.0)
        return r, r
    return 15.0, 15.0


def _pad_layers(pad: dict) -> tuple[int, ...]:
    layer = pad.get("layer")
    if layer == 12:
        return (1, 2)
    if layer in {1, 2}:
        return (int(layer),)
    return ()


def _segment_to_point_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    return _point_to_segment_dist(px, py, ax, ay, bx, by)


def _orientation(ax: float, ay: float, bx: float, by: float, cx: float, cy: float) -> float:
    return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)


def _segments_intersect(a1: tuple[float, float], a2: tuple[float, float],
                        b1: tuple[float, float], b2: tuple[float, float]) -> bool:
    o1 = _orientation(a1[0], a1[1], a2[0], a2[1], b1[0], b1[1])
    o2 = _orientation(a1[0], a1[1], a2[0], a2[1], b2[0], b2[1])
    o3 = _orientation(b1[0], b1[1], b2[0], b2[1], a1[0], a1[1])
    o4 = _orientation(b1[0], b1[1], b2[0], b2[1], a2[0], a2[1])
    if (o1 > 1e-9 and o2 < -1e-9 or o1 < -1e-9 and o2 > 1e-9) and (
            o3 > 1e-9 and o4 < -1e-9 or o3 < -1e-9 and o4 > 1e-9):
        return True
    return (
        _point_to_segment_dist(b1[0], b1[1], a1[0], a1[1], a2[0], a2[1]) <= 1e-6
        or _point_to_segment_dist(b2[0], b2[1], a1[0], a1[1], a2[0], a2[1]) <= 1e-6
        or _point_to_segment_dist(a1[0], a1[1], b1[0], b1[1], b2[0], b2[1]) <= 1e-6
        or _point_to_segment_dist(a2[0], a2[1], b1[0], b1[1], b2[0], b2[1]) <= 1e-6
    )


def _segment_to_segment_dist(a1: tuple[float, float], a2: tuple[float, float],
                             b1: tuple[float, float], b2: tuple[float, float]) -> float:
    if _segments_intersect(a1, a2, b1, b2):
        return 0.0
    return min(
        _point_to_segment_dist(a1[0], a1[1], b1[0], b1[1], b2[0], b2[1]),
        _point_to_segment_dist(a2[0], a2[1], b1[0], b1[1], b2[0], b2[1]),
        _point_to_segment_dist(b1[0], b1[1], a1[0], a1[1], a2[0], a2[1]),
        _point_to_segment_dist(b2[0], b2[1], a1[0], a1[1], a2[0], a2[1]),
    )


def _point_to_aabb_dist(px: float, py: float, cx: float, cy: float, rx: float, ry: float) -> float:
    dx = max(abs(px - cx) - rx, 0.0)
    dy = max(abs(py - cy) - ry, 0.0)
    return math.hypot(dx, dy)


def _segment_to_aabb_dist(ax: float, ay: float, bx: float, by: float,
                          cx: float, cy: float, rx: float, ry: float) -> float:
    """Exact minimum Euclidean distance from segment AB to axis-aligned box [cx-rx, cx+rx] x [cy-ry, cy+ry]."""
    x0, x1 = cx - rx, cx + rx
    y0, y1 = cy - ry, cy + ry
    # Quick endpoint inside check
    if (x0 <= ax <= x1 and y0 <= ay <= y1) or (x0 <= bx <= x1 and y0 <= by <= y1):
        return 0.0
    # Check intersection with the 4 box edges
    edges = [
        ((x0, y0), (x1, y0)),
        ((x1, y0), (x1, y1)),
        ((x1, y1), (x0, y1)),
        ((x0, y1), (x0, y0)),
    ]
    best = min(_point_to_aabb_dist(ax, ay, cx, cy, rx, ry), _point_to_aabb_dist(bx, by, cx, cy, rx, ry))
    for e1, e2 in edges:
        d = _segment_to_segment_dist((ax, ay), (bx, by), e1, e2)
        if d < best:
            best = d
            if best <= 1e-9:
                return 0.0
    return best


def _pad_summary(pad: dict) -> dict:
    return {
        "primitive_id": pad["primitive_id"],
        "component_id": pad["parent_component_id"],
        "designator": pad["designator"],
        "pad_number": pad["pad_number"],
        "net": pad["net"],
        "layer": pad["layer"],
        "x_mil": round(pad["x_mil"], 4),
        "y_mil": round(pad["y_mil"], 4),
        "x_mm": pad["x_mm"],
        "y_mm": pad["y_mm"],
    }


def resolve_pcb_pad(snapshot: dict, ref: PcbPadRef | dict) -> dict:
    data = ref.model_dump() if isinstance(ref, PcbPadRef) else dict(ref)
    pad_pid = data.get("pad_primitive_id")
    comp_id = data.get("component_id")
    pad_num = data.get("pad_number")
    if pad_pid is not None and (comp_id is not None or pad_num is not None):
        raise EdaError("INVALID_ARGUMENT", "Specify either pad_primitive_id OR component_id + pad_number, not both")
    if pad_pid is None and (not comp_id or not pad_num):
        raise EdaError("INVALID_ARGUMENT", "Specify pad_primitive_id OR both component_id and pad_number")
    all_pads = _all_snapshot_pads(snapshot)
    if pad_pid is not None:
        matches = [p for p in all_pads if p["primitive_id"] == pad_pid]
        if len(matches) != 1:
            raise EdaError("TARGET_MISMATCH", f"PCB pad {pad_pid} was not found uniquely")
        return matches[0]
    comp = resolve_pcb_component(snapshot, str(comp_id))
    matches = [p for p in all_pads if p["parent_component_id"] == comp["primitiveId"]
               and p["pad_number"] == str(pad_num)]
    if len(matches) != 1:
        raise EdaError("TARGET_MISMATCH", f"Pad {pad_num} on component {comp_id} was not found uniquely")
    return matches[0]


# ---------------------------------------------------------------------------
# Open connections (unrouted ratlines) & local routability diagnostics
# ---------------------------------------------------------------------------

class _UnionFind:
    def __init__(self, items: list[str]):
        self.parent = {x: x for x in items}

    def find(self, x: str) -> str:
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            if ra < rb:
                self.parent[rb] = ra
            else:
                self.parent[ra] = rb


def _geometric_open_pairs(snapshot: dict, *, net_filter: str | None = None) -> list[dict]:
    """Compute disconnected copper pairs per net via exact geometric Union-Find + Manhattan MST."""
    all_pads = _all_snapshot_pads(snapshot)
    pads_by_net: dict[str, list[dict]] = defaultdict(list)
    for pad in all_pads:
        if pad["net"]:
            if net_filter is None or pad["net"] == net_filter:
                pads_by_net[pad["net"]].append(pad)

    lines_by_net: dict[str, list[dict]] = defaultdict(list)
    for line in snapshot.get("lines") or []:
        n = str(line.get("net") or "")
        if n and (net_filter is None or n == net_filter):
            lines_by_net[n].append(line)

    arcs_by_net: dict[str, list[dict]] = defaultdict(list)
    for arc in snapshot.get("arcs") or []:
        n = str(arc.get("net") or "")
        if n and (net_filter is None or n == net_filter):
            arcs_by_net[n].append(arc)

    vias_by_net: dict[str, list[dict]] = defaultdict(list)
    for via in snapshot.get("vias") or []:
        n = str(via.get("net") or "")
        if n and (net_filter is None or n == net_filter):
            vias_by_net[n].append(via)

    # Also inspect active pours that actually produced copper fills (poured)
    poured_by_pour: dict[str, int] = {}
    for pd in snapshot.get("poured") or []:
        pid = pd.get("pourPrimitiveId")
        if pid:
            poured_by_pour[pid] = int(pd.get("fillCount") or 0)
    active_pours_by_net: dict[str, list[dict]] = defaultdict(list)
    for pour in snapshot.get("pours") or []:
        n = str(pour.get("net") or "")
        if n and (net_filter is None or n == net_filter):
            if poured_by_pour.get(pour.get("primitiveId", ""), 0) > 0:
                active_pours_by_net[n].append(pour)

    open_pairs: list[dict] = []
    for net in sorted(pads_by_net):
        pads = sorted(pads_by_net[net], key=lambda p: p["primitive_id"])
        if len(pads) < 2:
            continue
        lines = lines_by_net.get(net, [])
        arcs = arcs_by_net.get(net, [])
        vias = vias_by_net.get(net, [])

        node_ids = (
            [f"pad:{p['primitive_id']}" for p in pads]
            + [f"via:{v['primitiveId']}" for v in vias]
            + [f"line:{l['primitiveId']}" for l in lines]
            + [f"arc:{a['primitiveId']}" for a in arcs]
        )
        uf = _UnionFind(node_ids)

        # 1. Explicit JLCEDA connectedPrimitives edges on pads
        line_id_set = {l["primitiveId"] for l in lines}
        arc_id_set = {a["primitiveId"] for a in arcs}
        via_id_set = {v["primitiveId"] for v in vias}
        for pad in pads:
            pnode = f"pad:{pad['primitive_id']}"
            for conn in pad.get("connected_primitives") or []:
                cid = conn.get("primitiveId")
                if cid in line_id_set:
                    uf.union(pnode, f"line:{cid}")
                elif cid in arc_id_set:
                    uf.union(pnode, f"arc:{cid}")
                elif cid in via_id_set:
                    uf.union(pnode, f"via:{cid}")

        # 2. Geometric touch: pads <-> lines/arcs/vias on compatible layer
        for pad in pads:
            pnode = f"pad:{pad['primitive_id']}"
            px, py = pad["x_mil"], pad["y_mil"]
            rx, ry = _pad_half_extents_mil(pad)
            players = set(_pad_layers(pad))
            for line in lines:
                if int(line.get("layer") or 0) not in players:
                    continue
                hw = float(line.get("width") or 10.0) / 2.0 + 1.0
                if _segment_to_aabb_dist(float(line["startX"]), float(line["startY"]),
                                         float(line["endX"]), float(line["endY"]),
                                         px, py, rx + hw, ry + hw) <= 0.5:
                    uf.union(pnode, f"line:{line['primitiveId']}")
            for arc in arcs:
                if int(arc.get("layer") or 0) not in players:
                    continue
                hw = float(arc.get("width") or 10.0) / 2.0 + 1.0
                if (min(_point_to_aabb_dist(float(arc["startX"]), float(arc["startY"]), px, py, rx + hw, ry + hw),
                        _point_to_aabb_dist(float(arc["endX"]), float(arc["endY"]), px, py, rx + hw, ry + hw)) <= 0.5):
                    uf.union(pnode, f"arc:{arc['primitiveId']}")
            for via in vias:
                vr = float(via.get("diameter") or 24.0) / 2.0 + 1.0
                if _point_to_aabb_dist(float(via["x"]), float(via["y"]), px, py, rx + vr, ry + vr) <= 0.5:
                    uf.union(pnode, f"via:{via['primitiveId']}")

        # 3. Lines <-> Lines, Lines <-> Vias, Lines <-> Arcs on matching layer
        for i, l1 in enumerate(lines):
            n1 = f"line:{l1['primitiveId']}"
            a1 = (float(l1["startX"]), float(l1["startY"]))
            a2 = (float(l1["endX"]), float(l1["endY"]))
            w1 = float(l1.get("width") or 10.0) / 2.0
            lay1 = int(l1.get("layer") or 0)
            for j in range(i + 1, len(lines)):
                l2 = lines[j]
                if int(l2.get("layer") or 0) != lay1:
                    continue
                b1 = (float(l2["startX"]), float(l2["startY"]))
                b2 = (float(l2["endX"]), float(l2["endY"]))
                w2 = float(l2.get("width") or 10.0) / 2.0
                if _segment_to_segment_dist(a1, a2, b1, b2) <= w1 + w2 + 0.5:
                    uf.union(n1, f"line:{l2['primitiveId']}")
            for via in vias:
                vr = float(via.get("diameter") or 24.0) / 2.0
                if _point_to_segment_dist(float(via["x"]), float(via["y"]), a1[0], a1[1], a2[0], a2[1]) <= vr + w1 + 0.5:
                    uf.union(n1, f"via:{via['primitiveId']}")
            for arc in arcs:
                if int(arc.get("layer") or 0) != lay1:
                    continue
                w2 = float(arc.get("width") or 10.0) / 2.0
                if (min(_point_to_segment_dist(float(arc["startX"]), float(arc["startY"]), a1[0], a1[1], a2[0], a2[1]),
                        _point_to_segment_dist(float(arc["endX"]), float(arc["endY"]), a1[0], a1[1], a2[0], a2[1])) <= w1 + w2 + 0.5):
                    uf.union(n1, f"arc:{arc['primitiveId']}")

        # 4. Active poured polygons on same net & layer
        for pour in active_pours_by_net.get(net, []):
            pl = int(pour.get("layer") or 0)
            pgeom = extract_outline_geometry([{"source": pour.get("source"), "points": None}])
            if not pgeom["closed_polygons"]:
                continue
            members: list[str] = []
            for pad in pads:
                if pl in _pad_layers(pad):
                    if point_in_closed_polygons(pad["x_mil"], pad["y_mil"], pgeom["closed_polygons"], pgeom["segments"]):
                        members.append(f"pad:{pad['primitive_id']}")
            for via in vias:
                if point_in_closed_polygons(float(via["x"]), float(via["y"]), pgeom["closed_polygons"], pgeom["segments"]):
                    members.append(f"via:{via['primitiveId']}")
            for m in members[1:]:
                uf.union(members[0], m)

        # Group pads by connected component
        groups: dict[str, list[dict]] = defaultdict(list)
        for pad in pads:
            groups[uf.find(f"pad:{pad['primitive_id']}")].append(pad)
        if len(groups) <= 1:
            continue

        # Kruskal MST between pad groups using Manhattan distance
        comp_keys = sorted(groups)
        edges: list[tuple[float, str, str, dict, dict]] = []
        for i in range(len(comp_keys)):
            for j in range(i + 1, len(comp_keys)):
                best_pair = None
                for pa in groups[comp_keys[i]]:
                    for pb in groups[comp_keys[j]]:
                        md = abs(pa["x_mil"] - pb["x_mil"]) + abs(pa["y_mil"] - pb["y_mil"])
                        cand = (md, pa["primitive_id"], pb["primitive_id"], pa, pb)
                        if best_pair is None or cand[:3] < best_pair[:3]:
                            best_pair = cand
                if best_pair is not None:
                    edges.append((best_pair[0], comp_keys[i], comp_keys[j], best_pair[3], best_pair[4]))
        edges.sort(key=lambda e: (e[0], e[3]["primitive_id"], e[4]["primitive_id"]))
        guf = _UnionFind(comp_keys)
        for md, ga, gb, pa, pb in edges:
            if guf.find(ga) != guf.find(gb):
                guf.union(ga, gb)
                open_pairs.append({"net": net, "from_pad": pa, "to_pad": pb, "manhattan_mil": md})
    return open_pairs


def inspect_open_connections(
    snapshot: dict,
    *,
    drc_check: dict | None = None,
    net: str | None = None,
    offset: int = 0,
    limit: int = 100,
) -> dict:
    """Read-only unrouted ratline / open-connection diagnostics with native ratlines & DRC cross-check."""
    all_pads = _all_snapshot_pads(snapshot)
    pads_by_id = {p["primitive_id"]: p for p in all_pads}
    outline_geom = extract_outline_geometry(snapshot.get("outlines") or [])

    geom_pairs = _geometric_open_pairs(snapshot, net_filter=net)
    native_ratlines_raw = snapshot.get("ratlines")
    native_items = []
    native_available = False
    native_truncated = False
    if isinstance(native_ratlines_raw, dict) and isinstance(native_ratlines_raw.get("items"), list):
        native_available = True
        native_truncated = bool(native_ratlines_raw.get("truncated", False))
        for item in native_ratlines_raw["items"]:
            item_net = str(item.get("net") or "")
            if net is not None and item_net != net:
                continue
            native_items.append(item)

    def _corridor_diag(pa: dict, pb: dict, target_net: str) -> dict:
        min_x = min(pa["x_mil"], pb["x_mil"]) - 40.0
        max_x = max(pa["x_mil"], pb["x_mil"]) + 40.0
        min_y = min(pa["y_mil"], pb["y_mil"]) - 40.0
        max_y = max(pa["y_mil"], pb["y_mil"]) + 40.0
        foreign_nets: set[str] = set()
        foreign_pad_count = 0
        for pad in all_pads:
            if pad["primitive_id"] in {pa["primitive_id"], pb["primitive_id"]}:
                continue
            if pad["net"] == target_net:
                continue
            if min_x <= pad["x_mil"] <= max_x and min_y <= pad["y_mil"] <= max_y:
                foreign_pad_count += 1
                if pad["net"]:
                    foreign_nets.add(pad["net"])
        la, lb = set(_pad_layers(pa)), set(_pad_layers(pb))
        in_a = point_in_closed_polygons(pa["x_mil"], pa["y_mil"], outline_geom["closed_polygons"], outline_geom["segments"])
        in_b = point_in_closed_polygons(pb["x_mil"], pb["y_mil"], outline_geom["closed_polygons"], outline_geom["segments"])
        return {
            "requires_via_hint": bool(la and lb and not (la & lb)),
            "corridor_foreign_pad_count": foreign_pad_count,
            "corridor_foreign_nets": sorted(foreign_nets),
            "endpoints_inside_outline": (in_a is not False) and (in_b is not False),
        }

    # Prefer native ratlines when available and complete; otherwise use geometric pairs.
    # Always report both counts for transparency.
    connections: list[dict] = []
    if native_available and not native_truncated:
        source_mode = "native_ratlines_and_geometry"
        for item in native_items:
            item_net = str(item.get("net") or "")
            sid, eid = str(item.get("startId") or ""), str(item.get("endId") or "")
            pa, pb = pads_by_id.get(sid), pads_by_id.get(eid)
            sx = pa["x_mil"] if pa else float((item.get("start") or {}).get("x", 0.0))
            sy = pa["y_mil"] if pa else float((item.get("start") or {}).get("y", 0.0))
            ex = pb["x_mil"] if pb else float((item.get("end") or {}).get("x", 0.0))
            ey = pb["y_mil"] if pb else float((item.get("end") or {}).get("y", 0.0))
            md = abs(sx - ex) + abs(sy - ey)
            ed = math.hypot(sx - ex, sy - ey)
            from_info = _pad_summary(pa) if pa else {"primitive_id": sid, "net": item_net, "x_mil": round(sx, 4), "y_mil": round(sy, 4), "x_mm": _mm_str(sx), "y_mm": _mm_str(sy)}
            to_info = _pad_summary(pb) if pb else {"primitive_id": eid, "net": item_net, "x_mil": round(ex, 4), "y_mil": round(ey, 4), "x_mm": _mm_str(ex), "y_mm": _mm_str(ey)}
            diag = _corridor_diag(pa, pb, item_net) if (pa and pb) else {"requires_via_hint": False, "corridor_foreign_pad_count": 0, "corridor_foreign_nets": [], "endpoints_inside_outline": True}
            connections.append({
                "net": item_net,
                "ratline_id": item.get("primitiveId"),
                "from_pad": from_info,
                "to_pad": to_info,
                "manhattan_mil": round(md, 4),
                "manhattan_mm": _mm_str(md),
                "euclidean_mil": round(ed, 4),
                "euclidean_mm": _mm_str(ed),
                "diagnostics": diag,
            })
    else:
        source_mode = "geometry_mst_only"
        for pair in geom_pairs:
            pa, pb = pair["from_pad"], pair["to_pad"]
            md = pair["manhattan_mil"]
            ed = math.hypot(pa["x_mil"] - pb["x_mil"], pa["y_mil"] - pb["y_mil"])
            connections.append({
                "net": pair["net"],
                "ratline_id": None,
                "from_pad": _pad_summary(pa),
                "to_pad": _pad_summary(pb),
                "manhattan_mil": round(md, 4),
                "manhattan_mm": _mm_str(md),
                "euclidean_mil": round(ed, 4),
                "euclidean_mm": _mm_str(ed),
                "diagnostics": _corridor_diag(pa, pb, pair["net"]),
            })

    connections.sort(key=lambda c: (c["net"], c["manhattan_mil"], c["from_pad"]["primitive_id"], c["to_pad"]["primitive_id"]))
    open_nets = sorted({c["net"] for c in connections})

    # Optional cross-check with native pcb_Drc.checkDetailed
    drc_cross_check: dict[str, Any] = {"status": "not_requested"}
    if drc_check is not None:
        if drc_check.get("complete") is not True:
            drc_cross_check = {
                "status": "incomplete",
                "drc_status": drc_check.get("status"),
                "reason": drc_check.get("reason", "Native PCB DRC was incomplete"),
            }
        else:
            no_conn_findings = []
            drc_open_nets: set[str] = set()
            for v in drc_check.get("findings") or []:
                etype = str(v.get("errorType") or "").lower()
                if "no connection" in etype or "unrouted" in etype or "incomplete" in etype or "ratline" in etype:
                    obj1 = str(v.get("obj1") or "")
                    pad_obj = pads_by_id.get(obj1)
                    pnet = pad_obj["net"] if pad_obj else ""
                    if net is not None and pnet and pnet != net:
                        continue
                    if pnet:
                        drc_open_nets.add(pnet)
                    no_conn_findings.append({
                        "error_type": v.get("errorType"),
                        "obj1": obj1,
                        "obj1_type": v.get("obj1Type"),
                        "net": pnet,
                        "position": v.get("position"),
                    })
            drc_cross_check = {
                "status": "checked",
                "drc_status": drc_check.get("status"),
                "drc_total_findings": len(drc_check.get("findings") or []),
                "drc_no_connection_count": len(no_conn_findings),
                "drc_open_nets": sorted(drc_open_nets),
                "consistent_with_open_connections": (set(open_nets) == drc_open_nets) if drc_open_nets or open_nets else True,
                "samples": no_conn_findings[:20],
            }

    page = connections[offset:offset + limit]
    return {
        "units": {"native": "mil", "reported": "mm_and_mil", "mm_per_mil": "0.0254"},
        "source_mode": source_mode,
        "native_ratlines_available": native_available,
        "native_ratlines_truncated": native_truncated,
        "geometric_open_pair_count": len(geom_pairs),
        "open_connection_count": len(connections),
        "open_nets": open_nets,
        "open_connections": page,
        "pagination": {
            "total": len(connections),
            "offset": offset,
            "limit": limit,
            "next_offset": offset + limit if offset + limit < len(connections) else None,
        },
        "drc_cross_check": drc_cross_check,
        "board_outline": board_outline_summary(snapshot.get("outlines") or []),
    }


# ---------------------------------------------------------------------------
# Deterministic 2-layer grid A* PCB router + Structured Stuck Report
# ---------------------------------------------------------------------------

@dataclass
class _ObstacleSet:
    """Foreign-net obstacles & board outline constraints for routing one net."""
    target_net: str
    outline_geom: dict
    board_margin_mil: float
    pads: list[dict]           # foreign pads: {x, y, rx, ry, layers, net, id, designator, pad_number}
    lines: list[dict]          # foreign lines: {ax, ay, bx, by, hw, layer, net, id}
    arcs: list[dict]           # foreign arcs (approximated by chord + endpoints): {ax, ay, bx, by, hw, layer, net, id}
    vias: list[dict]           # foreign vias: {x, y, r, net, id}
    hard_avoid: list[dict]     # {min_x, min_y, max_x, max_y, layers, idx}
    soft_avoid: list[dict]     # {min_x, min_y, max_x, max_y, layers, penalty, idx}
    same_net_smd_pads: list[dict]  # same-net SMD pads: avoid placing via-in-pad
    same_net_lines: list[dict]
    same_net_vias: list[dict]

    def _check_point(self, x: float, y: float, layer: int, radius_mil: float,
                     *, check_via: bool = False) -> list[tuple[str, str, str, str]]:
        """Return list of blocking obstacles as (kind, net, id, label)."""
        blockers: list[tuple[str, str, str, str]] = []
        # 1. Board outline containment + margin
        if self.outline_geom["closed_polygons"]:
            inside = point_in_closed_polygons(x, y, self.outline_geom["closed_polygons"], self.outline_geom["segments"])
            if inside is False:
                blockers.append(("board_outline", "", "board_outline", "outside_board_outline"))
            else:
                req = self.board_margin_mil + radius_mil
                for a, b in self.outline_geom["segments"]:
                    if _point_to_segment_dist(x, y, a[0], a[1], b[0], b[1]) < req - 1e-6:
                        blockers.append(("board_outline", "", "board_outline", "board_outline_margin"))
                        break
        # 2. Hard avoid regions
        for reg in self.hard_avoid:
            if (check_via or layer in reg["layers"]) and (
                    reg["min_x"] - radius_mil <= x <= reg["max_x"] + radius_mil
                    and reg["min_y"] - radius_mil <= y <= reg["max_y"] + radius_mil):
                blockers.append(("avoid_region", "", f"avoid_region_{reg['idx']}", "hard_avoid_region"))
        # 3. Foreign pads
        for p in self.pads:
            if not check_via and layer not in p["layers"]:
                continue
            if _point_to_aabb_dist(x, y, p["x"], p["y"], p["rx"], p["ry"]) < radius_mil - 1e-6:
                label = f"{p['designator']}.{p['pad_number']}" if p["designator"] else p["id"]
                blockers.append(("pad", p["net"], p["id"], label))
        # 4. Foreign lines
        for ln in self.lines:
            if not check_via and ln["layer"] != layer:
                continue
            if _point_to_segment_dist(x, y, ln["ax"], ln["ay"], ln["bx"], ln["by"]) < ln["hw"] + radius_mil - 1e-6:
                blockers.append(("track", ln["net"], ln["id"], ln["id"]))
        # 5. Foreign arcs
        for arc in self.arcs:
            if not check_via and arc["layer"] != layer:
                continue
            if _point_to_segment_dist(x, y, arc["ax"], arc["ay"], arc["bx"], arc["by"]) < arc["hw"] + radius_mil - 1e-6:
                blockers.append(("arc", arc["net"], arc["id"], arc["id"]))
        # 6. Foreign vias (always occupy both layers 1 & 2)
        for via in self.vias:
            if math.hypot(x - via["x"], y - via["y"]) < via["r"] + radius_mil - 1e-6:
                blockers.append(("via", via["net"], via["id"], via["id"]))
        # 7. Via-in-pad guard: do not drop through-vias directly on top of same-net SMD pads
        if check_via:
            for sp in self.same_net_smd_pads:
                if _point_to_aabb_dist(x, y, sp["x"], sp["y"], sp["rx"], sp["ry"]) < radius_mil - 1e-6:
                    label = f"{sp['designator']}.{sp['pad_number']}" if sp["designator"] else sp["id"]
                    blockers.append(("pad", sp["net"], sp["id"], f"via_in_pad:{label}"))
        return blockers

    def check_segment(self, ax: float, ay: float, bx: float, by: float, layer: int,
                      radius_mil: float) -> list[tuple[str, str, str, str]]:
        blockers: list[tuple[str, str, str, str]] = []
        # Check midpoint & endpoints against outline
        if self.outline_geom["closed_polygons"]:
            for px, py in ((ax, ay), (bx, by), ((ax + bx) / 2.0, (ay + by) / 2.0)):
                if point_in_closed_polygons(px, py, self.outline_geom["closed_polygons"], self.outline_geom["segments"]) is False:
                    blockers.append(("board_outline", "", "board_outline", "outside_board_outline"))
                    break
            else:
                req = self.board_margin_mil + radius_mil
                for e1, e2 in self.outline_geom["segments"]:
                    if _segment_to_segment_dist((ax, ay), (bx, by), e1, e2) < req - 1e-6:
                        blockers.append(("board_outline", "", "board_outline", "board_outline_margin"))
                        break
        for reg in self.hard_avoid:
            if layer in reg["layers"]:
                cx = (reg["min_x"] + reg["max_x"]) / 2.0
                cy = (reg["min_y"] + reg["max_y"]) / 2.0
                rx = (reg["max_x"] - reg["min_x"]) / 2.0
                ry = (reg["max_y"] - reg["min_y"]) / 2.0
                if _segment_to_aabb_dist(ax, ay, bx, by, cx, cy, rx, ry) < radius_mil - 1e-6:
                    blockers.append(("avoid_region", "", f"avoid_region_{reg['idx']}", "hard_avoid_region"))
        for p in self.pads:
            if layer not in p["layers"]:
                continue
            if _segment_to_aabb_dist(ax, ay, bx, by, p["x"], p["y"], p["rx"], p["ry"]) < radius_mil - 1e-6:
                label = f"{p['designator']}.{p['pad_number']}" if p["designator"] else p["id"]
                blockers.append(("pad", p["net"], p["id"], label))
        for ln in self.lines:
            if ln["layer"] != layer:
                continue
            if _segment_to_segment_dist((ax, ay), (bx, by), (ln["ax"], ln["ay"]), (ln["bx"], ln["by"])) < ln["hw"] + radius_mil - 1e-6:
                blockers.append(("track", ln["net"], ln["id"], ln["id"]))
        for arc in self.arcs:
            if arc["layer"] != layer:
                continue
            if _segment_to_segment_dist((ax, ay), (bx, by), (arc["ax"], arc["ay"]), (arc["bx"], arc["by"])) < arc["hw"] + radius_mil - 1e-6:
                blockers.append(("arc", arc["net"], arc["id"], arc["id"]))
        for via in self.vias:
            if _point_to_segment_dist(via["x"], via["y"], ax, ay, bx, by) < via["r"] + radius_mil - 1e-6:
                blockers.append(("via", via["net"], via["id"], via["id"]))
        return blockers

    def soft_penalty(self, x: float, y: float, layer: int) -> float:
        total = 0.0
        for reg in self.soft_avoid:
            if layer in reg["layers"] and reg["min_x"] <= x <= reg["max_x"] and reg["min_y"] <= y <= reg["max_y"]:
                total += reg["penalty"]
        return total


def _build_obstacles(snapshot: dict, target_net: str, advice: RoutingAdvice,
                     extra_same_net_lines: list[dict] | None = None,
                     extra_same_net_vias: list[dict] | None = None) -> _ObstacleSet:
    outline_geom = extract_outline_geometry(snapshot.get("outlines") or [])
    all_pads = _all_snapshot_pads(snapshot)
    foreign_pads = []
    same_net_smd_pads = []
    for p in all_pads:
        rx, ry = _pad_half_extents_mil(p)
        if p["net"] == target_net:
            if p["layer"] in {1, 2}:
                same_net_smd_pads.append({
                    "x": p["x_mil"], "y": p["y_mil"], "rx": rx, "ry": ry,
                    "layers": set(_pad_layers(p)), "net": p["net"], "id": p["primitive_id"],
                    "designator": p["designator"] or "", "pad_number": p["pad_number"],
                })
            continue
        foreign_pads.append({
            "x": p["x_mil"], "y": p["y_mil"], "rx": rx, "ry": ry,
            "layers": set(_pad_layers(p)), "net": p["net"], "id": p["primitive_id"],
            "designator": p["designator"] or "", "pad_number": p["pad_number"],
        })
    foreign_lines = []
    same_lines = list(extra_same_net_lines or [])
    for ln in snapshot.get("lines") or []:
        n = str(ln.get("net") or "")
        entry = {
            "ax": float(ln["startX"]), "ay": float(ln["startY"]),
            "bx": float(ln["endX"]), "by": float(ln["endY"]),
            "hw": float(ln.get("width") or 10.0) / 2.0,
            "layer": int(ln.get("layer") or 1), "net": n, "id": ln["primitiveId"],
        }
        if n == target_net:
            same_lines.append(entry)
        else:
            foreign_lines.append(entry)
    foreign_arcs = []
    for arc in snapshot.get("arcs") or []:
        n = str(arc.get("net") or "")
        if n == target_net:
            continue
        foreign_arcs.append({
            "ax": float(arc["startX"]), "ay": float(arc["startY"]),
            "bx": float(arc["endX"]), "by": float(arc["endY"]),
            "hw": float(arc.get("width") or 10.0) / 2.0,
            "layer": int(arc.get("layer") or 1), "net": n, "id": arc["primitiveId"],
        })
    foreign_vias = []
    same_vias = list(extra_same_net_vias or [])
    for via in snapshot.get("vias") or []:
        n = str(via.get("net") or "")
        entry = {
            "x": float(via["x"]), "y": float(via["y"]),
            "r": float(via.get("diameter") or 24.0) / 2.0,
            "net": n, "id": via["primitiveId"],
        }
        if n == target_net:
            same_vias.append(entry)
        else:
            foreign_vias.append(entry)

    hard_avoid = []
    soft_avoid = []
    for idx, reg in enumerate(advice.avoid_regions or []):
        x0, x1 = _to_mil(reg.min_x_mm), _to_mil(reg.max_x_mm)
        y0, y1 = _to_mil(reg.min_y_mm), _to_mil(reg.max_y_mm)
        if x0 > x1 or y0 > y1:
            raise EdaError("INVALID_ARGUMENT", "avoid_region min coordinates must be <= max coordinates")
        layers = {1, 2} if reg.layer == "both" else {normalize_pcb_layer(reg.layer)}
        item = {"min_x": x0, "max_x": x1, "min_y": y0, "max_y": y1, "layers": layers, "penalty": reg.penalty, "idx": idx}
        if reg.mode == "hard":
            hard_avoid.append(item)
        else:
            soft_avoid.append(item)

    return _ObstacleSet(
        target_net=target_net,
        outline_geom=outline_geom,
        board_margin_mil=_to_mil(advice.board_margin_mm),
        pads=foreign_pads,
        lines=foreign_lines,
        arcs=foreign_arcs,
        vias=foreign_vias,
        hard_avoid=hard_avoid,
        soft_avoid=soft_avoid,
        same_net_smd_pads=same_net_smd_pads,
        same_net_lines=same_lines,
        same_net_vias=same_vias,
    )


def _make_stuck_report(
    *,
    reason_code: Literal["boxed_in", "no_legal_path", "drc_violation", "layer_limit", "out_of_budget", "unsupported_topology"],
    summary: str,
    net: str,
    from_pad: dict | None,
    to_pad: dict | None,
    blocker_counts: dict[tuple[str, str, str, str], int],
    blocked_points: list[tuple[float, float]],
    constraints: dict,
    drc_introduced_violations: list[dict] | None = None,
) -> dict:
    # Sort blockers deterministically by hit count descending, then stable identity.
    ranked = sorted(blocker_counts.items(), key=lambda kv: (-kv[1], kv[0][0], kv[0][1], kv[0][2]))
    blocker_nets = sorted({k[1] for k, _ in ranked if k[1]})
    blocker_objects = [
        {"kind": k[0], "net": k[1], "id": k[2], "label": k[3], "blocked_probes": count}
        for k, count in ranked[:16]
    ]
    region_mm = None
    if blocked_points:
        xs = [p[0] for p in blocked_points]
        ys = [p[1] for p in blocked_points]
        region_mm = {
            "min_x_mm": _mm_str(min(xs)), "min_y_mm": _mm_str(min(ys)),
            "max_x_mm": _mm_str(max(xs)), "max_y_mm": _mm_str(max(ys)),
        }

    suggestions: list[dict] = []
    if reason_code == "layer_limit":
        suggestions.append({"action": "allow_both_layers", "detail": "Allow both Top (1) and Bottom (2) layers with via transitions", "target_nets": blocker_nets})
    if reason_code == "out_of_budget":
        suggestions.append({"action": "increase_work_budget", "detail": "Increase advice.work_budget or grid_step_mm to expand search horizon", "target_nets": []})
    if blocker_nets:
        suggestions.append({"action": "rip_blocker_net", "detail": "Rip session-created copper on blocking net(s) or reroute blocking net(s) first", "target_nets": blocker_nets})
    if any(k[0] == "avoid_region" for k, _ in ranked):
        suggestions.append({"action": "relax_avoid_region", "detail": "Convert hard avoid_regions to soft or shrink exclusion bounds", "target_nets": []})
    if any(k[0] == "board_outline" for k, _ in ranked):
        suggestions.append({"action": "adjust_board_margin_or_placement", "detail": "Reduce board_margin_mm or move components away from the board edge", "target_nets": []})
    if reason_code in {"boxed_in", "no_legal_path", "drc_violation"}:
        suggestions.append({"action": "reduce_track_width_or_clearance", "detail": "Reduce advice.track_width_mm or advice.clearance_mm within fab DRC limits, or move blocking component", "target_nets": blocker_nets})

    return {
        "reason_code": reason_code,
        "summary": summary,
        "net": net,
        "from_pad": from_pad,
        "to_pad": to_pad,
        "blocker_nets": blocker_nets,
        "blocker_objects": blocker_objects,
        "congested_region_mm": region_mm,
        "constraints": constraints,
        "drc_introduced_violations": drc_introduced_violations or [],
        "suggested_next_steps": suggestions,
    }


def build_drc_stuck_report(
    snapshot: dict,
    *,
    net: str,
    from_pad: dict | None = None,
    to_pad: dict | None = None,
    introduced_violations: list[dict],
    constraints: dict,
    action: str = "route_pcb_net",
) -> dict:
    """Build structured Stuck Report from native pcb_Drc.checkDetailed introduced violations."""
    all_pads = _all_snapshot_pads(snapshot)
    obj_index: dict[str, tuple[str, str, str]] = {}
    for p in all_pads:
        label = f"{p['designator']}.{p['pad_number']}" if p["designator"] else p["primitive_id"]
        obj_index[p["primitive_id"]] = ("pad", p["net"], label)
    for ln in snapshot.get("lines") or []:
        obj_index[ln["primitiveId"]] = ("track", str(ln.get("net") or ""), ln["primitiveId"])
    for via in snapshot.get("vias") or []:
        obj_index[via["primitiveId"]] = ("via", str(via.get("net") or ""), via["primitiveId"])
    for pour in snapshot.get("pours") or []:
        obj_index[pour["primitiveId"]] = ("pour", str(pour.get("net") or ""), pour.get("pourName") or pour["primitiveId"])

    blocker_counts: dict[tuple[str, str, str, str], int] = defaultdict(int)
    blocked_points: list[tuple[float, float]] = []
    for v in introduced_violations:
        pos = v.get("position")
        if isinstance(pos, dict) and isinstance(pos.get("x"), (int, float)) and isinstance(pos.get("y"), (int, float)):
            blocked_points.append((float(pos["x"]), float(pos["y"])))
        matched_any = False
        for key in ("obj1", "obj2"):
            oid = str(v.get(key) or "")
            if oid and oid in obj_index:
                kind, onet, label = obj_index[oid]
                if onet != net:
                    blocker_counts[(kind, onet, oid, label)] += 1
                    matched_any = True
        if not matched_any:
            etype = str(v.get("errorType") or "drc_violation")
            blocker_counts[("drc_violation", "", etype, str(v.get("ruleName") or etype))] += 1

    return _make_stuck_report(
        reason_code="drc_violation",
        summary=f"Native PCB DRC introduced {len(introduced_violations)} violation(s) during {action}; newly created copper was rolled back",
        net=net,
        from_pad=from_pad,
        to_pad=to_pad,
        blocker_counts=blocker_counts,
        blocked_points=blocked_points,
        constraints=constraints,
        drc_introduced_violations=introduced_violations,
    )


def _simplify_segments(raw_segments: list[dict]) -> list[dict]:
    """Merge consecutive collinear segments on the same layer."""
    if not raw_segments:
        return []
    merged: list[dict] = []
    for seg in raw_segments:
        ax, ay, bx, by = seg["startX"], seg["startY"], seg["endX"], seg["endY"]
        if math.hypot(bx - ax, by - ay) <= 1e-5:
            continue
        if merged and merged[-1]["layer"] == seg["layer"] and math.isclose(merged[-1]["width"], seg["width"], abs_tol=1e-6):
            prev = merged[-1]
            if math.hypot(prev["endX"] - ax, prev["endY"] - ay) <= 1e-4:
                dx1, dy1 = prev["endX"] - prev["startX"], prev["endY"] - prev["startY"]
                dx2, dy2 = bx - ax, by - ay
                len1, len2 = math.hypot(dx1, dy1), math.hypot(dx2, dy2)
                if len1 > 1e-6 and len2 > 1e-6:
                    cross = (dx1 * dy2 - dy1 * dx2) / (len1 * len2)
                    dot = (dx1 * dx2 + dy1 * dy2) / (len1 * len2)
                    if abs(cross) <= 1e-5 and dot > 0.9999:
                        prev["endX"] = bx
                        prev["endY"] = by
                        continue
        merged.append(dict(seg))
    return merged


def _route_single_pair(
    obstacles: _ObstacleSet,
    from_pad: dict,
    to_pad: dict,
    advice: RoutingAdvice,
    *,
    allowed_layers: tuple[int, ...],
    preferred_layer: int | None,
) -> dict:
    """Deterministic bounded-budget 2-layer grid A* between two pads on the same net."""
    track_w_mil = _to_mil(advice.track_width_mm)
    clearance_mil = _to_mil(advice.clearance_mm)
    via_dia_mil = _to_mil(advice.via_diameter_mm)
    via_hole_mil = _to_mil(advice.via_hole_mm)
    trace_radius = track_w_mil / 2.0 + clearance_mil
    via_radius = via_dia_mil / 2.0 + clearance_mil

    sx, sy = from_pad["x_mil"], from_pad["y_mil"]
    gx, gy = to_pad["x_mil"], to_pad["y_mil"]
    span = math.hypot(gx - sx, gy - sy)

    if advice.grid_step_mm is not None:
        step_mil = _to_mil(advice.grid_step_mm)
    else:
        # Deterministic grid pitch selection: fine 5 mil for tight/medium boards, 10 mil for larger spans
        if span <= 1500.0:
            step_mil = 5.0
        elif span <= 4000.0:
            step_mil = 10.0
        else:
            step_mil = 20.0

    constraints = {
        "track_width_mm": advice.track_width_mm,
        "track_width_mil": round(track_w_mil, 4),
        "clearance_mm": advice.clearance_mm,
        "clearance_mil": round(clearance_mil, 4),
        "via_diameter_mm": advice.via_diameter_mm,
        "via_hole_mm": advice.via_hole_mm,
        "board_margin_mm": advice.board_margin_mm,
        "grid_step_mil": round(step_mil, 4),
        "grid_step_mm": _mm_str(step_mil),
        "allowed_layers": list(allowed_layers),
        "preferred_layer": preferred_layer,
        "allow_45_degree": bool(advice.allow_45_degree),
        "via_cost": advice.via_cost,
        "work_budget": advice.work_budget,
        "nodes_expanded": 0,
    }

    start_layers = tuple(l for l in _pad_layers(from_pad) if l in allowed_layers)
    goal_layers = tuple(l for l in _pad_layers(to_pad) if l in allowed_layers)
    if not start_layers or not goal_layers:
        return {
            "ok": False,
            "stuck_report": _make_stuck_report(
                reason_code="layer_limit" if len(allowed_layers) == 1 else "unsupported_topology",
                summary="Endpoint pad layer is not permitted by advice.allowed_layers",
                net=obstacles.target_net,
                from_pad=_pad_summary(from_pad),
                to_pad=_pad_summary(to_pad),
                blocker_counts={},
                blocked_points=[(sx, sy), (gx, gy)],
                constraints=constraints,
            ),
        }

    # Search bounds in grid indices around origin (sx, sy)
    if obstacles.outline_geom["bbox"]:
        bb = obstacles.outline_geom["bbox"]
        min_ix = int(math.floor((bb["min_x_mil"] - sx) / step_mil)) - 1
        max_ix = int(math.ceil((bb["max_x_mil"] - sx) / step_mil)) + 1
        min_iy = int(math.floor((bb["min_y_mil"] - sy) / step_mil)) - 1
        max_iy = int(math.ceil((bb["max_y_mil"] - sy) / step_mil)) + 1
    else:
        pad_xs = [sx, gx] + [p["x"] for p in obstacles.pads]
        pad_ys = [sy, gy] + [p["y"] for p in obstacles.pads]
        margin = max(200.0, span * 0.5)
        min_ix = int(math.floor((min(pad_xs) - margin - sx) / step_mil))
        max_ix = int(math.ceil((max(pad_xs) + margin - sx) / step_mil))
        min_iy = int(math.floor((min(pad_ys) - margin - sy) / step_mil))
        max_iy = int(math.ceil((max(pad_ys) + margin - sy) / step_mil))

    def to_xy(ix: int, iy: int) -> tuple[float, float]:
        return sx + ix * step_mil, sy + iy * step_mil

    blocker_counts: dict[tuple[str, str, str, str], int] = defaultdict(int)
    blocked_points: list[tuple[float, float]] = []

    def record_blockers(hits: list[tuple[str, str, str, str]], px: float, py: float) -> None:
        for h in hits:
            blocker_counts[h] += 1
        if hits and len(blocked_points) < 512:
            blocked_points.append((px, py))

    # Build exact legal goal-portal stubs from nearby grid nodes to exact (gx, gy)
    g_ix0 = int(round((gx - sx) / step_mil))
    g_iy0 = int(round((gy - sy) / step_mil))
    goal_portals: dict[tuple[int, int, int], list[tuple[float, float]]] = {}

    def try_goal_stub(px: float, py: float, layer: int) -> list[tuple[float, float]] | None:
        if math.hypot(gx - px, gy - py) <= 1e-4:
            return []
        # Try clean orthogonal L-stubs first, then direct stub
        candidates = []
        if math.isclose(px, gx, abs_tol=1e-4) or math.isclose(py, gy, abs_tol=1e-4):
            candidates.append([(px, py), (gx, gy)])
        else:
            candidates.append([(px, py), (gx, py), (gx, gy)])
            candidates.append([(px, py), (px, gy), (gx, gy)])
            if advice.allow_45_degree:
                candidates.append([(px, py), (gx, gy)])
        for chain in candidates:
            ok = True
            for a, b in zip(chain, chain[1:]):
                hits = obstacles.check_segment(a[0], a[1], b[0], b[1], layer, trace_radius)
                if hits:
                    record_blockers(hits, (a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
                    ok = False
                    break
            if ok:
                return chain[1:]
        return None

    for gl in goal_layers:
        for dix in (-1, 0, 1):
            for diy in (-1, 0, 1):
                ix, iy = g_ix0 + dix, g_iy0 + diy
                if not (min_ix <= ix <= max_ix and min_iy <= iy <= max_iy):
                    continue
                px, py = to_xy(ix, iy)
                # Ensure grid portal point itself is legal on gl
                hits = obstacles._check_point(px, py, gl, trace_radius)
                if hits:
                    record_blockers(hits, px, py)
                    continue
                stub = try_goal_stub(px, py, gl)
                if stub is not None:
                    goal_portals[(gl, ix, iy)] = stub

    if not goal_portals:
        return {
            "ok": False,
            "stuck_report": _make_stuck_report(
                reason_code="boxed_in",
                summary="Target pad is boxed in with no legal copper entry within clearance constraints",
                net=obstacles.target_net,
                from_pad=_pad_summary(from_pad),
                to_pad=_pad_summary(to_pad),
                blocker_counts=blocker_counts,
                blocked_points=blocked_points or [(gx, gy)],
                constraints=constraints,
            ),
        }

    # Precompute deterministic movements
    if advice.allow_45_degree:
        moves = [
            (1, 0, 1000), (-1, 0, 1000), (0, 1, 1000), (0, -1, 1000),
            (1, 1, 1414), (1, -1, 1414), (-1, 1, 1414), (-1, -1, 1414),
        ]
    else:
        moves = [(1, 0, 1000), (-1, 0, 1000), (0, 1, 1000), (0, -1, 1000)]

    via_cost_int = int(round(advice.via_cost * 1000))
    non_pref_penalty_int = 150  # mild deterministic preference (0.15 grid step per move on non-preferred layer)

    def heuristic(layer: int, ix: int, iy: int) -> int:
        dx = abs(ix - g_ix0)
        dy = abs(iy - g_iy0)
        if advice.allow_45_degree:
            d = 1000 * max(dx, dy) + 414 * min(dx, dy)
        else:
            d = 1000 * (dx + dy)
        if layer not in goal_layers:
            d += via_cost_int
        return d

    # Cache point obstacle checks for speed
    point_cache: dict[tuple[int, int, int], bool] = {}
    via_cache: dict[tuple[int, int], bool] = {}

    def cell_free(layer: int, ix: int, iy: int) -> bool:
        key = (layer, ix, iy)
        cached = point_cache.get(key)
        if cached is not None:
            return cached
        px, py = to_xy(ix, iy)
        hits = obstacles._check_point(px, py, layer, trace_radius)
        if hits:
            record_blockers(hits, px, py)
            point_cache[key] = False
            return False
        point_cache[key] = True
        return True

    def via_free(ix: int, iy: int) -> bool:
        key = (ix, iy)
        cached = via_cache.get(key)
        if cached is not None:
            return cached
        px, py = to_xy(ix, iy)
        hits = obstacles._check_point(px, py, 1, via_radius, check_via=True)
        if hits:
            record_blockers(hits, px, py)
            via_cache[key] = False
            return False
        via_cache[key] = True
        return True

    # Initialize A* from exact start pad (0, 0) on valid start layers
    heap: list[tuple[int, int, int, int, int, int]] = []
    g_score: dict[tuple[int, int, int], int] = {}
    parent: dict[tuple[int, int, int], tuple[int, int, int] | None] = {}
    closed: set[tuple[int, int, int]] = set()

    for sl in start_layers:
        start_node = (sl, 0, 0)
        # Note: start_node (0,0) is the center of from_pad itself (same net), so allow starting there
        # even if from_pad is near another pad unless a foreign obstacle actually overlaps (sx, sy).
        hits0 = obstacles._check_point(sx, sy, sl, trace_radius)
        if hits0:
            record_blockers(hits0, sx, sy)
            continue
        point_cache[start_node] = True
        h0 = heuristic(sl, 0, 0)
        g_score[start_node] = 0
        parent[start_node] = None
        heapq.heappush(heap, (h0, h0, 0, sl, 0, 0))

    if not heap:
        return {
            "ok": False,
            "stuck_report": _make_stuck_report(
                reason_code="boxed_in",
                summary="Start pad is boxed in with no legal copper exit within clearance constraints",
                net=obstacles.target_net,
                from_pad=_pad_summary(from_pad),
                to_pad=_pad_summary(to_pad),
                blocker_counts=blocker_counts,
                blocked_points=blocked_points or [(sx, sy)],
                constraints=constraints,
            ),
        }

    nodes_expanded = 0
    found_goal: tuple[int, int, int] | None = None
    can_switch_layer = len(allowed_layers) == 2

    while heap and nodes_expanded < advice.work_budget:
        f_cur, h_cur, g_cur, layer, ix, iy = heapq.heappop(heap)
        node = (layer, ix, iy)
        if node in closed:
            continue
        closed.add(node)
        nodes_expanded += 1

        if node in goal_portals:
            found_goal = node
            break

        px, py = to_xy(ix, iy)
        # Expand spatial neighbors
        for dx, dy, step_cost in moves:
            nx, ny = ix + dx, iy + dy
            if not (min_ix <= nx <= max_ix and min_iy <= ny <= max_iy):
                continue
            nnode = (layer, nx, ny)
            if nnode in closed:
                continue
            if not cell_free(layer, nx, ny):
                continue
            # For 45-degree diagonal moves, also verify the segment doesn't clip a corner obstacle
            if dx != 0 and dy != 0:
                npx, npy = to_xy(nx, ny)
                seg_hits = obstacles.check_segment(px, py, npx, npy, layer, trace_radius)
                if seg_hits:
                    record_blockers(seg_hits, (px + npx) / 2.0, (py + npy) / 2.0)
                    continue
            else:
                npx, npy = to_xy(nx, ny)
            extra = 0
            if preferred_layer is not None and layer != preferred_layer:
                extra += non_pref_penalty_int
            soft = obstacles.soft_penalty(npx, npy, layer)
            if soft > 0:
                extra += int(round(soft * 1000))
            # Mild bend penalty to keep traces clean and rectilinear
            prev = parent.get(node)
            if prev is not None and prev[0] == layer:
                pdx, pdy = ix - prev[1], iy - prev[2]
                if (pdx, pdy) != (dx, dy):
                    extra += 80
            ng = g_cur + step_cost + extra
            if ng < g_score.get(nnode, 1 << 60):
                g_score[nnode] = ng
                parent[nnode] = node
                nh = heuristic(layer, nx, ny)
                heapq.heappush(heap, (ng + nh, nh, ng, layer, nx, ny))

        # Expand via layer transition (never place via right on top of start pad unless start is through-hole, wait: avoid via at (0,0) on SMD pad)
        if can_switch_layer:
            other_layer = 2 if layer == 1 else 1
            vnode = (other_layer, ix, iy)
            if vnode not in closed and (ix != 0 or iy != 0):
                if via_free(ix, iy) and cell_free(other_layer, ix, iy):
                    ng = g_cur + via_cost_int
                    if ng < g_score.get(vnode, 1 << 60):
                        g_score[vnode] = ng
                        parent[vnode] = node
                        nh = heuristic(other_layer, ix, iy)
                        heapq.heappush(heap, (ng + nh, nh, ng, other_layer, ix, iy))

    constraints["nodes_expanded"] = nodes_expanded

    if found_goal is None:
        if nodes_expanded >= advice.work_budget and heap:
            reason: Literal["boxed_in", "no_legal_path", "drc_violation", "layer_limit", "out_of_budget", "unsupported_topology"] = "out_of_budget"
            summary = f"A* router exhausted work_budget ({advice.work_budget} node expansions) before reaching target pad"
        elif nodes_expanded <= 20:
            reason = "boxed_in"
            summary = f"Start pad region is boxed in ({nodes_expanded} reachable grid cells)"
        elif len(allowed_layers) == 1:
            reason = "layer_limit"
            summary = f"No legal path on single allowed layer {allowed_layers[0]}; blocking obstacles require layer change or clearance relief"
        else:
            reason = "no_legal_path"
            summary = f"No legal conflict-free 2-layer path found after exploring {nodes_expanded} reachable grid nodes"
        return {
            "ok": False,
            "stuck_report": _make_stuck_report(
                reason_code=reason,
                summary=summary,
                net=obstacles.target_net,
                from_pad=_pad_summary(from_pad),
                to_pad=_pad_summary(to_pad),
                blocker_counts=blocker_counts,
                blocked_points=blocked_points,
                constraints=constraints,
            ),
        }

    # Reconstruct path
    chain_nodes: list[tuple[int, int, int]] = []
    cur: tuple[int, int, int] | None = found_goal
    while cur is not None:
        chain_nodes.append(cur)
        cur = parent[cur]
    chain_nodes.reverse()

    raw_lines: list[dict] = []
    vias: list[dict] = []
    for a, b in zip(chain_nodes, chain_nodes[1:]):
        la, ixa, iya = a
        lb, ixb, iyb = b
        xa, ya = to_xy(ixa, iya)
        xb, yb = to_xy(ixb, iyb)
        if la != lb:
            vias.append({
                "net": obstacles.target_net,
                "x": round(xa, 4),
                "y": round(ya, 4),
                "holeDiameter": round(via_hole_mil, 4),
                "diameter": round(via_dia_mil, 4),
            })
        else:
            raw_lines.append({
                "net": obstacles.target_net,
                "layer": la,
                "startX": round(xa, 4),
                "startY": round(ya, 4),
                "endX": round(xb, 4),
                "endY": round(yb, 4),
                "width": round(track_w_mil, 4),
            })

    # Append exact goal portal stub to reach exact pad center (gx, gy)
    gl, gix, giy = found_goal
    prev_x, prev_y = to_xy(gix, giy)
    for tx, ty in goal_portals[found_goal]:
        raw_lines.append({
            "net": obstacles.target_net,
            "layer": gl,
            "startX": round(prev_x, 4),
            "startY": round(prev_y, 4),
            "endX": round(tx, 4),
            "endY": round(ty, 4),
            "width": round(track_w_mil, 4),
        })
        prev_x, prev_y = tx, ty

    lines = _simplify_segments(raw_lines)

    # Continuous clearance re-verification on simplified segments & vias
    for ln in lines:
        hits = obstacles.check_segment(ln["startX"], ln["startY"], ln["endX"], ln["endY"], ln["layer"], trace_radius)
        if hits:
            record_blockers(hits, (ln["startX"] + ln["endX"]) / 2.0, (ln["startY"] + ln["endY"]) / 2.0)
            return {
                "ok": False,
                "stuck_report": _make_stuck_report(
                    reason_code="no_legal_path",
                    summary="Simplified route failed continuous clearance re-verification against foreign obstacles",
                    net=obstacles.target_net,
                    from_pad=_pad_summary(from_pad),
                    to_pad=_pad_summary(to_pad),
                    blocker_counts=blocker_counts,
                    blocked_points=blocked_points,
                    constraints=constraints,
                ),
            }
    for v in vias:
        hits = obstacles._check_point(v["x"], v["y"], 1, via_radius, check_via=True)
        if hits:
            record_blockers(hits, v["x"], v["y"])
            return {
                "ok": False,
                "stuck_report": _make_stuck_report(
                    reason_code="no_legal_path",
                    summary="Planned via failed continuous clearance re-verification against foreign obstacles",
                    net=obstacles.target_net,
                    from_pad=_pad_summary(from_pad),
                    to_pad=_pad_summary(to_pad),
                    blocker_counts=blocker_counts,
                    blocked_points=blocked_points,
                    constraints=constraints,
                ),
            }

    total_len_mil = sum(math.hypot(l["endX"] - l["startX"], l["endY"] - l["startY"]) for l in lines)
    return {
        "ok": True,
        "lines": lines,
        "vias": vias,
        "nodes_expanded": nodes_expanded,
        "total_length_mil": round(total_len_mil, 4),
        "total_length_mm": _mm_str(total_len_mil),
        "constraints": constraints,
        "from_pad": _pad_summary(from_pad),
        "to_pad": _pad_summary(to_pad),
    }


def plan_pcb_route(
    snapshot: dict,
    *,
    net: str,
    from_pad: PcbPadRef | dict | None = None,
    to_pad: PcbPadRef | dict | None = None,
    advice: RoutingAdvice | dict | None = None,
) -> dict:
    """Plan deterministic 2-layer PCB route for a net or explicit pad pair.

    Returns `{ok: True, lines, vias, connections, ...}` or `{ok: False, stuck_report: {...}}`.
    """
    if not isinstance(net, str) or not net.strip() or len(net) > 128:
        raise EdaError("INVALID_ARGUMENT", "route_pcb_net requires a non-empty bounded net name")
    adv = advice if isinstance(advice, RoutingAdvice) else RoutingAdvice.model_validate(advice or {})
    if adv.via_hole_mm >= adv.via_diameter_mm - 0.05:
        raise EdaError("INVALID_ARGUMENT", "advice.via_diameter_mm must exceed advice.via_hole_mm by at least 0.05 mm")

    if adv.allowed_layers is None:
        allowed_layers = (1, 2)
    else:
        allowed_layers = tuple(sorted({normalize_pcb_layer(l) for l in adv.allowed_layers}))
    preferred_layer = normalize_pcb_layer(adv.preferred_layer) if adv.preferred_layer is not None else None
    if preferred_layer is not None and preferred_layer not in allowed_layers:
        raise EdaError("INVALID_ARGUMENT", "advice.preferred_layer must be included in advice.allowed_layers")

    # Resolve pairs to route
    pairs: list[tuple[dict, dict]] = []
    if (from_pad is None) != (to_pad is None):
        raise EdaError("INVALID_ARGUMENT", "Provide both from_pad and to_pad, or omit both to route open connections on the net")
    if from_pad is not None and to_pad is not None:
        pa = resolve_pcb_pad(snapshot, from_pad)
        pb = resolve_pcb_pad(snapshot, to_pad)
        if pa["primitive_id"] == pb["primitive_id"]:
            raise EdaError("INVALID_ARGUMENT", "from_pad and to_pad cannot refer to the same pad")
        if pa["net"] != net or pb["net"] != net:
            raise EdaError("TARGET_MISMATCH", f"Both target pads must belong to net {net}")
        if math.hypot(pa["x_mil"] - pb["x_mil"], pa["y_mil"] - pb["y_mil"]) <= 1e-4:
            return {
                "ok": False,
                "stuck_report": _make_stuck_report(
                    reason_code="unsupported_topology",
                    summary="Target pads share identical coordinates",
                    net=net, from_pad=_pad_summary(pa), to_pad=_pad_summary(pb),
                    blocker_counts={}, blocked_points=[(pa["x_mil"], pa["y_mil"])],
                    constraints={"work_budget": adv.work_budget, "allowed_layers": list(allowed_layers)},
                ),
            }
        pairs.append((pa, pb))
    else:
        all_pads = [p for p in _all_snapshot_pads(snapshot) if p["net"] == net]
        if len(all_pads) < 2:
            return {
                "ok": False,
                "stuck_report": _make_stuck_report(
                    reason_code="unsupported_topology",
                    summary="Target net has fewer than 2 pads on the PCB",
                    net=net, from_pad=_pad_summary(all_pads[0]) if all_pads else None, to_pad=None,
                    blocker_counts={}, blocked_points=[],
                    constraints={"work_budget": adv.work_budget, "allowed_layers": list(allowed_layers)},
                ),
            }
        open_pairs = _geometric_open_pairs(snapshot, net_filter=net)
        if not open_pairs:
            raise EdaError("INVALID_ARGUMENT", f"Net {net} has no remaining open connections to route")
        if len(open_pairs) > MAX_CONNECTIONS_PER_ROUTE:
            return {
                "ok": False,
                "stuck_report": _make_stuck_report(
                    reason_code="unsupported_topology",
                    summary=f"Net has {len(open_pairs)} open connections exceeding per-call bound ({MAX_CONNECTIONS_PER_ROUTE}); specify explicit from_pad/to_pad",
                    net=net, from_pad=_pad_summary(open_pairs[0]["from_pad"]), to_pad=_pad_summary(open_pairs[0]["to_pad"]),
                    blocker_counts={}, blocked_points=[],
                    constraints={"work_budget": adv.work_budget, "allowed_layers": list(allowed_layers)},
                ),
            }
        pairs = [(p["from_pad"], p["to_pad"]) for p in open_pairs]

    all_lines: list[dict] = []
    all_vias: list[dict] = []
    routed_connections: list[dict] = []
    total_nodes = 0
    extra_lines: list[dict] = []
    extra_vias: list[dict] = []

    for pa, pb in pairs:
        obstacles = _build_obstacles(snapshot, net, adv, extra_same_net_lines=extra_lines, extra_same_net_vias=extra_vias)
        step = _route_single_pair(obstacles, pa, pb, adv, allowed_layers=allowed_layers, preferred_layer=preferred_layer)
        if not step["ok"]:
            return step
        all_lines.extend(step["lines"])
        all_vias.extend(step["vias"])
        total_nodes += step["nodes_expanded"]
        routed_connections.append({
            "from_pad": step["from_pad"],
            "to_pad": step["to_pad"],
            "line_count": len(step["lines"]),
            "via_count": len(step["vias"]),
            "length_mm": step["total_length_mm"],
            "nodes_expanded": step["nodes_expanded"],
        })
        for ln in step["lines"]:
            extra_lines.append({"ax": ln["startX"], "ay": ln["startY"], "bx": ln["endX"], "by": ln["endY"],
                                "hw": ln["width"] / 2.0, "layer": ln["layer"], "net": net, "id": "planned"})
        for v in step["vias"]:
            extra_vias.append({"x": v["x"], "y": v["y"], "r": v["diameter"] / 2.0, "net": net, "id": "planned"})

    total_len_mil = sum(math.hypot(l["endX"] - l["startX"], l["endY"] - l["startY"]) for l in all_lines)
    return {
        "ok": True,
        "net": net,
        "lines": all_lines,
        "vias": all_vias,
        "connections": routed_connections,
        "total_line_count": len(all_lines),
        "total_via_count": len(all_vias),
        "total_length_mil": round(total_len_mil, 4),
        "total_length_mm": _mm_str(total_len_mil),
        "total_nodes_expanded": total_nodes,
        "constraints": {
            "track_width_mm": adv.track_width_mm,
            "clearance_mm": adv.clearance_mm,
            "via_diameter_mm": adv.via_diameter_mm,
            "via_hole_mm": adv.via_hole_mm,
            "board_margin_mm": adv.board_margin_mm,
            "allowed_layers": list(allowed_layers),
            "preferred_layer": preferred_layer,
            "allow_45_degree": bool(adv.allow_45_degree),
            "via_cost": adv.via_cost,
            "work_budget": adv.work_budget,
            "nodes_expanded": total_nodes,
        },
    }


# ---------------------------------------------------------------------------
# Controlled Copper Pour planner (verified on 4.1.128 PCB_PrimitivePour)
# ---------------------------------------------------------------------------

def _polygon_signed_area(poly: list[tuple[float, float]]) -> float:
    area = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return area / 2.0


def _inset_simple_polygon(poly: list[tuple[float, float]], inset_mil: float) -> list[tuple[float, float]]:
    """Compute exact inward parallel edge offset for a closed simple polygon."""
    if len(poly) < 3:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Board outline polygon has fewer than 3 vertices")
    area = _polygon_signed_area(poly)
    if abs(area) <= 1e-3:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Board outline polygon has zero area")
    # Ensure CCW winding so inward normal of edge (dx, dy) is (-dy, dx) / len
    pts = list(poly) if area > 0 else list(reversed(poly))
    n = len(pts)
    offset_lines: list[tuple[tuple[float, float], tuple[float, float]]] = []
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        dx, dy = x2 - x1, y2 - y1
        seg_len = math.hypot(dx, dy)
        if seg_len <= 1e-6:
            continue
        nx, ny = -dy / seg_len, dx / seg_len  # inward unit normal for CCW
        offset_lines.append(((x1 + nx * inset_mil, y1 + ny * inset_mil), (dx, dy)))
    if len(offset_lines) < 3:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Board outline polygon has insufficient non-degenerate edges")
    inset_pts: list[tuple[float, float]] = []
    m = len(offset_lines)
    for i in range(m):
        (p1x, p1y), (d1x, d1y) = offset_lines[i - 1]
        (p2x, p2y), (d2x, d2y) = offset_lines[i]
        denom = d1x * d2y - d1y * d2x
        if abs(denom) <= 1e-9:
            inset_pts.append((round(p2x, 4), round(p2y, 4)))
            continue
        t = ((p2x - p1x) * d2y - (p2y - p1y) * d2x) / denom
        ix, iy = p1x + t * d1x, p1y + t * d1y
        if not (math.isfinite(ix) and math.isfinite(iy)):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Board outline inset produced non-finite vertex")
        inset_pts.append((round(ix, 4), round(iy, 4)))
    if _polygon_signed_area(inset_pts) <= 1.0:
        raise EdaError("INVALID_ARGUMENT", "inset_mm is too large for the board outline")
    # Verify no self-intersection and all vertices remain inside the original outline
    orig_segs = [(pts[i], pts[(i + 1) % n]) for i in range(n)]
    for vx, vy in inset_pts:
        if point_in_closed_polygons(vx, vy, [pts], orig_segs) is not True:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Complex/concave board outline inset escaped outline; provide explicit polygon_mm")
        min_d = min(_point_to_segment_dist(vx, vy, a[0], a[1], b[0], b[1]) for a, b in orig_segs)
        if min_d < inset_mil * 0.85:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Board outline inset collapsed near a sharp corner; provide explicit polygon_mm")
    return inset_pts


def plan_pcb_pour(
    snapshot: dict,
    *,
    net: str,
    layer: int | str,
    inset_mm: float = 0.5,
    polygon_mm: list[tuple[float, float]] | None = None,
    fill_method: Literal["solid", "45grid", "90grid"] = "solid",
    preserve_silos: bool = False,
    pour_name: str | None = None,
    pour_priority: int = 1,
    line_width_mm: float = DEFAULT_TRACK_WIDTH_MM,
) -> dict:
    """Validate and plan a controlled copper pour boundary for PCB_PrimitivePour.create."""
    if not isinstance(net, str) or not net.strip() or len(net) > 128:
        raise EdaError("INVALID_ARGUMENT", "pour_pcb_copper requires a non-empty board net name")
    target_layer = normalize_pcb_layer(layer)
    _finite_number(inset_mm, name="inset_mm", lo=0.1, hi=10.0)
    _finite_number(line_width_mm, name="line_width_mm", lo=0.1, hi=5.0)
    if isinstance(pour_priority, bool) or not isinstance(pour_priority, int) or not (0 <= pour_priority <= 100):
        raise EdaError("INVALID_ARGUMENT", "pour_priority must be an integer in [0, 100]")

    # Measured 4.1.128 rule: PCB_PrimitivePour.create rejects unknown/empty net names.
    board_nets = {str(n.get("net") or "") for n in snapshot.get("nets") or []}
    pad_nets = {p["net"] for p in _all_snapshot_pads(snapshot) if p["net"]}
    known_nets = (board_nets | pad_nets) - {""}
    if net not in known_nets:
        raise EdaError("TARGET_MISMATCH", f"Net {net} does not exist on the bound PCB")

    outline_geom = extract_outline_geometry(snapshot.get("outlines") or [])
    if polygon_mm is not None:
        if not isinstance(polygon_mm, list) or not (3 <= len(polygon_mm) <= 128):
            raise EdaError("INVALID_ARGUMENT", "polygon_mm must contain between 3 and 128 [x_mm, y_mm] vertices")
        pts_mil = [(_to_mil(float(x)), _to_mil(float(y))) for x, y in polygon_mm]
        if len(pts_mil) >= 4 and math.hypot(pts_mil[0][0] - pts_mil[-1][0], pts_mil[0][1] - pts_mil[-1][1]) <= 1e-3:
            pts_mil = pts_mil[:-1]
        if len(pts_mil) < 3 or abs(_polygon_signed_area(pts_mil)) <= 1.0:
            raise EdaError("INVALID_ARGUMENT", "polygon_mm must enclose a non-zero area")
        if outline_geom["closed_polygons"]:
            for vx, vy in pts_mil:
                if point_in_closed_polygons(vx, vy, outline_geom["closed_polygons"], outline_geom["segments"]) is False:
                    raise EdaError("INVALID_ARGUMENT", "Pour polygon_mm vertex lies outside the closed board outline")
        boundary_source = "explicit_polygon_mm"
    else:
        if not outline_geom["closed_polygons"]:
            raise EdaError("UNSUPPORTED_CAPABILITY", "No closed board outline exists; supply explicit polygon_mm for pour_pcb_copper")
        # Pick the largest closed outline polygon as the outer board contour
        outer = max(outline_geom["closed_polygons"], key=lambda poly: abs(_polygon_signed_area(poly)))
        pts_mil = _inset_simple_polygon(outer, _to_mil(inset_mm))
        boundary_source = "board_outline_inset"

    # JLCEDA TPCB_PolygonSourceArray: [x0, y0, "L", x1, y1, ..., x0, y0]
    poly_source: list[Any] = [round(pts_mil[0][0], 4), round(pts_mil[0][1], 4), "L"]
    for vx, vy in pts_mil[1:]:
        poly_source.extend([round(vx, 4), round(vy, 4)])
    poly_source.extend([round(pts_mil[0][0], 4), round(pts_mil[0][1], 4)])

    # Check whether same-net copper exists on target_layer (informs preserve_silos warning)
    all_pads = _all_snapshot_pads(snapshot)
    same_net_on_layer = (
        any(p["net"] == net and target_layer in _pad_layers(p) for p in all_pads)
        or any(str(v.get("net") or "") == net for v in snapshot.get("vias") or [])
        or any(str(l.get("net") or "") == net and int(l.get("layer") or 0) == target_layer for l in snapshot.get("lines") or [])
    )
    warnings: list[str] = []
    if not preserve_silos and not same_net_on_layer:
        warnings.append("No same-net pad, via, or track exists on this layer; with preserve_silos=false JLCEDA strips disconnected copper islands (rebuilt fill count may be 0)")

    xs = [p[0] for p in pts_mil]
    ys = [p[1] for p in pts_mil]
    effective_name = (pour_name or f"MCP_{net}_L{target_layer}")[:64]
    line_width_mil = round(_to_mil(line_width_mm), 4)
    return {
        "net": net,
        "layer": target_layer,
        "fill_method": fill_method,
        "preserve_silos": bool(preserve_silos),
        "pour_name": effective_name,
        "pour_priority": pour_priority,
        "line_width_mil": line_width_mil,
        "line_width_mm": line_width_mm,
        "inset_mm": inset_mm if polygon_mm is None else None,
        "boundary_source": boundary_source,
        "polygon_source": poly_source,
        "polygon_vertices_mm": [[_mm_str(vx), _mm_str(vy)] for vx, vy in pts_mil],
        "bbox_mm": {
            "min_x_mm": _mm_str(min(xs)), "min_y_mm": _mm_str(min(ys)),
            "max_x_mm": _mm_str(max(xs)), "max_y_mm": _mm_str(max(ys)),
        },
        "same_net_copper_present_on_layer": same_net_on_layer,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# Immutable Session Routing History & Pre-existing Copper Protection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RoutingState:
    state_id: str
    parent_state_id: str | None
    action: str
    created_at: str
    revision: str
    summary: dict
    # Logical item_key -> immutable item dict: {item_key, kind, net, layer, primitive_id, geometry}
    active_items: dict[str, dict]


class RoutingHistory:
    """Append-only immutable routing state chain with ironclad pre-existing copper protection."""

    def __init__(self, snapshot: dict, revision: str):
        self.preexisting_line_ids: frozenset[str] = frozenset(
            l["primitiveId"] for l in (snapshot.get("lines") or []) if l.get("primitiveId")
        )
        self.preexisting_via_ids: frozenset[str] = frozenset(
            v["primitiveId"] for v in (snapshot.get("vias") or []) if v.get("primitiveId")
        )
        self.preexisting_pour_ids: frozenset[str] = frozenset(
            p["primitiveId"] for p in (snapshot.get("pours") or []) if p.get("primitiveId")
        )
        self._item_seq = 0
        self._state_seq = 0
        initial = RoutingState(
            state_id="rt-0000",
            parent_state_id=None,
            action="initial_baseline",
            created_at=datetime.now(timezone.utc).isoformat(),
            revision=revision,
            summary={
                "protected_preexisting_lines": len(self.preexisting_line_ids),
                "protected_preexisting_vias": len(self.preexisting_via_ids),
                "protected_preexisting_pours": len(self.preexisting_pour_ids),
            },
            active_items={},
        )
        self._states: list[RoutingState] = [initial]
        self._by_id: dict[str, RoutingState] = {initial.state_id: initial}
        self.current_state_id: str = initial.state_id

    @property
    def current(self) -> RoutingState:
        return self._by_id[self.current_state_id]

    def _next_item_key(self, kind: str) -> str:
        self._item_seq += 1
        return f"{kind}-{self._item_seq:04d}"

    def _next_state_id(self) -> str:
        self._state_seq += 1
        return f"rt-{self._state_seq:04d}"

    def _assert_not_preexisting(self, kind: str, primitive_id: str) -> None:
        if (kind == "line" and primitive_id in self.preexisting_line_ids
                or kind == "via" and primitive_id in self.preexisting_via_ids
                or kind == "pour" and primitive_id in self.preexisting_pour_ids):
            raise EdaError("UNSUPPORTED_CAPABILITY", f"Refused: pre-existing {kind} {primitive_id} is strictly protected")

    def record_added(
        self,
        *,
        action: str,
        revision: str,
        summary: dict,
        lines: list[dict] | None = None,
        vias: list[dict] | None = None,
        pours: list[dict] | None = None,
    ) -> RoutingState:
        items = dict(self.current.active_items)
        for ln in lines or []:
            pid = ln["primitiveId"]
            self._assert_not_preexisting("line", pid)
            key = self._next_item_key("line")
            items[key] = {
                "item_key": key, "kind": "line", "net": str(ln.get("net") or ""),
                "layer": int(ln["layer"]), "primitive_id": pid,
                "geometry": {
                    "net": str(ln.get("net") or ""), "layer": int(ln["layer"]),
                    "startX": float(ln["startX"]), "startY": float(ln["startY"]),
                    "endX": float(ln["endX"]), "endY": float(ln["endY"]),
                    "width": float(ln["width"]),
                },
            }
        for v in vias or []:
            pid = v["primitiveId"]
            self._assert_not_preexisting("via", pid)
            key = self._next_item_key("via")
            items[key] = {
                "item_key": key, "kind": "via", "net": str(v.get("net") or ""),
                "layer": None, "primitive_id": pid,
                "geometry": {
                    "net": str(v.get("net") or ""), "x": float(v["x"]), "y": float(v["y"]),
                    "holeDiameter": float(v["holeDiameter"]), "diameter": float(v["diameter"]),
                },
            }
        for p in pours or []:
            pid = p["primitiveId"]
            self._assert_not_preexisting("pour", pid)
            key = self._next_item_key("pour")
            items[key] = {
                "item_key": key, "kind": "pour", "net": str(p.get("net") or ""),
                "layer": int(p["layer"]), "primitive_id": pid,
                "geometry": {
                    "net": str(p.get("net") or ""), "layer": int(p["layer"]),
                    "polygon_source": list(p["polygon_source"]),
                    "fill_method": p["fill_method"], "preserve_silos": bool(p["preserve_silos"]),
                    "pour_name": p["pour_name"], "pour_priority": int(p["pour_priority"]),
                    "line_width_mil": float(p["line_width_mil"]),
                },
            }
        state = RoutingState(
            state_id=self._next_state_id(),
            parent_state_id=self.current_state_id,
            action=action,
            created_at=datetime.now(timezone.utc).isoformat(),
            revision=revision,
            summary=summary,
            active_items=items,
        )
        self._states.append(state)
        self._by_id[state.state_id] = state
        self.current_state_id = state.state_id
        return state

    def record_transition(
        self,
        *,
        action: str,
        parent_state_id: str,
        revision: str,
        summary: dict,
        deleted_item_keys: list[str],
        restored_items: dict[str, dict],
    ) -> RoutingState:
        items = {k: v for k, v in self.current.active_items.items() if k not in set(deleted_item_keys)}
        for key, item in restored_items.items():
            self._assert_not_preexisting(item["kind"], item["primitive_id"])
            items[key] = item
        state = RoutingState(
            state_id=self._next_state_id(),
            parent_state_id=parent_state_id,
            action=action,
            created_at=datetime.now(timezone.utc).isoformat(),
            revision=revision,
            summary=summary,
            active_items=items,
        )
        self._states.append(state)
        self._by_id[state.state_id] = state
        self.current_state_id = state.state_id
        return state

    def plan_rip(self, net: str, snapshot: dict, *, include_pours: bool = True) -> dict:
        if not isinstance(net, str) or not net.strip() or len(net) > 128:
            raise EdaError("INVALID_ARGUMENT", "rip_pcb_net requires a non-empty bounded net name")
        live_lines = {l["primitiveId"]: l for l in snapshot.get("lines") or []}
        live_vias = {v["primitiveId"]: v for v in snapshot.get("vias") or []}
        live_pours = {p["primitiveId"]: p for p in snapshot.get("pours") or []}

        delete_lines: list[str] = []
        delete_vias: list[str] = []
        delete_pours: list[str] = []
        deleted_keys: list[str] = []

        for key, item in sorted(self.current.active_items.items()):
            if item["net"] != net:
                continue
            kind, pid = item["kind"], item["primitive_id"]
            if kind == "pour" and not include_pours:
                continue
            self._assert_not_preexisting(kind, pid)
            if kind == "line":
                live = live_lines.get(pid)
                if not live:
                    raise EdaError("SOURCE_CHANGED", f"Tracked line {pid} is missing from live PCB snapshot")
                if live.get("locked") is True:
                    raise EdaError("UNSUPPORTED_CAPABILITY", f"Tracked line {pid} is locked and cannot be ripped")
                delete_lines.append(pid)
                deleted_keys.append(key)
            elif kind == "via":
                live = live_vias.get(pid)
                if not live:
                    raise EdaError("SOURCE_CHANGED", f"Tracked via {pid} is missing from live PCB snapshot")
                if live.get("locked") is True:
                    raise EdaError("UNSUPPORTED_CAPABILITY", f"Tracked via {pid} is locked and cannot be ripped")
                delete_vias.append(pid)
                deleted_keys.append(key)
            elif kind == "pour":
                live = live_pours.get(pid)
                if not live:
                    raise EdaError("SOURCE_CHANGED", f"Tracked pour {pid} is missing from live PCB snapshot")
                if live.get("locked") is True:
                    raise EdaError("UNSUPPORTED_CAPABILITY", f"Tracked pour {pid} is locked and cannot be ripped")
                delete_pours.append(pid)
                deleted_keys.append(key)

        if not deleted_keys:
            # Check if pre-existing copper exists on this net to give a crystal-clear protection reason
            has_preexisting = (
                any(str(l.get("net") or "") == net and l["primitiveId"] in self.preexisting_line_ids for l in snapshot.get("lines") or [])
                or any(str(v.get("net") or "") == net and v["primitiveId"] in self.preexisting_via_ids for v in snapshot.get("vias") or [])
                or any(str(p.get("net") or "") == net and p["primitiveId"] in self.preexisting_pour_ids for p in snapshot.get("pours") or [])
            )
            if has_preexisting:
                raise EdaError("UNSUPPORTED_CAPABILITY",
                               f"No session-tracked copper exists on net {net}; pre-existing board copper is strictly protected and cannot be ripped")
            raise EdaError("TARGET_MISMATCH", f"No session-tracked copper primitives exist for net {net}")

        return {
            "net": net,
            "parent_state_id": self.current_state_id,
            "delete_line_ids": delete_lines,
            "delete_via_ids": delete_vias,
            "delete_pour_ids": delete_pours,
            "deleted_item_keys": deleted_keys,
            "restore_lines": [],
            "restore_vias": [],
            "restore_pours": [],
            "rebuild_layers": sorted({int(live_pours[pid]["layer"]) for pid in delete_pours if pid in live_pours}),
        }

    def plan_rollback(self, target_state_id: str, snapshot: dict) -> dict:
        if target_state_id not in self._by_id:
            raise EdaError("TARGET_MISMATCH", f"Routing state {target_state_id} does not exist in this session history")
        if target_state_id == self.current_state_id:
            raise EdaError("INVALID_ARGUMENT", f"PCB routing session is already at state {target_state_id}")

        target_state = self._by_id[target_state_id]
        cur_items = self.current.active_items
        tgt_items = target_state.active_items

        live_lines = {l["primitiveId"]: l for l in snapshot.get("lines") or []}
        live_vias = {v["primitiveId"]: v for v in snapshot.get("vias") or []}
        live_pours = {p["primitiveId"]: p for p in snapshot.get("pours") or []}

        delete_lines: list[str] = []
        delete_vias: list[str] = []
        delete_pours: list[str] = []
        deleted_keys: list[str] = []

        for key in sorted(set(cur_items) - set(tgt_items)):
            item = cur_items[key]
            kind, pid = item["kind"], item["primitive_id"]
            self._assert_not_preexisting(kind, pid)
            if kind == "line":
                live = live_lines.get(pid)
                if not live:
                    raise EdaError("SOURCE_CHANGED", f"Tracked line {pid} is missing from live PCB snapshot")
                if live.get("locked") is True:
                    raise EdaError("UNSUPPORTED_CAPABILITY", f"Tracked line {pid} is locked and cannot be rolled back")
                delete_lines.append(pid)
            elif kind == "via":
                live = live_vias.get(pid)
                if not live:
                    raise EdaError("SOURCE_CHANGED", f"Tracked via {pid} is missing from live PCB snapshot")
                if live.get("locked") is True:
                    raise EdaError("UNSUPPORTED_CAPABILITY", f"Tracked via {pid} is locked and cannot be rolled back")
                delete_vias.append(pid)
            elif kind == "pour":
                live = live_pours.get(pid)
                if not live:
                    raise EdaError("SOURCE_CHANGED", f"Tracked pour {pid} is missing from live PCB snapshot")
                if live.get("locked") is True:
                    raise EdaError("UNSUPPORTED_CAPABILITY", f"Tracked pour {pid} is locked and cannot be rolled back")
                delete_pours.append(pid)
            deleted_keys.append(key)

        restore_lines: list[dict] = []
        restore_vias: list[dict] = []
        restore_pours: list[dict] = []
        for key in sorted(set(tgt_items) - set(cur_items)):
            item = tgt_items[key]
            spec = {"item_key": key, **item["geometry"]}
            if item["kind"] == "line":
                restore_lines.append(spec)
            elif item["kind"] == "via":
                restore_vias.append(spec)
            elif item["kind"] == "pour":
                restore_pours.append(spec)

        rebuild_layers = sorted(
            {int(live_pours[pid]["layer"]) for pid in delete_pours if pid in live_pours}
            | {int(p["layer"]) for p in restore_pours}
        )
        return {
            "target_state_id": target_state_id,
            "parent_state_id": target_state_id,
            "rolled_back_from": self.current_state_id,
            "delete_line_ids": delete_lines,
            "delete_via_ids": delete_vias,
            "delete_pour_ids": delete_pours,
            "deleted_item_keys": deleted_keys,
            "restore_lines": restore_lines,
            "restore_vias": restore_vias,
            "restore_pours": restore_pours,
            "rebuild_layers": rebuild_layers,
        }

    def export_view(self) -> dict:
        by_net: dict[str, dict[str, int]] = defaultdict(lambda: {"lines": 0, "vias": 0, "pours": 0})
        for item in self.current.active_items.values():
            bucket = by_net[item["net"]]
            if item["kind"] == "line":
                bucket["lines"] += 1
            elif item["kind"] == "via":
                bucket["vias"] += 1
            elif item["kind"] == "pour":
                bucket["pours"] += 1

        return {
            "current_state_id": self.current_state_id,
            "state_count": len(self._states),
            "protected_preexisting": {
                "line_count": len(self.preexisting_line_ids),
                "via_count": len(self.preexisting_via_ids),
                "pour_count": len(self.preexisting_pour_ids),
            },
            "active_tracked_counts": {
                "lines": sum(1 for i in self.current.active_items.values() if i["kind"] == "line"),
                "vias": sum(1 for i in self.current.active_items.values() if i["kind"] == "via"),
                "pours": sum(1 for i in self.current.active_items.values() if i["kind"] == "pour"),
            },
            "tracked_copper_by_net": dict(sorted(by_net.items())),
            "states": [
                {
                    "state_id": st.state_id,
                    "parent_state_id": st.parent_state_id,
                    "action": st.action,
                    "created_at": st.created_at,
                    "revision": st.revision,
                    "summary": st.summary,
                    "active_item_count": len(st.active_items),
                    "is_current": st.state_id == self.current_state_id,
                }
                for st in self._states
            ],
        }
