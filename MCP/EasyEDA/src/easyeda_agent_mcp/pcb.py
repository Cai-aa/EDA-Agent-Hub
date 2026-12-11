"""Native PCB domain views, bounded spatial pad neighborhood queries, DRC normalization, and schematic-PCB parity."""
from __future__ import annotations

from decimal import Decimal
import json
import math
from .models import EdaError, Target
from .session import Sessions
from .transports.native128 import format_decimal, mil_to_mm_decimal, mm_to_mil_decimal

MAX_NEIGHBORHOOD_RADIUS_MM = 20.0
DEFAULT_NEIGHBORHOOD_RADIUS_MM = 2.0
LAYER_NAMES = {1: "Top Layer", 2: "Bottom Layer", 12: "Multi-Layer"}


def _mm_str(mil_value: float) -> str:
    return format_decimal(mil_to_mm_decimal(mil_value), 4)


def _mil_str(mil_value: float) -> str:
    return format_decimal(Decimal(str(mil_value)), 4)


def _point_to_segment_dist(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-12:
        return math.hypot(px - ax, py - ay)
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def _parse_polyline_loops(outline: dict) -> list[list[tuple[float, float]]]:
    """Extract vertex chains in mil from IPCB_Polygon discretized points or source tokens."""
    loops: list[list[tuple[float, float]]] = []
    pts = outline.get("points")
    if isinstance(pts, list) and len(pts) >= 2:
        chain: list[tuple[float, float]] = []
        if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in pts) and len(pts) % 2 == 0:
            for i in range(0, len(pts), 2):
                chain.append((float(pts[i]), float(pts[i + 1])))
        elif all(isinstance(p, (list, tuple)) and len(p) >= 2 for p in pts):
            for p in pts:
                if isinstance(p[0], (int, float)) and isinstance(p[1], (int, float)):
                    chain.append((float(p[0]), float(p[1])))
        if len(chain) >= 2:
            loops.append(chain)
            return loops
    src = outline.get("source")
    if isinstance(src, list) and len(src) >= 4:
        # JLCEDA polygon source format: [x0, y0, "L", x1, y1, x2, y2, ...] or nested arrays
        items = src if not (src and isinstance(src[0], list)) else src[0]
        if isinstance(items, list) and len(items) >= 4:
            chain = []
            idx = 0
            while idx < len(items):
                tok = items[idx]
                if isinstance(tok, str):
                    if tok == "ARC" and idx + 3 < len(items):
                        # [..., "ARC", angle, ex, ey] -> endpoint is (ex, ey)
                        ex, ey = items[idx + 2], items[idx + 3]
                        if isinstance(ex, (int, float)) and isinstance(ey, (int, float)):
                            chain.append((float(ex), float(ey)))
                        idx += 4
                        continue
                    idx += 1
                    continue
                if (idx + 1 < len(items) and isinstance(tok, (int, float)) and not isinstance(tok, bool)
                        and isinstance(items[idx + 1], (int, float)) and not isinstance(items[idx + 1], bool)):
                    chain.append((float(tok), float(items[idx + 1])))
                    idx += 2
                    continue
                idx += 1
            if len(chain) >= 2:
                loops.append(chain)
    return loops


def extract_outline_geometry(outlines: list[dict]) -> dict:
    segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    closed_polygons: list[list[tuple[float, float]]] = []
    xs: list[float] = []
    ys: list[float] = []
    for item in outlines or []:
        if not isinstance(item, dict):
            continue
        for loop in _parse_polyline_loops(item):
            for x, y in loop:
                xs.append(x)
                ys.append(y)
            for a, b in zip(loop, loop[1:]):
                if math.hypot(a[0] - b[0], a[1] - b[1]) > 1e-6:
                    segments.append((a, b))
            if len(loop) >= 4 and math.hypot(loop[0][0] - loop[-1][0], loop[0][1] - loop[-1][1]) <= 1e-3:
                closed_polygons.append(loop[:-1])
    bbox = None
    if xs and ys:
        min_x, max_x, min_y, max_y = min(xs), max(xs), min(ys), max(ys)
        bbox = {
            "min_x_mil": min_x, "max_x_mil": max_x, "min_y_mil": min_y, "max_y_mil": max_y,
            "width_mil": max_x - min_x, "height_mil": max_y - min_y,
            "min_x_mm": _mm_str(min_x), "max_x_mm": _mm_str(max_x),
            "min_y_mm": _mm_str(min_y), "max_y_mm": _mm_str(max_y),
            "width_mm": _mm_str(max_x - min_x), "height_mm": _mm_str(max_y - min_y),
        }
    return {"present": bool(segments), "outline_count": len(outlines or []),
            "segment_count": len(segments), "closed_polygon_count": len(closed_polygons),
            "segments": segments, "closed_polygons": closed_polygons, "bbox": bbox}


