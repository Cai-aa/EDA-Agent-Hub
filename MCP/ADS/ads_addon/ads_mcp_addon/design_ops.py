from __future__ import annotations

from typing import Any


def _activate_design_window(window: Any) -> None:
    """Show and activate an ADS application design window on the main thread."""
    window.show()
    widget = window.qwidget
    widget.show()
    widget.raise_()
    widget.activateWindow()


def _window_result(window: Any, design: Any, *, created: bool) -> dict[str, Any]:
    from keysight.ads.de import app

    current = app.current_window()
    return {
        "opened": True,
        "created_window": created,
        "design_name": str(design.design_name),
        "title": str(window.title),
        "window_type": str(window.window_type.name),
        "active": current == window,
    }


def _open_design_window(params: dict[str, Any], design: Any | None = None) -> tuple[Any, Any, bool]:
    """Return (window, design, created) for a named LCV shown by ADS itself."""
    import keysight.ads.de as de
    from keysight.ads.de import app, db, db_uu

    library = str(params.get("library") or "").strip()
    cell = str(params.get("cell") or "").strip()
    view = str(params.get("view") or "schematic").strip()
    if not library or not cell or not view:
        raise ValueError("library, cell, and view must be non-empty")
    requested_name = f"{library}:{cell}:{view}"

    design_window_types = (
        app.WindowType.SCHEMATIC_WINDOW,
        app.WindowType.LAYOUT_WINDOW,
        app.WindowType.SYMBOL_WINDOW,
    )
    for window_type in design_window_types:
        for window in app.find_windows_by_type(window_type):
            if not window.is_valid() or not app.is_design_window(window):
                continue
            try:
                design = app.get_design_in_uu_from_window(window)
            except (RuntimeError, TypeError, ValueError):
                continue
            if str(design.design_name) == requested_name:
                _activate_design_window(window)
                return window, design, False

    opened_here = design is None
    if design is None:
        design = db_uu.open_design(requested_name, db.DesignMode.APPEND)
    try:
        # de_show_context_in_new_window is the ADS application-layer API.  The
        # bridge dispatcher invokes this function from the ADS Qt main thread.
        window = de.ael.de_show_context_in_new_window(design)
        _activate_design_window(window)
        return window, design, True
    except BaseException:
        if opened_here:
            design.close_design()
        raise


def open_design_window(params: dict[str, Any]) -> dict[str, Any]:
    window, design, created = _open_design_window(params)
    return _window_result(window, design, created=created)


def _design_name(params: dict[str, Any], default_view: str = "schematic") -> str:
    library = str(params.get("library") or "").strip()
    cell = str(params.get("cell") or "").strip()
    view = str(params.get("view") or default_view).strip()
    if not library or not cell or not view:
        raise ValueError("library, cell, and view must be non-empty")
    return f"{library}:{cell}:{view}"


def _current_design() -> Any | None:
    import keysight.ads.de.app as app

    window = app.current_window()
    if window is None or not app.is_design_window(window):
        return None
    return app.get_design_in_uu_from_window(window)


def _resolve_design(params: dict[str, Any], *, write: bool = True) -> tuple[Any, bool]:
    if bool(params.get("current", False)):
        design = _current_design()
        if design is None:
            raise RuntimeError("The current ADS window does not contain a design")
        return design, False

    import keysight.ads.de as de
    from keysight.ads.de import db_uu

    # APPEND loads existing design data and permits edits. WRITE creates/overwrites
    # the design database and would discard existing instances.
    mode = de.db.DesignMode.APPEND if write else de.db.DesignMode.READ_ONLY
    return db_uu.open_design(_design_name(params), mode), True


def _close_if_needed(design: Any, close_after: bool) -> None:
    if close_after:
        design.close_design()


def _parameter_value(parameter: Any) -> str:
    try:
        return str(parameter.value)
    except Exception:
        return repr(parameter)


