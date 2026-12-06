from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import traceback
from pathlib import Path
from typing import Any

try:
    from .rf_metrics import calculate_metric, evaluate_goal, flatten_scalars, summarize
except ImportError:  # The ADS worker also runs this file directly with bundled Python.
    from rf_metrics import calculate_metric, evaluate_goal, flatten_scalars, summarize


def jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, complex):
        return {"real": value.real, "imag": value.imag}
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [jsonable(item) for item in value]
    if hasattr(value, "tolist"):
        try:
            return jsonable(value.tolist())
        except Exception:
            pass
    if hasattr(value, "item"):
        try:
            return jsonable(value.item())
        except Exception:
            pass
    return repr(value)


def _artifacts(directory: Path, limit: int = 500) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    if not directory.is_dir():
        return rows
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            rows.append(
                {
                    "path": str(path),
                    "relative_path": str(path.relative_to(directory)),
                    "size": path.stat().st_size,
                }
            )
            if len(rows) >= limit:
                break
    return rows


def _dataset_blocks(dataset_object: Any) -> list[str]:
    for attribute in ("varblocks", "data", "dataframes"):
        value = getattr(dataset_object, attribute, None)
        if isinstance(value, dict):
            return [str(key) for key in value.keys()]
    return []


def probe(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import ads

    return {
        "edatoolbox_importable": True,
        "ads_location": ads.get_ads_location(),
        "hpeesof_dir": payload.get("install_root") or os.environ.get("HPEESOF_DIR"),
    }


def run_netlist(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import ads

    netlist_path = Path(payload["netlist_path"])
    output_dir = Path(payload["output_dir"])
    working_dir = Path(payload.get("working_dir") or output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    working_dir.mkdir(parents=True, exist_ok=True)
    output_file = Path(payload.get("output_file") or working_dir / "hpeesofsim.log")
    staged_netlist = Path(payload.get("staged_netlist") or working_dir / "simulation.ckt")
    simulator = ads.CircuitSimulator(hpeesof_dir=payload.get("install_root"))
    return_code = simulator.run_netlist(
        netlist_path.read_text(encoding="utf-8"),
        output_dir=str(output_dir),
        working_dir=str(working_dir),
        output_file=str(output_file),
        netlist_file=str(staged_netlist),
        dataset_name=payload.get("dataset_name"),
        rel_data_dir=payload.get("rel_data_dir"),
    )
    return {
        "return_code": return_code,
        "netlist_path": str(netlist_path),
        "staged_netlist": str(staged_netlist),
        "output_dir": str(output_dir),
        "output_file": str(output_file),
        "artifacts": _artifacts(output_dir),
    }


def generate_netlist(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import ads

    application = ads.ADS(hpeesof_dir=payload.get("install_root"))
    lcv = ads.LibraryCellView(
        library=payload["library"],
        cell=payload["cell"],
        view=payload.get("view") or "schematic",
    )
    netlist = application.generate_netlist(payload["workspace"], lcv)
    output_path = Path(payload["output_path"])
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(netlist, encoding="utf-8")
    return {"output_path": str(output_path), "characters": len(netlist), "lcv": jsonable(lcv)}


def archive_workspace(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import ads

    application = ads.ADS(hpeesof_dir=payload.get("install_root"))
    result = application.archive_workspace(payload["workspace"], payload["output_path"])
    return {"workspace": payload["workspace"], "output_path": payload["output_path"], "result": jsonable(result)}


def unarchive_workspace(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import ads

    application = ads.ADS(hpeesof_dir=payload.get("install_root"))
    result = application.unarchive_workspace(payload["archive_path"], payload["output_dir"])
    return {"archive_path": payload["archive_path"], "output_dir": payload["output_dir"], "result": jsonable(result)}


def dataset_info(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import dataset

    path = Path(payload["dataset_path"])
    data = dataset.Dataset(str(path))
    blocks = _dataset_blocks(data)
    details: dict[str, Any] = {}
    for block in blocks[: int(payload.get("max_blocks", 200))]:
        details[block] = {
            "independent_variables": jsonable(data.ivar_names(block)),
            "dependent_variables": jsonable(data.dvar_names(block)),
        }
    return {"dataset_path": str(path), "size": path.stat().st_size, "blocks": details}


def dataset_trace(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import dataset

    path = Path(payload["dataset_path"])
    block = payload["block"]
    variable = payload["variable"]
    max_points = int(payload.get("max_points", 5000))
    data = dataset.Dataset(str(path))
    values = data.values(block, variable)
    try:
        total = len(values)
    except TypeError:
        values = [values]
        total = 1
    rows = list(values[:max_points]) if hasattr(values, "__getitem__") else list(values)[:max_points]
    return {
        "dataset_path": str(path),
        "block": block,
        "variable": variable,
        "total_points": total,
        "returned_points": len(rows),
        "truncated": total > len(rows),
        "values": jsonable(rows),
    }


def evaluate_rf_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import dataset

    path = Path(payload["dataset_path"])
    block = str(payload["block"])
    specifications = payload.get("metrics") or []
    if not isinstance(specifications, list) or not specifications:
        raise ValueError("metrics must be a non-empty list")
    if len(specifications) > 50:
        raise ValueError("metrics may contain at most 50 entries")
    data = dataset.Dataset(str(path))
    independent = [str(name) for name in data.ivar_names(block)]
    frequency_variable = str(payload.get("frequency_variable") or "").strip()
    if not frequency_variable:
        candidates = [name for name in independent if "freq" in name.casefold()]
        frequency_variable = candidates[0] if candidates else (independent[0] if independent else "")
    if not frequency_variable:
        raise ValueError("frequency_variable is required because the dataset block has no independent variable")
    frequencies = [float(value) for value in flatten_scalars(data.values(block, frequency_variable))]
    max_points = int(payload.get("max_points", 5000))
    if len(frequencies) > max_points:
        raise ValueError(f"dataset contains {len(frequencies)} frequency points; maximum is {max_points}")
    if not frequencies:
        raise ValueError("frequency trace is empty")

    rows: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    for index, specification in enumerate(specifications):
        if not isinstance(specification, dict):
            raise ValueError("each metric must be an object")
        kind = str(specification.get("kind") or "db").strip().lower()
        name = str(specification.get("name") or f"metric_{index + 1}").strip()
        if not name or name in seen_names:
            raise ValueError("metric names must be non-empty and unique")
        seen_names.add(name)
        variable_map = specification.get("variables")
        if variable_map is not None:
            if not isinstance(variable_map, dict):
                raise ValueError("metric.variables must be an object")
            requested = {str(key).casefold(): str(value).strip() for key, value in variable_map.items()}
        else:
            variable = str(specification.get("variable") or "").strip()
            if not variable:
                raise ValueError(f"metric {name!r} requires variable or variables")
            requested = {"value": variable}
        traces = {key: flatten_scalars(data.values(block, variable)) for key, variable in requested.items()}
        if any(len(values) != len(frequencies) for values in traces.values()):
            lengths = {key: len(values) for key, values in traces.items()}
            raise ValueError(f"metric {name!r} trace lengths {lengths} do not match frequency length {len(frequencies)}")

        frequency_min = specification.get("frequency_min")
        frequency_max = specification.get("frequency_max")
        selected = [
            point
            for point, frequency in enumerate(frequencies)
            if (frequency_min is None or frequency >= float(frequency_min))
            and (frequency_max is None or frequency <= float(frequency_max))
        ]
        if not selected:
            raise ValueError(f"metric {name!r} contains no points in the requested frequency range")
        selected_frequencies = [frequencies[point] for point in selected]
        selected_traces = {key: [values[point] for point in selected] for key, values in traces.items()}
        values = calculate_metric(
            kind,
            selected_traces,
            selected_frequencies,
            floor_db=float(specification.get("floor_db", -300.0)),
        )
        summary = summarize(values, str(specification.get("reduction") or "max"))
        row: dict[str, Any] = {
            "name": name,
            "kind": kind,
            "variable": requested.get("value"),
            "variables": requested if "value" not in requested else None,
            "point_count": len(values),
            "frequency_range": {"min": min(selected_frequencies), "max": max(selected_frequencies)},
            "summary": summary,
        }
        goal = specification.get("goal")
        if goal is not None:
            if not isinstance(goal, dict):
                raise ValueError("metric.goal must be an object")
            row["goal"] = evaluate_goal(values, selected_frequencies, summary, goal)
        if bool(payload.get("include_series", False)):
            row["series"] = {"frequency": selected_frequencies, "value": values}
        rows.append(row)

    goals = [row for row in rows if "goal" in row]
    failed = [row["name"] for row in goals if not row["goal"]["passed"]]
    return {
        "dataset_path": str(path),
        "block": block,
        "frequency_variable": frequency_variable,
        "frequency_unit": str(payload.get("frequency_unit") or "Hz"),
        "metric_count": len(rows),
        "goal_count": len(goals),
        "passed": None if not goals else not failed,
        "failed_metrics": failed,
        "metrics": rows,
    }


def _parameter_cases(parameters: dict[str, Any], max_cases: int) -> list[dict[str, Any]]:
    if not parameters:
        raise ValueError("parameters must be a non-empty object")
    names = []
    values = []
    for raw_name, raw_values in parameters.items():
        name = str(raw_name).strip()
        if not name or not isinstance(raw_values, list) or not raw_values:
            raise ValueError("each parameter must have a non-empty name and value list")
        names.append(name)
        values.append(raw_values)
    total = math.prod(len(items) for items in values)
    if total > max_cases:
        raise ValueError(f"parameter sweep expands to {total} cases; maximum is {max_cases}")
    return [dict(zip(names, combination, strict=True)) for combination in itertools.product(*values)]


def _render_template(template: str, values: dict[str, Any]) -> str:
    rendered = template
    for name, value in values.items():
        token = "{{" + name + "}}"
        if token not in rendered:
            raise ValueError(f"template token is missing: {token}")
        rendered = rendered.replace(token, str(value))
    if "{{" in rendered or "}}" in rendered:
        raise ValueError("unresolved template token remains after substitution")
    return rendered


def _metric_value(values: Any, *, reduction: str, component: str) -> float:
    try:
        rows = list(values)
    except TypeError:
        rows = [values]
    if not rows:
        raise ValueError("metric trace is empty")

    def scalar(value: Any) -> float:
        item = value.item() if hasattr(value, "item") else value
        if hasattr(item, "tolist"):
            item = item.tolist()
        while isinstance(item, (list, tuple)):
            if not item:
                raise ValueError("metric row is empty")
            item = item[-1]
        if component == "magnitude":
            return float(abs(item))
        if component == "real":
            return float(item.real if hasattr(item, "real") else item)
        if component == "imag":
            return float(item.imag if hasattr(item, "imag") else 0.0)
        raise ValueError("metric component must be magnitude, real, or imag")

    numbers = [scalar(value) for value in rows]
    reducers = {
        "first": lambda: numbers[0],
        "last": lambda: numbers[-1],
        "min": lambda: min(numbers),
        "max": lambda: max(numbers),
        "mean": lambda: sum(numbers) / len(numbers),
    }
    if reduction not in reducers:
        raise ValueError("metric reduction must be first, last, min, max, or mean")
    return float(reducers[reduction]())


def parameter_sweep(payload: dict[str, Any]) -> dict[str, Any]:
    from keysight.edatoolbox import ads, dataset

    template_path = Path(payload["template_path"])
    root = Path(payload["output_dir"])
    root.mkdir(parents=True, exist_ok=True)
    max_cases = int(payload.get("max_cases", 100))
    cases = _parameter_cases(payload["parameters"], max_cases)
    template = template_path.read_text(encoding="utf-8")
    dataset_name = str(payload.get("dataset_name") or template_path.stem)
    metric = payload.get("metric") or {}
    if metric and not isinstance(metric, dict):
        raise ValueError("metric must be an object")
    simulator = ads.CircuitSimulator(hpeesof_dir=payload.get("install_root"))
    results: list[dict[str, Any]] = []
    for index, values in enumerate(cases):
        case_dir = root / f"case-{index:04d}"
        case_dir.mkdir(parents=True, exist_ok=True)
        netlist_path = case_dir / "simulation.ckt"
        output_path = case_dir / "hpeesofsim.log"
        netlist = _render_template(template, values)
        netlist_path.write_text(netlist, encoding="utf-8")
        row: dict[str, Any] = {"index": index, "parameters": jsonable(values), "directory": str(case_dir)}
        try:
            simulator.run_netlist(
                netlist,
                output_dir=str(case_dir / "output"),
                working_dir=str(case_dir),
                output_file=str(output_path),
                netlist_file=str(netlist_path),
                dataset_name=dataset_name,
                rel_data_dir=str(template_path.parent),
            )
            datasets = sorted(case_dir.rglob(f"{dataset_name}.ds"))
            if not datasets:
                raise RuntimeError(f"simulation completed without {dataset_name}.ds")
            row.update({"state": "COMPLETED", "dataset_path": str(datasets[0]), "log_path": str(output_path)})
            if metric:
                block = str(metric.get("block") or "").strip()
                variable = str(metric.get("variable") or "").strip()
                if not block or not variable:
                    raise ValueError("metric.block and metric.variable must be non-empty")
                data = dataset.Dataset(str(datasets[0]))
                row["metric"] = _metric_value(
                    data.values(block, variable),
                    reduction=str(metric.get("reduction") or "last").lower(),
                    component=str(metric.get("component") or "magnitude").lower(),
                )
        except Exception as exc:
            row.update({"state": "FAILED", "error_type": type(exc).__name__, "error": str(exc), "log_path": str(output_path)})
            if bool(payload.get("fail_fast", False)):
                results.append(row)
                break
        results.append(row)

    completed = [row for row in results if row.get("state") == "COMPLETED"]
    response: dict[str, Any] = {
        "template_path": str(template_path),
        "output_dir": str(root),
        "case_count": len(results),
        "completed_count": len(completed),
        "failed_count": len(results) - len(completed),
        "cases": results,
    }
    objective = str(payload.get("objective") or "").lower()
    if objective:
        if objective not in {"min", "max"}:
            raise ValueError("objective must be min or max")
        ranked = [row for row in completed if isinstance(row.get("metric"), (int, float))]
        if not ranked:
            raise RuntimeError("no completed case produced a numeric metric")
        response["objective"] = objective
        response["best"] = (min if objective == "min" else max)(ranked, key=lambda row: row["metric"])
    return response


ACTIONS = {
    "probe": probe,
    "run-netlist": run_netlist,
    "generate-netlist": generate_netlist,
    "archive-workspace": archive_workspace,
    "unarchive-workspace": unarchive_workspace,
    "dataset-info": dataset_info,
    "dataset-trace": dataset_trace,
    "evaluate-rf-metrics": evaluate_rf_metrics,
    "parameter-sweep": parameter_sweep,
}


def execute(action: str, payload: dict[str, Any]) -> dict[str, Any]:
    if action not in ACTIONS:
        raise ValueError(f"Unsupported worker action: {action}")
    return ACTIONS[action](payload)


def main() -> None:
    parser = argparse.ArgumentParser(description="Keysight ADS MCP worker")
    parser.add_argument("--action", required=True, choices=sorted(ACTIONS))
    parser.add_argument("--request", required=True)
    parser.add_argument("--result", required=True)
    args = parser.parse_args()
    request_path = Path(args.request)
    result_path = Path(args.result)
    result_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        payload = json.loads(request_path.read_text(encoding="utf-8"))
        result = {"ok": True, "action": args.action, "result": execute(args.action, payload)}
        exit_code = 0
    except Exception as exc:
        result = {
            "ok": False,
            "action": args.action,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }
        exit_code = 1
    result_path.write_text(json.dumps(jsonable(result), ensure_ascii=False, indent=2), encoding="utf-8")
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