def point_in_closed_polygons(x: float, y: float, polygons: list[list[tuple[float, float]]],
                             segments: list[tuple[tuple[float, float], tuple[float, float]]]) -> bool | None:
    if not polygons:
        return None
    for a, b in segments:
        if _point_to_segment_dist(x, y, a[0], a[1], b[0], b[1]) <= 0.05:
            return True
    for poly in polygons:
        inside = False
        n = len(poly)
        j = n - 1
        for i in range(n):
            xi, yi = poly[i]
            xj, yj = poly[j]
            if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / (yj - yi) + xi):
                inside = not inside
            j = i
        if inside:
            return True
    return False


def board_outline_summary(outlines: list[dict]) -> dict:
    geom = extract_outline_geometry(outlines)
    return {
        "present": geom["present"],
        "outline_count": geom["outline_count"],
        "segment_count": geom["segment_count"],
        "closed_polygon_count": geom["closed_polygon_count"],
        "bbox": geom["bbox"],
    }


def _all_snapshot_pads(snapshot: dict) -> list[dict]:
    pads: list[dict] = []
    for comp in snapshot.get("components") or []:
        des = comp.get("designator", "")
        cid = comp.get("primitiveId", "")
        for p in comp.get("pins") or []:
            pads.append({
                "primitive_id": p["primitiveId"],
                "parent_component_id": cid,
                "designator": des,
                "pad_number": str(p.get("padNumber", "")),
                "net": str(p.get("net", "")),
                "layer": p.get("layer"),
                "x_mil": float(p["x"]),
                "y_mil": float(p["y"]),
                "x_mm": _mm_str(p["x"]),
                "y_mm": _mm_str(p["y"]),
                "rotation": p.get("rotation", 0),
                "shape": p.get("pad"),
                "hole": p.get("hole"),
                "pad_type": p.get("padType"),
                "locked": bool(p.get("locked", False)),
                "connected_primitives": list(p.get("connectedPrimitives") or []),
            })
    for p in snapshot.get("freePads") or []:
        pads.append({
            "primitive_id": p["primitiveId"],
            "parent_component_id": None,
            "designator": None,
            "pad_number": str(p.get("padNumber", "")),
            "net": str(p.get("net", "")),
            "layer": p.get("layer"),
            "x_mil": float(p["x"]),
            "y_mil": float(p["y"]),
            "x_mm": _mm_str(p["x"]),
            "y_mm": _mm_str(p["y"]),
            "rotation": p.get("rotation", 0),
            "shape": p.get("pad"),
            "hole": p.get("hole"),
            "pad_type": p.get("padType"),
            "locked": bool(p.get("locked", False)),
            "connected_primitives": [],
        })
    return pads


def resolve_pcb_component(snapshot: dict, component_id: str) -> dict:
    if not component_id or len(component_id) > 512:
        raise EdaError("INVALID_ARGUMENT", "A bounded PCB component identity is required")
    comps = snapshot.get("components") or []
    exact = [c for c in comps if c.get("primitiveId") == component_id]
    if len(exact) == 1:
        return exact[0]
    by_des = [c for c in comps if c.get("designator") == component_id]
    if len(by_des) == 1:
        return by_des[0]
    if len(by_des) > 1:
        raise EdaError("TARGET_MISMATCH", f"Designator {component_id} is ambiguous on PCB; supply primitiveId")
    raise EdaError("TARGET_MISMATCH", f"PCB component {component_id} was not found on the bound board")


