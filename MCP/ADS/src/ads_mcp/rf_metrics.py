from __future__ import annotations

import cmath
import math
from typing import Any


_SINGLE_TRACE_KINDS = {
    "magnitude",
    "db",
    "gain_db",
    "phase_deg",
    "real",
    "imag",
    "vswr",
    "return_loss_db",
    "insertion_loss_db",
    "group_delay_ns",
}
_STABILITY_KINDS = {"stability_k", "stability_mu"}
_REDUCTIONS = {"first", "last", "min", "max", "mean"}


def flatten_scalars(value: Any) -> list[Any]:
    if hasattr(value, "tolist"):
        value = value.tolist()
    if isinstance(value, (list, tuple)):
        rows: list[Any] = []
        for item in value:
            rows.extend(flatten_scalars(item))
        return rows
    if hasattr(value, "item"):
        try:
            value = value.item()
        except Exception:
            pass
    return [value]


def _complex(value: Any) -> complex:
    if isinstance(value, dict) and {"real", "imag"}.issubset(value):
        return complex(float(value["real"]), float(value["imag"]))
    return complex(value)


def _db(value: complex, *, floor_db: float) -> float:
    magnitude = abs(value)
    if magnitude <= 0.0:
        return floor_db
    return max(float(20.0 * math.log10(magnitude)), floor_db)


def _unwrap_phase(values: list[complex]) -> list[float]:
    phases = [cmath.phase(value) for value in values]
    for index in range(1, len(phases)):
        delta = phases[index] - phases[index - 1]
        while delta > math.pi:
            phases[index] -= 2.0 * math.pi
            delta -= 2.0 * math.pi
        while delta < -math.pi:
            phases[index] += 2.0 * math.pi
            delta += 2.0 * math.pi
    return phases


def _group_delay_ns(values: list[complex], frequencies: list[float]) -> list[float]:
    if len(values) < 2:
        raise ValueError("group_delay_ns requires at least two frequency points")
    phases = _unwrap_phase(values)
    result: list[float] = []
    for index in range(len(values)):
        left = max(0, index - 1)
        right = min(len(values) - 1, index + 1)
        delta_frequency = frequencies[right] - frequencies[left]
        if delta_frequency == 0.0:
            raise ValueError("group_delay_ns requires distinct frequency points")
        seconds = -(phases[right] - phases[left]) / (2.0 * math.pi * delta_frequency)
        result.append(float(seconds * 1.0e9))
    return result


def _stability_values(kind: str, traces: dict[str, list[complex]]) -> list[float]:
    required = {"s11", "s12", "s21", "s22"}
    if set(traces) != required:
        raise ValueError("stability metrics require variables named s11, s12, s21, and s22")
    lengths = {len(values) for values in traces.values()}
    if len(lengths) != 1:
        raise ValueError("stability metric traces must have equal lengths")
    result: list[float] = []
    for s11, s12, s21, s22 in zip(
        traces["s11"], traces["s12"], traces["s21"], traces["s22"], strict=True
    ):
        delta = s11 * s22 - s12 * s21
        if kind == "stability_k":
            denominator = 2.0 * abs(s12 * s21)
            value = (1.0 - abs(s11) ** 2 - abs(s22) ** 2 + abs(delta) ** 2) / denominator if denominator else 1.0e12
        else:
            denominator = abs(s22 - delta * s11.conjugate()) + abs(s12 * s21)
            value = (1.0 - abs(s11) ** 2) / denominator if denominator else 1.0e12
        result.append(float(value))
    return result


