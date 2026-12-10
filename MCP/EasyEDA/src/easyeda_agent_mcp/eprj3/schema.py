from __future__ import annotations

import json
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
            if key in result and result[key] is not None:
                result[key] = _number(result[key], scale)
        if "points" in result:
            if not isinstance(result["points"], list) or any(not isinstance(p, list) or len(p) != 2 for p in result["points"]):
                raise EdaError("CHECK_ERROR", "Points must be coordinate pairs")
            result["points"] = [[_number(v, scale) for v in p] for p in result["points"]]
        result["unit"] = "mm"
    if "rotation" in result and result["rotation"] is not None:
        result["rotation"] = _number(result["rotation"], Decimal(1))
    # No assumption of raw-unit scale, origin or y-axis orientation.
    return result, complete


def entity(record) -> tuple[dict, bool]:
    payload = dict(record.payload or {})
    if record.dialect == "vendor":
        # Authority: doc format TSchBase / TYAxisDirection on 4.1.128.
        # Do not infer PCB geometry from schematic units or infer wiring from LINEs.
        if record.document_kind in {"SCH_PAGE", "SYMBOL", "SIMULATION"} and record.kind in {"COMPONENT", "PIN", "ATTR", "LINE"}:
            payload.update(unit="in", origin="native_document", axis="y_up" if payload.get("yAxisDirection") == "up" else "y_down")
            if record.kind == "LINE":
                payload["points"] = [[_number(payload[k], Decimal("0.01")) for k in pair]
                                     for pair in (("startX", "startY"), ("endX", "endY"))]
            for key in ("x", "y", "width", "height"):
                if key in payload and payload[key] is not None:
                    payload[key] = _number(payload[key], Decimal("0.01"))
        if record.kind == "COMPONENT" and "partId" in payload:
            payload["unit_id"] = payload["partId"]
        if record.kind == "PAD_NET":
            keyed = json.loads(record.entity_id)
            payload.update(component=keyed[1], pin=keyed[2], pad_local_id=keyed[3])
            if isinstance(payload.get("padNet"), str):
                payload["net"] = payload["padNet"]
        if record.kind == "ATTR":
            if payload.get("key") == "NET" and isinstance(payload.get("value"), str):
                payload["net"] = payload["value"]
            # ATTR parentId is not necessarily a component: preserve it, do not
            # manufacture a component or pin identity from an untyped parent.
            if payload.get("key") == "Designator" and isinstance(payload.get("value"), str) and payload["value"]:
                payload["reference"] = payload["value"]
    for key in IDENTITY:
        if key in payload and (not isinstance(payload[key], str) or len(payload[key]) > 512 or not payload[key]):
            raise EdaError("CHECK_ERROR", "Semantic identity fields must be bounded nonempty strings")
    shape, complete = geometry(payload)
    return {"kind": record.kind, "id": record.entity_id, "file": record.file, "scope": record.scope,
            "identity": {key: value for key, value in payload.items() if key in IDENTITY},
            "properties": {key: value for key, value in payload.items() if key not in GEOMETRY | IDENTITY | NETWORK},
            "geometry": shape,
            "declared_network": {key: value for key, value in payload.items() if key in NETWORK}}, complete