def extract_pcb_component_pins(snapshot: dict, component_id: str) -> list[dict]:
    comp = resolve_pcb_component(snapshot, component_id)
    out = []
    for p in comp.get("pins") or []:
        out.append({
            "primitiveId": p["primitiveId"],
            "parentComponentId": comp["primitiveId"],
            "designator": comp.get("designator", ""),
            "padNumber": str(p.get("padNumber", "")),
            "net": str(p.get("net", "")),
            "layer": p.get("layer"),
            "x": p["x"],
            "y": p["y"],
            "x_mm": _mm_str(p["x"]),
            "y_mm": _mm_str(p["y"]),
            "rotation": p.get("rotation", 0),
            "pad": p.get("pad"),
            "hole": p.get("hole"),
            "padType": p.get("padType"),
            "locked": bool(p.get("locked", False)),
            "connectedPrimitives": list(p.get("connectedPrimitives") or []),
        })
    return out


def compute_pad_neighborhood(snapshot: dict, *, component_id: str | None = None,
                             pad_number: str | None = None, pad_primitive_id: str | None = None,
                             radius_mm: float = DEFAULT_NEIGHBORHOOD_RADIUS_MM,
                             offset: int = 0, limit: int = 50) -> dict:
    """Bounded local spatial observation around one PCB pad; avoids dumping the entire board."""
    if (isinstance(radius_mm, bool) or not isinstance(radius_mm, (int, float))
            or not math.isfinite(radius_mm) or radius_mm <= 0 or radius_mm > MAX_NEIGHBORHOOD_RADIUS_MM):
        raise EdaError("INVALID_ARGUMENT", f"radius_mm must be finite in (0, {MAX_NEIGHBORHOOD_RADIUS_MM}]")
    if pad_primitive_id is not None and (component_id is not None or pad_number is not None):
        raise EdaError("INVALID_ARGUMENT", "Specify either pad_primitive_id OR component_id + pad_number, not both")
    if pad_primitive_id is None and (not component_id or not pad_number):
        raise EdaError("INVALID_ARGUMENT", "Specify pad_primitive_id OR both component_id (primitiveId/designator) and pad_number")

    all_pads = _all_snapshot_pads(snapshot)
    if pad_primitive_id is not None:
        matches = [p for p in all_pads if p["primitive_id"] == pad_primitive_id]
        if len(matches) != 1:
            raise EdaError("TARGET_MISMATCH", f"PCB pad {pad_primitive_id} was not found uniquely")
        center = matches[0]
    else:
        comp = resolve_pcb_component(snapshot, component_id or "")
        matches = [p for p in all_pads if p["parent_component_id"] == comp["primitiveId"]
                   and p["pad_number"] == str(pad_number)]
        if len(matches) != 1:
            raise EdaError("TARGET_MISMATCH", f"Pad {pad_number} on component {component_id} was not found uniquely")
        center = matches[0]

    radius_mil_dec = mm_to_mil_decimal(radius_mm)
    radius_mil = float(radius_mil_dec)
    cx, cy = center["x_mil"], center["y_mil"]
    cnet, clayer = center["net"], center["layer"]

    neighbors = []
    for pad in all_pads:
        if pad["primitive_id"] == center["primitive_id"]:
            continue
        dist_mil = math.hypot(pad["x_mil"] - cx, pad["y_mil"] - cy)
        if dist_mil <= radius_mil + 1e-6:
            neighbors.append({
                "primitive_id": pad["primitive_id"],
                "parent_component_id": pad["parent_component_id"],
                "designator": pad["designator"],
                "pad_number": pad["pad_number"],
                "net": pad["net"],
                "same_net": bool(cnet) and pad["net"] == cnet,
                "layer": pad["layer"],
                "same_layer": pad["layer"] == clayer or pad["layer"] == 12 or clayer == 12,
                "x_mil": pad["x_mil"],
                "y_mil": pad["y_mil"],
                "x_mm": pad["x_mm"],
                "y_mm": pad["y_mm"],
                "distance_mil": round(dist_mil, 4),
                "distance_mm": _mm_str(dist_mil),
            })
    neighbors.sort(key=lambda item: (item["distance_mil"], item["primitive_id"]))

    # Nearby copper tracks (lines & arcs)
    track_hits = []
    for line in snapshot.get("lines") or []:
        d = _point_to_segment_dist(cx, cy, float(line["startX"]), float(line["startY"]),
                                   float(line["endX"]), float(line["endY"]))
        if d <= radius_mil + 1e-6:
            net = str(line.get("net", ""))
            track_hits.append({
                "kind": "line", "primitive_id": line["primitiveId"], "net": net,
                "same_net": bool(cnet) and net == cnet, "layer": line.get("layer"),
                "width_mil": line.get("width"), "width_mm": _mm_str(line.get("width", 0)),
                "distance_mil": round(d, 4), "distance_mm": _mm_str(d),
            })
    for arc in snapshot.get("arcs") or []:
        d = min(
            math.hypot(cx - float(arc["startX"]), cy - float(arc["startY"])),
            math.hypot(cx - float(arc["endX"]), cy - float(arc["endY"])),
            _point_to_segment_dist(cx, cy, float(arc["startX"]), float(arc["startY"]),
                                   float(arc["endX"]), float(arc["endY"])),
        )
        if d <= radius_mil + 1e-6:
            net = str(arc.get("net", ""))
            track_hits.append({
                "kind": "arc", "primitive_id": arc["primitiveId"], "net": net,
                "same_net": bool(cnet) and net == cnet, "layer": arc.get("layer"),
                "width_mil": arc.get("width"), "width_mm": _mm_str(arc.get("width", 0)),
                "distance_mil": round(d, 4), "distance_mm": _mm_str(d),
            })
    track_hits.sort(key=lambda item: (item["distance_mil"], item["primitive_id"]))

    # Nearby vias
    via_hits = []
    for via in snapshot.get("vias") or []:
        d = math.hypot(float(via["x"]) - cx, float(via["y"]) - cy)
        if d <= radius_mil + 1e-6:
            net = str(via.get("net", ""))
            via_hits.append({
                "primitive_id": via["primitiveId"], "net": net,
                "same_net": bool(cnet) and net == cnet,
                "x_mil": via["x"], "y_mil": via["y"],
                "x_mm": _mm_str(via["x"]), "y_mm": _mm_str(via["y"]),
                "diameter_mil": via.get("diameter"), "hole_diameter_mil": via.get("holeDiameter"),
                "distance_mil": round(d, 4), "distance_mm": _mm_str(d),
            })
    via_hits.sort(key=lambda item: (item["distance_mil"], item["primitive_id"]))

    # Board outline distance summary
    outline_geom = extract_outline_geometry(snapshot.get("outlines") or [])
    nearest_outline_mil = None
    if outline_geom["segments"]:
        nearest_outline_mil = min(
            _point_to_segment_dist(cx, cy, a[0], a[1], b[0], b[1])
            for a, b in outline_geom["segments"]
        )
    inside_outline = point_in_closed_polygons(cx, cy, outline_geom["closed_polygons"], outline_geom["segments"])

    page = neighbors[offset:offset + limit]
    return {
        "units": {"native": "mil", "reported": "mm_and_mil", "mm_per_mil": "0.0254"},
        "radius_mm": format_decimal(Decimal(str(radius_mm)), 4),
        "radius_mil": format_decimal(radius_mil_dec, 4),
        "target_pad": {
            **{k: v for k, v in center.items() if k != "connected_primitives"},
            "connected_primitives_count": len(center["connected_primitives"]),
            "connected_primitives": center["connected_primitives"][:20],
        },
        "neighbor_pads": page,
        "pagination": {
            "total": len(neighbors),
            "offset": offset,
            "limit": limit,
            "next_offset": offset + limit if offset + limit < len(neighbors) else None,
        },
        "nearby_tracks_summary": {
            "count": len(track_hits),
            "same_net_count": sum(1 for t in track_hits if t["same_net"]),
            "different_net_count": sum(1 for t in track_hits if not t["same_net"]),
            "nearest_distance_mil": track_hits[0]["distance_mil"] if track_hits else None,
            "nearest_distance_mm": track_hits[0]["distance_mm"] if track_hits else None,
            "samples": track_hits[:10],
        },
        "nearby_vias_summary": {
            "count": len(via_hits),
            "same_net_count": sum(1 for v in via_hits if v["same_net"]),
            "different_net_count": sum(1 for v in via_hits if not v["same_net"]),
            "nearest_distance_mil": via_hits[0]["distance_mil"] if via_hits else None,
            "nearest_distance_mm": via_hits[0]["distance_mm"] if via_hits else None,
            "samples": via_hits[:10],
        },
        "board_outline_summary": {
            "present": outline_geom["present"],
            "outline_count": outline_geom["outline_count"],
            "nearest_edge_distance_mil": round(nearest_outline_mil, 4) if nearest_outline_mil is not None else None,
            "nearest_edge_distance_mm": _mm_str(nearest_outline_mil) if nearest_outline_mil is not None else None,
            "inside_outline": inside_outline,
        },
    }