def _instance_summary(instance: Any) -> dict[str, Any]:
    parameters: dict[str, str] = {}
    try:
        for item in instance.parameters:
            name = getattr(item, "name", None)
            if name is not None:
                parameters[str(name)] = _parameter_value(item)
            else:
                parameters[str(item)] = _parameter_value(instance.parameters[item])
    except Exception:
        pass
    origin = getattr(instance, "origin", None)
    pins = []
    try:
        for index, pin in enumerate(instance.inst_pins):
            point = getattr(pin, "snap_point", None)
            term = getattr(pin, "inst_term", None)
            pins.append(
                {
                    "index": index,
                    "id": str(getattr(pin, "inst_pin_id", "")),
                    "term": str(getattr(term, "name", "") or getattr(term, "term_name", "")),
                    "point": [float(point.x), float(point.y)] if hasattr(point, "x") else repr(point),
                }
            )
    except Exception:
        pass
    return {
        "name": str(getattr(instance, "name", "")),
        "origin": [float(origin.x), float(origin.y)] if hasattr(origin, "x") else repr(origin),
        "angle": float(getattr(instance, "angle", 0.0)),
        "master": str(getattr(instance, "master_name", "") or getattr(instance, "master", "")),
        "parameters": parameters,
        "pins": pins,
    }


def _endpoint_point(design: Any, endpoint: dict[str, Any]) -> tuple[float, float]:
    instance_name = str(endpoint.get("instance") or "").strip()
    if not instance_name:
        raise ValueError("wire endpoint requires an instance name")
    pins = list(design.instances[instance_name].inst_pins)
    if "pin_index" in endpoint:
        pin = pins[int(endpoint["pin_index"])]
    else:
        requested = str(endpoint.get("pin") or "").strip().casefold()
        matches = []
        for candidate in pins:
            term = getattr(candidate, "inst_term", None)
            names = {
                str(getattr(candidate, "inst_pin_id", "")).casefold(),
                str(getattr(term, "name", "")).casefold(),
                str(getattr(term, "term_name", "")).casefold(),
            }
            if requested and requested in names:
                matches.append(candidate)
        if len(matches) != 1:
            raise ValueError(f"wire endpoint {instance_name}:{requested} matched {len(matches)} pins")
        pin = matches[0]
    point = pin.snap_point
    return float(point.x), float(point.y)


def design_info(params: dict[str, Any]) -> dict[str, Any]:
    design, close_after = _resolve_design(params, write=False)
    try:
        instances = [_instance_summary(instance) for instance in design.instances]
        return {
            "design_name": str(design.design_name),
            "library": str(design.lib_name),
            "cell": str(design.cell_name),
            "view": str(design.view_name),
            "is_schematic": bool(design.is_schematic),
            "is_layout": bool(design.is_layout),
            "instances": instances,
            "instance_count": len(instances),
            "nets": [str(getattr(net, "name", "")) for net in design.nets],
        }
    finally:
        _close_if_needed(design, close_after)


def create_design(params: dict[str, Any]) -> dict[str, Any]:
    from keysight.ads.de import db_uu

    kind = str(params.get("kind") or "schematic").strip().lower()
    name = _design_name(params, default_view=kind)
    if kind == "schematic":
        design = db_uu.create_schematic(name)
    elif kind == "layout":
        design = db_uu.create_layout(name)
    else:
        raise ValueError("kind must be schematic or layout")
    keep_open = False
    try:
        design.save_design()
        result = {"created": True, "kind": kind, "design_name": str(design.design_name)}
        if bool(params.get("open_window", False)):
            window, _, created = _open_design_window(params, design=design)
            keep_open = True
            result["window"] = _window_result(window, design, created=created)
        return result
    finally:
        if not keep_open:
            design.close_design()


def _set_parameters(instance: Any, values: dict[str, Any]) -> dict[str, str]:
    updated: dict[str, str] = {}
    for name, value in values.items():
        key = str(name).strip()
        if not key:
            raise ValueError("parameter names must be non-empty")
        instance.parameters[key].value = str(value)
        updated[key] = _parameter_value(instance.parameters[key])
    return updated


