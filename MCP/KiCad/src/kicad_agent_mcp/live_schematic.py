from __future__ import annotations

from .ipc import attached, editor_lock, editor_step, to_nm, vector, xy
from .project import Project

Position = tuple[int, int]


def _positioned_pins(symbol) -> list[dict]:
    from kipy.schematic_types import SchematicPin, SchematicSymbolOrientation as Orientation

    origin_x, origin_y = xy(symbol.position)
    transform = symbol.transform
    pins = []
    for child in symbol.definition.items:
        pin = child.item
        if not isinstance(pin, SchematicPin) or child.unit not in (None, 0, symbol.unit):
            continue
        x, y = xy(pin.position)
        if transform.orientation == Orientation.SSO_90:
            x, y = y, -x
        elif transform.orientation == Orientation.SSO_180:
            x, y = -x, -y
        elif transform.orientation == Orientation.SSO_270:
            x, y = -y, x
        if transform.mirror_x:
            y = -y
        if transform.mirror_y:
            x = -x
        pins.append({"number": pin.number, "name": pin.name,
                     "x_mm": (origin_x + x) / 1_000_000, "y_mm": (origin_y + y) / 1_000_000})
    return pins


def _symbol_row(symbol, include_pins: bool = False) -> dict:
    row = {
        "uuid": symbol.id.value, "reference": symbol.reference, "value": symbol.value,
        "x_mm": symbol.position.x / 1_000_000, "y_mm": symbol.position.y / 1_000_000,
        "footprint": symbol.footprint_field.text.value,
    }
    if include_pins:
        row["pins"] = _positioned_pins(symbol)
    return row


def inspect_schematic(project: Project, limit: int, reference: str = "") -> dict:
    with editor_lock, attached(project, "schematic") as (client, schematic, path):
        root = schematic.for_sheet(schematic.get_hierarchy().root)
        symbols = root.get_symbols()
        matches = [item for item in symbols if not reference or item.reference == reference]
        return {
            "document": str(path), "source": "live_ipc",
            "kicad_version": client.get_version().full_version,
            "root_symbol_count": len(symbols),
            "matched_symbols": len(matches),
            "symbols": [_symbol_row(symbol, include_pins=bool(reference)) for symbol in matches[:limit]],
        }


def place_symbol(project: Project, lib_id: str, reference: str, x_mm: str, y_mm: str) -> dict:
    destination = to_nm(x_mm), to_nm(y_mm)
    with editor_lock, attached(project, "schematic") as (_, schematic, path):
        if any(symbol.reference == reference for symbol in schematic.get_symbols()):
            raise ValueError(f"Reference already exists on the open schematic: {reference}")
        root = schematic.for_sheet(schematic.get_hierarchy().root)
        with editor_step(root, f"Place {reference}"):
            placed = root.place_symbol_from_library(lib_id, vector(*destination), reference=reference)
            if placed.reference != reference or not placed.id.value or xy(placed.position) != destination:
                raise ValueError("KiCad returned an unexpected symbol placement")
        matches = [symbol for symbol in root.get_symbols() if symbol.id.value == placed.id.value]
        if len(matches) == 1:
            result = matches[0]
            if result.reference == reference and xy(result.position) == destination:
                return {"document": str(path), "source": "live_ipc",
                        "symbol": _symbol_row(result, include_pins=True)}
        raise ValueError("Placement was committed, but readback did not match. Inspect the editor before retrying.")


def set_symbol_fields(project: Project, item_uuid: str, value: str | None, footprint: str | None) -> dict:
    if value is None and footprint is None:
        raise ValueError("Provide a value or a footprint library ID")
    with editor_lock, attached(project, "schematic") as (_, schematic, path):
        root = schematic.for_sheet(schematic.get_hierarchy().root)
        matches = [symbol for symbol in root.get_symbols() if symbol.id.value == item_uuid]
        if len(matches) != 1:
            raise ValueError("The UUID must identify one symbol in the open root sheet")
        symbol = matches[0]
        with editor_step(root, f"Edit {symbol.reference} fields"):
            if value is not None:
                symbol.value = value
            if footprint is not None:
                symbol.footprint_field.text.value = footprint
            updated = root.update_items(symbol)
            if len(updated) != 1 or updated[0].id.value != item_uuid:
                raise ValueError("KiCad did not apply the requested symbol fields")
        matches = [item for item in root.get_symbols() if item.id.value == item_uuid]
        if len(matches) == 1:
            row = _symbol_row(matches[0])
            if (value is None or row["value"] == value) and (footprint is None or row["footprint"] == footprint):
                return {"document": str(path), "source": "live_ipc", "symbol": row}
        raise ValueError("Field edit was committed, but readback did not match. Inspect the editor before retrying.")


def _covered(start: Position, end: Position, segments: list[tuple[Position, Position]]) -> bool:
    axis = 1 if start[0] == end[0] else 0
    fixed = 1 - axis
    first, last = sorted((start[axis], end[axis]))
    intervals = sorted(tuple(sorted((a[axis], b[axis]))) for a, b in segments
                       if a[fixed] == b[fixed] == start[fixed])
    for left, right in intervals:
        if left > first:
            break
        first = max(first, right)
        if first >= last:
            return True
    return False


def wire_points(project: Project, points: list[tuple[str, str]]) -> dict:
    positions = [(to_nm(x), to_nm(y)) for x, y in points]
    edges = list(zip(positions, positions[1:]))
    if len(edges) == 0 or any((a[0] == b[0]) == (a[1] == b[1]) for a, b in edges):
        raise ValueError("Each wire segment must have distinct, horizontally or vertically aligned endpoints")
    if len({tuple(sorted(edge)) for edge in edges}) != len(edges):
        raise ValueError("A wire segment may appear only once per step")

    with editor_lock, attached(project, "schematic") as (_, schematic, path):
        from kipy.schematic_types import SchematicLine, SchematicLineType

        root = schematic.for_sheet(schematic.get_hierarchy().root)
        wire_type = SchematicLineType.SLT_WIRE

        def wire_segments():
            return [(xy(item.start), xy(item.end)) for item in root.get_lines() if item.type == wire_type]

        existing = wire_segments()
        pending = []
        for start, end in edges:
            if not _covered(start, end, existing):
                line = SchematicLine()
                line.type = wire_type
                line.start, line.end = vector(*start), vector(*end)
                pending.append(line)
        if pending:
            with editor_step(root, "Draw schematic wire"):
                created = root.create_items(pending)
                if len(created) != len(pending) or any(item.type != wire_type for item in created):
                    raise ValueError("KiCad did not accept the requested electrical wires")

        observed = wire_segments()
        if any(not _covered(start, end, observed) for start, end in edges):
            raise ValueError("Wire coverage could not be verified after commit. Inspect the editor before retrying.")
        return {
            "document": str(path), "source": "live_ipc",
            "changed": bool(pending), "verified_segments": len(edges),
            "points_mm": [[x / 1_000_000, y / 1_000_000] for x, y in positions],
        }