def parse_schematic_netlist_components(raw_netlist: str | dict, project_id: str | None = None) -> dict[str, dict]:
    """Parse authoritative JLCEDA 2.0.0 schematic netlist into PCB-convertible components keyed by Unique ID."""
    try:
        data = json.loads(raw_netlist) if isinstance(raw_netlist, str) else raw_netlist
        if not isinstance(data, dict) or data.get("version") != "2.0.0" or not isinstance(data.get("components"), dict):
            raise ValueError("Invalid JLCEDA 2.0.0 netlist")
        if project_id and data.get("projectId") != project_id:
            raise ValueError("Schematic netlist projectId mismatch")
        parsed: dict[str, dict] = {}
        for uid, entry in data["components"].items():
            if not isinstance(uid, str) or not uid or not isinstance(entry, dict):
                raise ValueError("Malformed netlist component")
            props = entry.get("props")
            pin_map = entry.get("pinInfoMap")
            if not isinstance(props, dict) or not isinstance(pin_map, dict):
                raise ValueError("Malformed component props/pinInfoMap")
            if str(props.get("Convert to PCB", "yes")).strip().lower() == "no":
                continue
            pins: dict[str, str] = {}
            for num, info in pin_map.items():
                if not isinstance(info, dict) or not isinstance(info.get("net"), str):
                    raise ValueError("Malformed pinInfoMap entry")
                pins[str(num)] = info["net"]
            parsed[uid] = {
                "unique_id": uid,
                "designator": str(props.get("Designator", "")),
                "footprint": str(props.get("FootprintName") or props.get("Footprint") or ""),
                "device": str(props.get("DeviceName") or props.get("Device") or ""),
                "pins": pins,
            }
        return parsed
    except (ValueError, TypeError, KeyError) as exc:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Authoritative schematic JLCEDA 2.0.0 netlist is invalid or mismatched") from exc