def edit_design(params: dict[str, Any]) -> dict[str, Any]:
    from keysight.ads.de import db_uu

    window_result = None
    if bool(params.get("open_window", False)):
        window, design, created = _open_design_window(params)
        close_after = False
        window_result = _window_result(window, design, created=created)
    else:
        design, close_after = _resolve_design(params, write=True)
    placed: list[dict[str, Any]] = []
    wires: list[dict[str, Any]] = []
    updated: list[dict[str, Any]] = []
    deleted: list[str] = []
    try:
        for item in params.get("components") or []:
            if not isinstance(item, dict):
                raise ValueError("each component must be an object")
            master = item.get("master") or {}
            if not isinstance(master, dict):
                raise ValueError("component.master must be an object")
            master_library = str(master.get("library") or "").strip()
            master_cell = str(master.get("cell") or "").strip()
            master_view = str(master.get("view") or "symbol").strip()
            if not master_library or not master_cell or not master_view:
                raise ValueError("component master library, cell, and view must be non-empty")
            master_lcv = db_uu.LCVName(master_library, master_cell, master_view)
            origin = item.get("origin") or []
            if not isinstance(origin, (list, tuple)) or len(origin) != 2:
                raise ValueError("component.origin must be [x, y]")
            instance = design.add_instance(
                master_lcv,
                (float(origin[0]), float(origin[1])),
                name=str(item.get("name") or ""),
                angle=float(item.get("angle") or 0.0),
                mirror=item.get("mirror"),
            )
            values = item.get("parameters") or {}
            if not isinstance(values, dict):
                raise ValueError("component.parameters must be an object")
            if values:
                _set_parameters(instance, values)
            placed.append(_instance_summary(instance))

        for item in params.get("parameter_updates") or []:
            if not isinstance(item, dict):
                raise ValueError("each parameter update must be an object")
            name = str(item.get("instance") or "").strip()
            values = item.get("parameters") or {}
            if not name or not isinstance(values, dict):
                raise ValueError("parameter update requires instance and parameters")
            instance = design.instances[name]
            updated.append({"instance": name, "parameters": _set_parameters(instance, values)})

        for item in params.get("wires") or []:
            if isinstance(item, dict) and item.get("from") and item.get("to"):
                start = _endpoint_point(design, item["from"])
                stop = _endpoint_point(design, item["to"])
                points = [start, *(item.get("via") or []), stop]
            else:
                points = item.get("points") if isinstance(item, dict) else item
            if not isinstance(points, (list, tuple)) or len(points) < 2:
                raise ValueError("each wire requires at least two points")
            outline = []
            for point in points:
                if not isinstance(point, (list, tuple)) or len(point) != 2:
                    raise ValueError("wire points must be [x, y]")
                outline.append((float(point[0]), float(point[1])))
            wire = design.add_wire(outline)
            label = str(item.get("label") or "").strip() if isinstance(item, dict) else ""
            if label:
                wire.add_wire_label(label)
            wires.append({"points": outline, "label": label})

        for name in params.get("delete_instances") or []:
            instance_name = str(name).strip()
            if not instance_name:
                raise ValueError("delete instance names must be non-empty")
            design.instances[instance_name].delete_object()
            deleted.append(instance_name)

        if bool(params.get("save", True)):
            design.save_design()
        result = {
            "design_name": str(design.design_name),
            "placed": placed,
            "wires": wires,
            "updated": updated,
            "deleted_instances": deleted,
            "saved": bool(params.get("save", True)),
        }
        if window_result is not None:
            result["window"] = window_result
        return result
    finally:
        _close_if_needed(design, close_after)


def add_simulation_controller(params: dict[str, Any]) -> dict[str, Any]:
    controller = str(params.get("controller") or "").strip()
    if not controller:
        raise ValueError("controller must be non-empty, for example S_Param, AC, DC, HB, or Tran")
    edit_params = dict(params)
    edit_params["components"] = [
        {
            "master": {"library": "ads_simulation", "cell": controller, "view": "symbol"},
            "origin": params.get("origin") or [0.0, 0.0],
            "name": params.get("name") or "",
            "angle": params.get("angle") or 0.0,
            "parameters": params.get("parameters") or {},
        }
    ]
    edit_params.pop("controller", None)
    return edit_design(edit_params)
