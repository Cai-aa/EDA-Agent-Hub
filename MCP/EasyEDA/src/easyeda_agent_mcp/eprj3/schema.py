from __future__ import annotations

from decimal import Decimal, DecimalException, localcontext
from ..models import EdaError

GEOMETRY = {"x", "y", "width", "height", "rotation", "points", "unit", "origin", "axis"}
IDENTITY = {"id", "uuid", "page", "reference", "component", "pin", "unit_id"}
NETWORK = {"net", "net_name", "endpoints"}


def _number(value, scale: Decimal):
    try:
        raw = Decimal(str(value))
        if not raw.is_finite() or len(raw.as_tuple().digits) > 48:
            raise ValueError("nonfinite or excessive precision")
        if raw and not -12 <= raw.adjusted() <= 9:
            raise ValueError("coordinate magnitude/precision outside supported range")
        with localcontext() as context:
            context.prec = 64
            number = raw * scale
            if number and not -12 <= number.adjusted() <= 12:
                raise ValueError("converted coordinate outside supported range")
            if number == 0:
                return "0"
            return format(number.normalize(), "f")
    except (DecimalException, ValueError, TypeError) as exc:
        raise EdaError("CHECK_ERROR", "Invalid coordinate") from exc


def geometry(payload: dict) -> tuple[dict, bool]:
    result = {key: value for key, value in payload.items() if key in GEOMETRY}
    if not result:
        return {}, True
    unit = result.get("unit")
    scale = {"mm": Decimal("1"), "mil": Decimal("0.0254"), "in": Decimal("25.4")}.get(unit) if isinstance(unit, str) else None
    complete = (scale is not None and isinstance(result.get("origin"), str)
                and bool(result.get("origin")) and result.get("axis") in ("y_up", "y_down"))
    if scale:
        for key in ("x", "y", "width", "height"):
            if key in result:
                result[key] = _number(result[key], scale)
        if "points" in result:
            if not isinstance(result["points"], list) or any(not isinstance(p, list) or len(p) != 2 for p in result["points"]):
                raise EdaError("CHECK_ERROR", "Points must be coordinate pairs")
            result["points"] = [[_number(v, scale) for v in p] for p in result["points"]]
        result["unit"] = "mm"
    if "rotation" in result:
        result["rotation"] = _number(result["rotation"], Decimal(1))
    # No assumption of raw-unit scale, origin or y-axis orientation.
    return result, complete


def entity(record) -> tuple[dict, bool]:
    payload = record.payload or {}
    for key in IDENTITY:
        if key in payload and (not isinstance(payload[key], str) or len(payload[key]) > 512 or not payload[key]):
            raise EdaError("CHECK_ERROR", "Semantic identity fields must be bounded nonempty strings")
    shape, complete = geometry(payload)
    return {"kind": record.kind, "id": record.entity_id, "file": record.file, "scope": record.scope,
            "identity": {key: value for key, value in payload.items() if key in IDENTITY},
            "properties": {key: value for key, value in payload.items() if key not in GEOMETRY | IDENTITY | NETWORK},
            "geometry": shape,
            "declared_network": {key: value for key, value in payload.items() if key in NETWORK}}, complete