def compare_schematic_pcb_parity(schematic_netlist_raw: str | dict, pcb_snapshot: dict,
                                 *, project_id: str | None = None) -> dict:
    """Compare authoritative schematic netlist (eda.sch_Netlist) against live PCB components and pad nets."""
    sch_comps = parse_schematic_netlist_components(schematic_netlist_raw, project_id=project_id)
    pcb_comps = pcb_snapshot.get("components") or []

    pcb_by_uid: dict[str, list[dict]] = {}
    extra_on_pcb: list[dict] = []
    for comp in pcb_comps:
        uid = str(comp.get("uniqueId") or "")
        des = str(comp.get("designator") or "")
        synthetic_empty = not uid or (des and uid == f"UNIQUE{des}")
        if synthetic_empty or uid not in sch_comps:
            extra_on_pcb.append({
                "primitive_id": comp["primitiveId"],
                "unique_id": "" if synthetic_empty else uid,
                "designator": des,
                "footprint": (comp.get("footprint") or {}).get("name", ""),
                "reason": "empty_unique_id" if synthetic_empty else "not_in_schematic_netlist",
            })
        else:
            pcb_by_uid.setdefault(uid, []).append(comp)

    missing_on_pcb: list[dict] = []
    duplicate_on_pcb: list[dict] = []
    designator_mismatches: list[dict] = []
    pad_net_mismatches: list[dict] = []
    matched_components: list[dict] = []

    for uid in sorted(sch_comps):
        sch = sch_comps[uid]
        matches = pcb_by_uid.get(uid) or []
        if not matches:
            missing_on_pcb.append({
                "unique_id": uid,
                "designator": sch["designator"],
                "footprint": sch["footprint"],
                "pins": sch["pins"],
            })
            continue
        if len(matches) > 1:
            duplicate_on_pcb.append({
                "unique_id": uid,
                "designator": sch["designator"],
                "pcb_primitive_ids": [m["primitiveId"] for m in matches],
            })
            continue
        pcb_c = matches[0]
        if pcb_c.get("designator", "") != sch["designator"]:
            designator_mismatches.append({
                "unique_id": uid,
                "schematic_designator": sch["designator"],
                "pcb_designator": pcb_c.get("designator", ""),
                "pcb_primitive_id": pcb_c["primitiveId"],
            })
        pcb_pads: dict[str, set[str]] = {}
        for pad in pcb_c.get("pins") or []:
            pcb_pads.setdefault(str(pad.get("padNumber", "")), set()).add(str(pad.get("net", "")))
        all_pad_nums = sorted(set(sch["pins"]) | set(pcb_pads))
        for pad_num in all_pad_nums:
            sch_net = sch["pins"].get(pad_num)
            actual_nets = sorted(pcb_pads.get(pad_num, set()))
            if sch_net is None:
                # Extra mechanical/NC pad on footprint with no net is acceptable if unassigned; flag if netted.
                if any(n for n in actual_nets):
                    pad_net_mismatches.append({
                        "unique_id": uid, "designator": sch["designator"],
                        "pcb_primitive_id": pcb_c["primitiveId"], "pad_number": pad_num,
                        "schematic_net": None, "pcb_nets": actual_nets,
                    })
                continue
            if len(actual_nets) != 1 or actual_nets[0] != sch_net:
                pad_net_mismatches.append({
                    "unique_id": uid, "designator": sch["designator"],
                    "pcb_primitive_id": pcb_c["primitiveId"], "pad_number": pad_num,
                    "schematic_net": sch_net, "pcb_nets": actual_nets,
                })
        matched_components.append({
            "unique_id": uid,
            "designator": sch["designator"],
            "pcb_primitive_id": pcb_c["primitiveId"],
            "pad_count": len(pcb_c.get("pins") or []),
        })

    in_sync = not (missing_on_pcb or extra_on_pcb or duplicate_on_pcb or designator_mismatches or pad_net_mismatches)
    return {
        "status": "matched" if in_sync else "mismatch",
        "authoritative_schematic_source": "eda.sch_Netlist",
        "summary": {
            "schematic_component_count": len(sch_comps),
            "pcb_component_count": len(pcb_comps),
            "matched_component_count": len(matched_components),
            "missing_on_pcb_count": len(missing_on_pcb),
            "extra_on_pcb_count": len(extra_on_pcb),
            "duplicate_on_pcb_count": len(duplicate_on_pcb),
            "designator_mismatch_count": len(designator_mismatches),
            "pad_net_mismatch_count": len(pad_net_mismatches),
        },
        "missing_on_pcb": missing_on_pcb,
        "extra_on_pcb": extra_on_pcb,
        "duplicate_on_pcb": duplicate_on_pcb,
        "designator_mismatches": designator_mismatches,
        "pad_net_mismatches": pad_net_mismatches,
        "matched_components": matched_components,
    }


