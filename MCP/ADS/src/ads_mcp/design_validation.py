from __future__ import annotations

from typing import Any


_CONTROLLER_CELLS = {"ac", "dc", "hb", "lssp", "noise", "s_param", "tran", "transient"}


def _issue(severity: str, code: str, message: str, **context: Any) -> dict[str, Any]:
    row: dict[str, Any] = {"severity": severity, "code": code, "message": message}
    if context:
        row["context"] = context
    return row


def _master_cell(master: str) -> str:
    parts = str(master).casefold().split(":")
    return parts[-2] if len(parts) >= 2 else (parts[-1] if parts else "")


def validate_design_snapshot(snapshot: dict[str, Any], rules: dict[str, Any] | None = None) -> dict[str, Any]:
    rules = dict(rules or {})
    instances = list(snapshot.get("instances") or [])
    nets = list(snapshot.get("nets") or [])
    issues: list[dict[str, Any]] = []
    names = [str(item.get("name") or "").strip() for item in instances]
    duplicate_names = sorted({name for name in names if name and names.count(name) > 1})
    if duplicate_names:
        issues.append(_issue("error", "DUPLICATE_INSTANCE_NAMES", "Instance names must be unique.", instances=duplicate_names))
    for index, item in enumerate(instances):
        name = str(item.get("name") or "").strip()
        master = str(item.get("master") or "").strip()
        if not name:
            issues.append(_issue("error", "UNNAMED_INSTANCE", "An instance has no name.", index=index))
        if not master:
            issues.append(_issue("error", "MISSING_MASTER", "An instance has no master cell.", instance=name, index=index))
        pins = list(item.get("pins") or [])
        if pins and any(not str(pin.get("id") or pin.get("term") or "").strip() for pin in pins):
            issues.append(_issue("warning", "INCOMPLETE_PIN_METADATA", "Some instance pins lack an ID or terminal name.", instance=name))
        if bool(rules.get("warn_empty_parameters", False)):
            empty = sorted(key for key, value in (item.get("parameters") or {}).items() if not str(value).strip())
            if empty:
                issues.append(_issue("warning", "EMPTY_PARAMETERS", "Instance has empty parameter values.", instance=name, parameters=empty))

    minimum = int(rules.get("min_instances", 0))
    if len(instances) < minimum:
        issues.append(_issue("error", "TOO_FEW_INSTANCES", f"Design requires at least {minimum} instances.", actual=len(instances)))
    if bool(rules.get("require_schematic", False)) and not bool(snapshot.get("is_schematic", False)):
        issues.append(_issue("error", "NOT_SCHEMATIC", "The selected design is not a schematic."))
    if bool(rules.get("require_layout", False)) and not bool(snapshot.get("is_layout", False)):
        issues.append(_issue("error", "NOT_LAYOUT", "The selected design is not a layout."))
    if bool(rules.get("require_nets", False)) and not nets:
        issues.append(_issue("error", "NO_NETS", "The design contains no named or inspectable nets."))
    elif instances and bool(snapshot.get("is_schematic", False)) and not nets:
        issues.append(_issue("warning", "NO_NETS", "The schematic contains instances but no named or inspectable nets."))

    masters = [str(item.get("master") or "") for item in instances]
    has_ground = any("gnd" in master.casefold() or _master_cell(master) in {"ground", "gnd"} for master in masters)
    if bool(rules.get("require_ground", False)) and not has_ground:
        issues.append(_issue("error", "GROUND_MISSING", "No ground component was detected."))
    has_controller = any(
        "ads_simulation:" in master.casefold() or _master_cell(master) in _CONTROLLER_CELLS for master in masters
    )
    if bool(rules.get("require_simulation_controller", False)) and not has_controller:
        issues.append(_issue("error", "SIMULATION_CONTROLLER_MISSING", "No simulation controller was detected."))

    by_name = {str(item.get("name") or "").strip(): item for item in instances}
    for required in rules.get("required_instances") or []:
        name = str(required).strip()
        if name and name not in by_name:
            issues.append(_issue("error", "REQUIRED_INSTANCE_MISSING", "A required instance is missing.", instance=name))
    for requirement in rules.get("required_parameters") or []:
        if not isinstance(requirement, dict):
            raise ValueError("each required_parameters entry must be an object")
        instance_name = str(requirement.get("instance") or "").strip()
        parameter_name = str(requirement.get("parameter") or "").strip()
        if not instance_name or not parameter_name:
            raise ValueError("required parameter rules need instance and parameter")
        instance = by_name.get(instance_name)
        if instance is None:
            if not any(
                issue["code"] == "REQUIRED_INSTANCE_MISSING"
                and issue.get("context", {}).get("instance") == instance_name
                for issue in issues
            ):
                issues.append(
                    _issue("error", "REQUIRED_INSTANCE_MISSING", "A required instance is missing.", instance=instance_name)
                )
            continue
        parameters = instance.get("parameters") or {}
        if parameter_name not in parameters:
            issues.append(_issue("error", "REQUIRED_PARAMETER_MISSING", "A required parameter is missing.", instance=instance_name, parameter=parameter_name))
        elif bool(requirement.get("non_empty", True)) and not str(parameters[parameter_name]).strip():
            issues.append(_issue("error", "REQUIRED_PARAMETER_EMPTY", "A required parameter is empty.", instance=instance_name, parameter=parameter_name))

    errors = [item for item in issues if item["severity"] == "error"]
    warnings = [item for item in issues if item["severity"] == "warning"]
    return {
        "design_name": snapshot.get("design_name"),
        "passed": not errors,
        "error_count": len(errors),
        "warning_count": len(warnings),
        "issues": issues,
        "summary": {
            "instance_count": len(instances),
            "net_count": len(nets),
            "has_ground": has_ground,
            "has_simulation_controller": has_controller,
        },
        "limitations": [
            "This static check does not prove electrical connectivity, simulation convergence, or specification compliance."
        ],
    }
