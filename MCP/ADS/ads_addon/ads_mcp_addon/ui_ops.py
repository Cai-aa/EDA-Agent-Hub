from __future__ import annotations

from typing import Any


def _is_valid_qt_object(obj: Any) -> bool:
    """Return False for Qt wrappers whose underlying C++ object was deleted."""
    try:
        from shiboken6 import isValid

        return bool(isValid(obj))
    except (ImportError, RuntimeError, TypeError):
        return obj is not None


def _top_level_widgets() -> list[Any]:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    return [widget for widget in app.topLevelWidgets() if _is_valid_qt_object(widget)] if app is not None else []


def list_windows(_: dict[str, Any] | None = None) -> dict[str, Any]:
    rows = []
    for widget in _top_level_widgets():
        try:
            rows.append(
                {
                    "title": str(widget.windowTitle()),
                    "object_name": str(widget.objectName()),
                    "class": type(widget).__name__,
                    "visible": bool(widget.isVisible()),
                    "enabled": bool(widget.isEnabled()),
                }
            )
        except RuntimeError:
            continue
    return {"count": len(rows), "windows": rows}


def _actions(query: str = "") -> list[tuple[Any, Any]]:
    from PySide6.QtGui import QAction

    needle = query.casefold().strip()
    rows: list[tuple[Any, Any]] = []
    seen: set[int] = set()
    for widget in _top_level_widgets():
        try:
            actions = widget.findChildren(QAction)
        except RuntimeError:
            continue
        for action in actions:
            if not _is_valid_qt_object(action):
                continue
            if id(action) in seen:
                continue
            seen.add(id(action))
            try:
                text = str(action.text()).replace("&", "").strip()
                name = str(action.objectName()).strip()
            except RuntimeError:
                continue
            if needle and needle not in text.casefold() and needle not in name.casefold():
                continue
            rows.append((widget, action))
    return rows


def _action_row(widget: Any, action: Any) -> dict[str, Any]:
    return {
        "window": str(widget.windowTitle()),
        "text": str(action.text()).replace("&", "").strip(),
        "object_name": str(action.objectName()),
        "enabled": bool(action.isEnabled()),
        "visible": bool(action.isVisible()),
        "checkable": bool(action.isCheckable()),
        "checked": bool(action.isChecked()) if action.isCheckable() else False,
        "shortcut": action.shortcut().toString(),
    }


def list_actions(params: dict[str, Any]) -> dict[str, Any]:
    query = str(params.get("query") or "")
    limit = max(1, min(int(params.get("limit") or 500), 2000))
    rows = []
    for widget, action in _actions(query):
        if len(rows) >= limit:
            break
        try:
            rows.append(_action_row(widget, action))
        except RuntimeError:
            continue
    return {"query": query, "count": len(rows), "actions": rows}


def trigger_action(params: dict[str, Any]) -> dict[str, Any]:
    if params.get("confirm") is not True:
        raise RuntimeError("confirm=true is required before triggering an ADS UI action")
    query = str(params.get("query") or "").replace("&", "").strip()
    if not query:
        raise ValueError("query must be non-empty")
    match = str(params.get("match") or "exact").lower()
    candidates = []
    for widget, action in _actions(query if match == "contains" else ""):
        text = str(action.text()).replace("&", "").strip()
        name = str(action.objectName()).strip()
        matches = query.casefold() in {text.casefold(), name.casefold()} if match == "exact" else query.casefold() in (text + " " + name).casefold()
        if matches and action.isEnabled() and action.isVisible():
            candidates.append((widget, action))
    if not candidates:
        return {"triggered": False, "query": query, "reason": "no enabled visible action matched"}
    if len(candidates) > 1 and not bool(params.get("allow_first", False)):
        return {
            "triggered": False,
            "query": query,
            "reason": "multiple actions matched; refine query or set allow_first=true",
            "matches": [_action_row(widget, action) for widget, action in candidates[:50]],
        }
    widget, action = candidates[0]
    row = _action_row(widget, action)
    action.trigger()
    return {"triggered": True, "action": row}