def normalize_pcb_drc_check(raw_check: dict, target: Target, revision: str) -> dict:
    """Fail-closed normalization of eda.pcb_Drc.checkDetailed({includeGroups:true})."""
    base = {
        "target": target.model_dump(),
        "revision": revision,
        "source": "native_check",
        "api": "eda.pcb_Drc.checkDetailed",
    }
    if not isinstance(raw_check, dict):
        return {**base, "status": "check_error", "complete": False, "findings": [],
                "reason": "PCB DRC check did not return a structured envelope"}
    if raw_check.get("incomplete") is True:
        return {**base, "status": "incomplete", "complete": False, "findings": [],
                "reason": "PCB DRC reported INCOMPLETE_RESULT; rules failed and result cannot pass"}
    if raw_check.get("ok") is not True or not isinstance(raw_check.get("result"), dict):
        return {**base, "status": "check_error", "complete": False, "findings": [],
                "reason": "PCB DRC result payload is missing or invalid"}
    result = raw_check["result"]
    state = result.get("state")
    total_count = result.get("totalCount")
    failed_items = result.get("failedItems")
    violations = result.get("violations")
    groups = result.get("groups") if isinstance(result.get("groups"), list) else []
    if (not isinstance(total_count, int) or isinstance(total_count, bool) or total_count < 0
            or not isinstance(failed_items, int) or isinstance(failed_items, bool) or failed_items < 0
            or not isinstance(violations, list)):
        return {**base, "status": "check_error", "complete": False, "findings": [],
                "reason": "PCB DRC result schema fields are malformed"}
    if failed_items > 0 or state in {"incomplete", "notChecked", "checking"} or len(violations) != total_count:
        return {**base, "status": "incomplete", "complete": False,
                "truncated": len(violations) < total_count,
                "total_count": total_count, "failed_items": failed_items,
                "drc_state": state, "groups": groups, "findings": violations,
                "reason": "PCB DRC coverage is incomplete or truncated; never reported as passed"}
    if state == "passed" and total_count == 0:
        return {**base, "status": "passed", "complete": True,
                "total_count": 0, "failed_items": 0, "drc_state": state,
                "groups": groups, "findings": []}
    if state == "failed":
        return {**base, "status": "findings", "complete": True,
                "total_count": total_count, "failed_items": 0, "drc_state": state,
                "groups": groups, "findings": violations}
    return {**base, "status": "check_error", "complete": False, "findings": violations,
            "reason": f"Unexpected PCB DRC state: {state}"}