def calculate_metric(
    kind: str,
    traces: dict[str, list[Any]],
    frequencies: list[float],
    *,
    floor_db: float = -300.0,
) -> list[float]:
    kind_value = str(kind).strip().lower()
    complex_traces = {name: [_complex(value) for value in values] for name, values in traces.items()}
    if kind_value in _STABILITY_KINDS:
        return _stability_values(kind_value, complex_traces)
    if kind_value not in _SINGLE_TRACE_KINDS:
        allowed = sorted(_SINGLE_TRACE_KINDS | _STABILITY_KINDS)
        raise ValueError(f"unsupported metric kind {kind!r}; expected one of {allowed}")
    if set(complex_traces) != {"value"}:
        raise ValueError(f"{kind_value} requires exactly one variable")
    values = complex_traces["value"]
    if kind_value == "group_delay_ns":
        return _group_delay_ns(values, frequencies)
    result: list[float] = []
    for value in values:
        if kind_value == "magnitude":
            result.append(float(abs(value)))
        elif kind_value in {"db", "gain_db"}:
            result.append(_db(value, floor_db=floor_db))
        elif kind_value == "phase_deg":
            result.append(float(math.degrees(cmath.phase(value))))
        elif kind_value == "real":
            result.append(float(value.real))
        elif kind_value == "imag":
            result.append(float(value.imag))
        elif kind_value == "vswr":
            magnitude = abs(value)
            result.append(float((1.0 + magnitude) / (1.0 - magnitude)) if magnitude < 1.0 else 1.0e12)
        elif kind_value in {"return_loss_db", "insertion_loss_db"}:
            result.append(float(-_db(value, floor_db=floor_db)))
    return result


def summarize(values: list[float], reduction: str) -> dict[str, Any]:
    if not values:
        raise ValueError("metric contains no points in the requested frequency range")
    reduction_value = str(reduction or "max").strip().lower()
    if reduction_value not in _REDUCTIONS:
        raise ValueError(f"reduction must be one of {sorted(_REDUCTIONS)}")
    summary = {
        "first": float(values[0]),
        "last": float(values[-1]),
        "min": float(min(values)),
        "max": float(max(values)),
        "mean": float(sum(values) / len(values)),
    }
    summary["reduction"] = reduction_value
    summary["value"] = summary[reduction_value]
    return summary


def _compare(value: float, goal: dict[str, Any]) -> bool:
    operator = str(goal.get("operator") or "").strip().lower()
    aliases = {"lt": "<", "lte": "<=", "gt": ">", "gte": ">="}
    operator = aliases.get(operator, operator)
    if operator in {"<", "<=", ">", ">="}:
        if "target" not in goal:
            raise ValueError("goal.target is required")
        target = float(goal["target"])
        return {"<": value < target, "<=": value <= target, ">": value > target, ">=": value >= target}[operator]
    if operator == "between":
        low = float(goal["min"])
        high = float(goal["max"])
        if low > high:
            raise ValueError("goal.min must not exceed goal.max")
        return low <= value <= high
    if operator == "outside":
        low = float(goal["min"])
        high = float(goal["max"])
        if low > high:
            raise ValueError("goal.min must not exceed goal.max")
        return value <= low or value >= high
    raise ValueError("goal.operator must be <, <=, >, >=, between, or outside")


def evaluate_goal(
    values: list[float],
    frequencies: list[float],
    summary: dict[str, Any],
    goal: dict[str, Any],
) -> dict[str, Any]:
    scope = str(goal.get("scope") or "all").strip().lower()
    if scope not in {"all", "reduced"}:
        raise ValueError("goal.scope must be all or reduced")
    failed = [index for index, value in enumerate(values) if not _compare(value, goal)]
    if scope == "reduced":
        passed = _compare(float(summary["value"]), goal)
        return {
            **goal,
            "scope": scope,
            "passed": passed,
            "evaluated_points": 1,
            "failed_points": 0 if passed else 1,
            "pass_fraction": 1.0 if passed else 0.0,
            "failure_samples": []
            if passed
            else [{"reduction": summary["reduction"], "value": float(summary["value"])}],
        }
    else:
        passed = not failed
    return {
        **goal,
        "scope": scope,
        "passed": passed,
        "evaluated_points": len(values) if scope == "all" else 1,
        "failed_points": len(failed),
        "pass_fraction": float((len(values) - len(failed)) / len(values)) if scope == "all" else (1.0 if passed else 0.0),
        "failure_samples": [
            {"index": index, "frequency": frequencies[index], "value": values[index]} for index in failed[:20]
        ],
    }