def click_button(params: dict[str, Any]) -> dict[str, Any]:
    from PySide6.QtWidgets import QAbstractButton

    if params.get("confirm") is not True:
        raise RuntimeError("confirm=true is required before clicking an ADS button")
    query = str(params.get("query") or "").replace("&", "").strip()
    if not query:
        raise ValueError("query must be non-empty")
    candidates = []
    for widget in _top_level_widgets():
        for button in widget.findChildren(QAbstractButton):
            text = str(button.text()).replace("&", "").strip()
            name = str(button.objectName()).strip()
            if query.casefold() in {text.casefold(), name.casefold()} and button.isEnabled() and button.isVisible():
                candidates.append((widget, button))
    if len(candidates) != 1:
        return {"clicked": False, "query": query, "match_count": len(candidates)}
    widget, button = candidates[0]
    button.click()
    return {"clicked": True, "window": str(widget.windowTitle()), "text": str(button.text()), "object_name": str(button.objectName())}


def manage_window(params: dict[str, Any]) -> dict[str, Any]:
    query = str(params.get("query") or "").strip().casefold()
    operation = str(params.get("operation") or "activate").strip().lower()
    if not query:
        raise ValueError("query must be non-empty")
    if operation not in {"activate", "show", "hide", "close"}:
        raise ValueError("operation must be activate, show, hide, or close")
    if operation in {"hide", "close"} and params.get("confirm") is not True:
        raise RuntimeError("confirm=true is required before hiding or closing an ADS window")
    matches = []
    for widget in _top_level_widgets():
        title = str(widget.windowTitle()).strip()
        name = str(widget.objectName()).strip()
        if query in {title.casefold(), name.casefold()}:
            matches.append(widget)
    if len(matches) != 1:
        return {"managed": False, "query": query, "operation": operation, "match_count": len(matches)}
    widget = matches[0]
    if operation == "activate":
        widget.show()
        widget.raise_()
        widget.activateWindow()
    elif operation == "show":
        widget.show()
    elif operation == "hide":
        widget.hide()
    else:
        widget.close()
    return {"managed": True, "title": str(widget.windowTitle()), "object_name": str(widget.objectName()), "operation": operation}


def generate_layout(params: dict[str, Any]) -> dict[str, Any]:
    explicit = str(params.get("action_text") or "").strip()
    queries = [explicit] if explicit else ["Generate/Update Layout", "Generate Layout", "Update Layout"]
    attempts = []
    for query in queries:
        result = trigger_action({"query": query, "match": "contains", "confirm": params.get("confirm"), "allow_first": False})
        attempts.append(result)
        if result.get("triggered"):
            result["operation"] = "generate_layout"
            return result
    return {"triggered": False, "operation": "generate_layout", "attempts": attempts}


def run_em(params: dict[str, Any]) -> dict[str, Any]:
    engine = str(params.get("engine") or "").strip().lower()
    aliases = {
        "momentum": ["Momentum", "Run Momentum", "Simulate Momentum"],
        "rfpro": ["RFPro", "Run RFPro", "Simulate RFPro"],
        "fem": ["FEM", "Run FEM", "Simulate FEM"],
    }
    if engine not in aliases:
        raise ValueError("engine must be momentum, rfpro, or fem")
    explicit = str(params.get("action_text") or "").strip()
    queries = [explicit] if explicit else aliases[engine]
    attempts = []
    for query in queries:
        result = trigger_action({"query": query, "match": "contains", "confirm": params.get("confirm"), "allow_first": False})
        attempts.append(result)
        if result.get("triggered"):
            result.update({"operation": "run_em", "engine": engine})
            return result
    return {"triggered": False, "operation": "run_em", "engine": engine, "attempts": attempts}