def format_pcb_document_view(snapshot: dict, *, parity: dict | None = None) -> dict:
    entities = []
    for comp in snapshot.get("components") or []:
        pins = comp.get("pins") or []
        conn_count = sum(len(p.get("connectedPrimitives") or []) for p in pins)
        entities.append({
            "primitiveId": comp["primitiveId"],
            "designator": comp.get("designator", ""),
            "name": comp.get("name", ""),
            "uniqueId": comp.get("uniqueId", ""),
            "footprint": comp.get("footprint"),
            "layer": comp.get("layer"),
            "layer_name": LAYER_NAMES.get(comp.get("layer"), f"Layer {comp.get('layer')}"),
            "x": comp["x"],
            "y": comp["y"],
            "x_mm": _mm_str(comp["x"]),
            "y_mm": _mm_str(comp["y"]),
            "rotation": comp.get("rotation", 0),
            "locked": bool(comp.get("locked", False)),
            "pad_count": len(pins),
            "connected_copper_count": conn_count,
            "nets": sorted({str(p.get("net", "")) for p in pins if p.get("net")}),
        })
    pads = [
        {k: v for k, v in p.items() if k != "connected_primitives"}
        | {"connected_primitives_count": len(p["connected_primitives"])}
        for p in _all_snapshot_pads(snapshot)
    ]
    return {
        "units": {"native": "mil", "reported": "mm_and_mil", "mm_per_mil": "0.0254"},
        "pcb": snapshot.get("pcb"),
        "board": snapshot.get("board"),
        "canvas_origin": snapshot.get("origin"),
        "layers": snapshot.get("layers") or [],
        "board_outline": board_outline_summary(snapshot.get("outlines") or []),
        "entities": entities,
        "pads": pads,
        "copper_summary": {
            "track_line_count": len(snapshot.get("lines") or []),
            "track_arc_count": len(snapshot.get("arcs") or []),
            "via_count": len(snapshot.get("vias") or []),
            "pour_count": len(snapshot.get("pours") or []),
            "poured_count": len(snapshot.get("poured") or []),
            "ratline_count": len((snapshot.get("ratlines") or {}).get("items") or []),
            "free_pad_count": len(snapshot.get("freePads") or []),
            "net_count": len(snapshot.get("nets") or []),
            "nets": snapshot.get("nets") or [],
        },
        "schematic_parity": parity or {
            "status": "unavailable",
            "reason": "Run easyeda_query_schematic_nets on the schematic page (or pass schematic_netlist) for per-pin schematic-to-PCB parity",
        },
        "coverage": "Live PCB components, pads, layers, board outline, copper lines/arcs/vias/pours/ratlines summary, and PCB nets; read-only via waitForDocumentReady",
    }


