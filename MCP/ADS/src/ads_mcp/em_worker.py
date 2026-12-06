from __future__ import annotations

import argparse
import json
import time
import traceback
from pathlib import Path
from typing import Any


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if hasattr(value, "tolist"):
        try:
            return _jsonable(value.tolist())
        except Exception:
            pass
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except Exception:
            pass
    return repr(value)


def _artifacts(directory: Path, limit: int = 500) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted(directory.rglob("*")):
        if path.is_file():
            rows.append({"path": str(path), "relative_path": str(path.relative_to(directory)), "size": path.stat().st_size})
            if len(rows) >= limit:
                break
    return rows


def _engine_matches(requested: str, configured: str) -> bool:
    value = configured.strip().casefold()
    if requested == "momentum":
        return "momentum" in value or "momengine" in value
    if requested == "fem":
        return value.endswith(".fem") or value == "femengine"
    return False


def run(payload: dict[str, Any]) -> dict[str, Any]:
    import empro
    import empro.toolkit.analysis
    import empro.toolkit.simulation
    from keysight.edatoolbox import ads, xxpro

    workspace = Path(payload["workspace_path"]).resolve()
    job_directory = Path(payload["job_directory"]).resolve()
    job_directory.mkdir(parents=True, exist_ok=True)
    pro_lcv = ads.LibraryCellView(
        library=payload["library"],
        cell=payload["cell"],
        view=payload["view"],
    )
    print(f"Loading EM view {payload['library']}:{payload['cell']}:{payload['view']}", flush=True)
    xxpro.use_workspace(str(workspace))
    xxpro.load_pro_view(pro_lcv)
    with empro.activeProject as project:
        analyses = list(project.analyses)
        if not analyses:
            raise RuntimeError("the selected EM view contains no analysis")
        requested_name = str(payload.get("analysis_name") or "").strip()
        if requested_name:
            matches = [item for item in analyses if str(getattr(item, "name", "")) == requested_name]
            if len(matches) != 1:
                raise ValueError(f"analysis_name {requested_name!r} matched {len(matches)} analyses")
            active_analysis = matches[0]
        else:
            index = int(payload.get("analysis_index", -1))
            try:
                active_analysis = analyses[index]
            except IndexError as exc:
                raise ValueError(f"analysis_index {index} is outside {len(analyses)} available analyses") from exc
        analysis_name = str(getattr(active_analysis, "name", ""))
        configured_simulator = str(active_analysis.simulationSettings.simulator)
        if not _engine_matches(str(payload["engine"]), configured_simulator):
            raise RuntimeError(
                f"configured simulator {configured_simulator!r} does not match requested engine {payload['engine']!r}"
            )
        print(f"Running analysis {analysis_name or '<unnamed>'}", flush=True)
        empro.toolkit.analysis.runAnalysis(active_analysis, waitForConfirmation=False, saveProject=True)
        project.simulations.isQueueHeld = False
        if len(project.simulations) < 1:
            raise RuntimeError("runAnalysis did not create a simulation entry")
        simulation = project.simulations[-1]
        empro.toolkit.simulation.wait(simulation)
        print("EM simulation wait completed; extracting circuit results", flush=True)
        results = empro.analysis.CircuitResults(active_analysis)
        ports = int(results.nbPorts())
        frequencies = [float(value) for value in results.frequencies()]
        if ports < 1 or not frequencies:
            raise RuntimeError("EM simulation produced no bounded S-parameter result")
        touchstone_path = job_directory / f"em_result.s{ports}p"
        dataset_path = job_directory / "em_result.ds"
        touchstone_written = bool(results.write(str(touchstone_path), "touchstone", 12))
        dataset_written = bool(results.write(str(dataset_path), "ads_dataset", 12))
        if not touchstone_written or not touchstone_path.is_file():
            raise RuntimeError("CircuitResults did not export a Touchstone file")
        port_names = [str(results.portName(index)) for index in range(ports)]
    return {
        "engine_requested": payload["engine"],
        "configured_simulator": configured_simulator,
        "workspace_path": str(workspace),
        "library": payload["library"],
        "cell": payload["cell"],
        "view": payload["view"],
        "analysis_name": analysis_name,
        "analysis_count": len(analyses),
        "ports": ports,
        "port_names": port_names,
        "frequency_points": len(frequencies),
        "frequency_range_hz": {"min": min(frequencies), "max": max(frequencies)},
        "touchstone_path": str(touchstone_path),
        "dataset_path": str(dataset_path) if dataset_written and dataset_path.is_file() else None,
        "artifacts": _artifacts(job_directory),
        "verification_note": "The configured analysis completed and exported S-parameters; inspect logs and engineering goals before acceptance.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Keysight ADS MCP EM worker")
    parser.add_argument("--request", required=True)
    parser.add_argument("--result", required=True)
    args = parser.parse_args()
    request_path = Path(args.request)
    result_path = Path(args.result)
    result_path.parent.mkdir(parents=True, exist_ok=True)
    started = time.time()
    try:
        payload = json.loads(request_path.read_text(encoding="utf-8"))
        result = {"ok": True, "action": "run-em", "elapsed_seconds": time.time() - started, "result": run(payload)}
        exit_code = 0
    except Exception as exc:
        result = {
            "ok": False,
            "action": "run-em",
            "elapsed_seconds": time.time() - started,
            "error_type": type(exc).__name__,
            "error": str(exc),
            "traceback": traceback.format_exc(),
        }
        exit_code = 1
    result_path.write_text(json.dumps(_jsonable(result), ensure_ascii=False, indent=2), encoding="utf-8")
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