def format_pcb_project_view(snapshot: dict, *, parity: dict | None = None) -> dict:
    layers = snapshot.get("layers") or []
    copper_layers = [l for l in layers if l.get("type") == "SIGNAL"]
    return {
        "units": {"native": "mil", "reported": "mm_and_mil", "mm_per_mil": "0.0254"},
        "pcb": snapshot.get("pcb"),
        "board": snapshot.get("board"),
        "canvas_origin": snapshot.get("origin"),
        "layer_summary": {"used_layer_count": len(layers), "copper_layer_count": len(copper_layers)},
        "board_outline": board_outline_summary(snapshot.get("outlines") or []),
        "counts": {
            "components": len(snapshot.get("components") or []),
            "pads": len(_all_snapshot_pads(snapshot)),
            "track_lines": len(snapshot.get("lines") or []),
            "track_arcs": len(snapshot.get("arcs") or []),
            "vias": len(snapshot.get("vias") or []),
            "pours": len(snapshot.get("pours") or []),
            "ratlines": len((snapshot.get("ratlines") or {}).get("items") or []),
            "nets": len(snapshot.get("nets") or []),
        },
        "schematic_parity": parity or {
            "status": "unavailable",
            "reason": "Run easyeda_query_schematic_nets on the schematic page for per-pin schematic-to-PCB parity",
        },
    }


async def inspect_pcb(sessions: Sessions, binding_id: str) -> dict:
    if sessions.target(binding_id).document_kind not in {"epcb2", "pcb", "PCB"}:
        raise EdaError("TARGET_MISMATCH", "Bound document is not a PCB")
    return await sessions.read(binding_id, "inspect_document")


async def inspect_pcb_pad_neighborhood(
    sessions: Sessions, binding_id: str, *,
    component_id: str | None = None, pad_number: str | None = None,
    pad_primitive_id: str | None = None, radius_mm: float = DEFAULT_NEIGHBORHOOD_RADIUS_MM,
    offset: int = 0, limit: int = 50,
) -> dict:
    if sessions.target(binding_id).document_kind not in {"epcb2", "pcb", "PCB"}:
        raise EdaError("TARGET_MISMATCH", "Bound document is not a PCB")
    return await sessions.read(binding_id, "inspect_pcb_pad_neighborhood", {
        "component_id": component_id,
        "pad_number": pad_number,
        "pad_primitive_id": pad_primitive_id,
        "radius_mm": radius_mm,
        "offset": offset,
        "limit": limit,
    })


async def inspect_pcb_open_connections(
    sessions: Sessions, binding_id: str, *,
    net: str | None = None,
    include_drc_cross_check: bool = True,
    offset: int = 0, limit: int = 100,
) -> dict:
    if sessions.target(binding_id).document_kind not in {"epcb2", "pcb", "PCB"}:
        raise EdaError("TARGET_MISMATCH", "Bound document is not a PCB")
    return await sessions.read(binding_id, "inspect_pcb_open_connections", {
        "net": net,
        "include_drc_cross_check": include_drc_cross_check,
        "offset": offset,
        "limit": limit,
    })
