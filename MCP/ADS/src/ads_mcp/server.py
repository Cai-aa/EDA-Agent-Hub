from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from mcp.server import MCPServer

from .bridge_client import ADSBridgeClient
from .design_validation import validate_design_snapshot
from .em_jobs import EMJobManager, find_empro_runtime
from .environment import detect_environment, find_ads_installation
from .jobs import JobManager
from .security import bounded_int, validate_ads_name, validate_dataset_name, within
from .settings import Settings
from .touchstone import read_touchstone_trace
from .worker_client import run_worker


INSTRUCTIONS = """You are controlling Keysight Advanced Design System through a safety-bounded MCP server.

Start with ads_detect_environment. Use the batch tools for reproducible netlist simulations and dataset
inspection. Use the live bridge only after ads_bridge_ping succeeds. All project, netlist, dataset, and
result paths are confined to ADS_MCP_WORKSPACE. Inspect job logs and result artifacts before claiming a
simulation succeeded. Use the asynchronous EM job tools for a configured Momentum or FEM Pro view; an EM
job is complete only after CircuitResults exports readable S-parameters. Live schematic edits run on the
ADS main thread. UI actions, EM launches, workspace replacement, and button clicks require explicit
confirmation. A triggered UI action is not proof that its dialog completed or that an EM solve succeeded;
inspect the ADS window, job monitor, logs, artifacts, and requested engineering goals.
"""

VOLTAGE_DIVIDER_NETLIST = r'''; Top Design: "run_schematic_lib:voltage_divider:schematic"
; Netlisted using Hierarchy Policy: "Standard_ic"

Options ResourceUsage=yes UseNutmegFormat=no EnableOptim=no TopDesignName="run_schematic_lib:voltage_divider:schematic" DcopOutputNodeVoltages=yes DcopOutputPinCurrents=yes DcopOutputAllSweepPoints=no DcopOutputDcopType=0
R:R1  in out R=50 Ohm Noise=yes
R:R2  out 0 R=10 Ohm Noise=yes
V_Source:SRC1  in 0 Type="V_DC" Vdc=1.0 V SaveCurrent=1
DC:DC1 StatusLevel=2 DevOpPtLevel=0 UseFiniteDiff=no PrintOpPoint=no Restart=1 \
OutputPlan="DC1_Output"

OutputPlan:DC1_Output \
    Type="Output" \
    UseNodeNestLevel=yes \
    NodeNestLevel=2 \
    UseEquationNestLevel=yes \
    EquationNestLevel=2 \
    UseSavedEquationNestLevel=yes \
    SavedEquationNestLevel=2 \
    UseDeviceCurrentNestLevel=no \
    DeviceCurrentNestLevel=0 \
    DeviceCurrentDeviceType="All" \
    DeviceCurrentSymSyntax=yes \
    UseCurrentNestLevel=yes \
    CurrentNestLevel=999 \
    UseDeviceVoltageNestLevel=no \
    DeviceVoltageNestLevel=0 \
    DeviceVoltageDeviceType="All"
'''


settings = Settings.from_environment()
jobs = JobManager(settings)
em_jobs = EMJobManager(settings)
bridge = ADSBridgeClient(settings)
mcp = MCPServer("keysight-ads-mcp", instructions=INSTRUCTIONS, version="0.5.0")


def _design_target(
    library: str,
    cell: str,
    view: str,
    current: bool,
    *,
    open_window: bool = False,
) -> dict[str, Any]:
    if open_window:
        return {
            "current": False,
            "library": validate_ads_name(library, field="library"),
            "cell": validate_ads_name(cell, field="cell"),
            "view": validate_ads_name(view, field="view"),
            "open_window": True,
        }
    if current:
        return {"current": True}
    return {
        "current": False,
        "library": validate_ads_name(library, field="library"),
        "cell": validate_ads_name(cell, field="cell"),
        "view": validate_ads_name(view, field="view"),
    }


def _resolved_install_root() -> Path:
    root, _ = find_ads_installation(settings.install_root)
    if root is None:
        raise RuntimeError("Keysight ADS installation was not found")
    return root


@mcp.tool()
def ads_detect_environment() -> dict[str, Any]:
    """Detect the local ADS installation, bundled Python APIs, batch simulator, bridge configuration, and workspace."""
    return detect_environment(settings)


@mcp.tool()
def ads_create_voltage_divider_example(directory: str = "examples/voltage-divider") -> dict[str, Any]:
    """Create a known-good Keysight EDA Toolbox voltage-divider netlist inside the MCP workspace."""
    target_dir = within(directory, settings.ensure_workspace())
    target_dir.mkdir(parents=True, exist_ok=True)
    netlist_path = target_dir / "voltage_divider.ckt"
    netlist_path.write_text(VOLTAGE_DIVIDER_NETLIST, encoding="utf-8")
    return {"directory": str(target_dir), "netlist_path": str(netlist_path), "dataset_name": "voltage_divider"}


@mcp.tool()
def ads_generate_netlist(
    workspace_path: str,
    library: str,
    cell: str,
    view: str = "schematic",
    output_path: str = "generated/netlist.ckt",
    timeout: float = 120.0,
) -> dict[str, Any]:
    """Generate an ADS circuit netlist from a workspace Library:Cell:View using EDA Toolbox."""
    workspace = within(workspace_path, settings.ensure_workspace(), must_exist=True)
    output = within(output_path, settings.workspace_root)
    if not library.strip() or not cell.strip() or not view.strip():
        raise ValueError("library, cell, and view must be non-empty")
    return run_worker(
        settings,
        "generate-netlist",
        {
            "workspace": str(workspace),
            "library": library.strip(),
            "cell": cell.strip(),
            "view": view.strip(),
            "output_path": str(output),
        },
        timeout=timeout,
    )


@mcp.tool()
def ads_archive_workspace(workspace_path: str, output_path: str, timeout: float = 300.0) -> dict[str, Any]:
    """Archive an ADS workspace to a workspace-bounded .7zads file."""
    workspace = within(workspace_path, settings.ensure_workspace(), must_exist=True)
    output = within(output_path, settings.workspace_root)
    output.parent.mkdir(parents=True, exist_ok=True)
    return run_worker(
        settings,
        "archive-workspace",
        {"workspace": str(workspace), "output_path": str(output)},
        timeout=timeout,
    )


@mcp.tool()
def ads_unarchive_workspace(archive_path: str, output_directory: str, timeout: float = 300.0) -> dict[str, Any]:
    """Unarchive a workspace-bounded .7zads file into the ADS MCP workspace."""
    archive = within(archive_path, settings.ensure_workspace(), must_exist=True)
    output = within(output_directory, settings.workspace_root)
    output.mkdir(parents=True, exist_ok=True)
    return run_worker(
        settings,
        "unarchive-workspace",
        {"archive_path": str(archive), "output_dir": str(output)},
        timeout=timeout,
    )


@mcp.tool()
def ads_submit_circuit_simulation(netlist_path: str, dataset_name: str | None = None) -> dict[str, Any]:
    """Submit an ADS hpeesofsim circuit job asynchronously from a workspace-bounded netlist."""
    return jobs.submit(netlist_path, validate_dataset_name(dataset_name))


@mcp.tool()
def ads_get_job_status(job_id: str) -> dict[str, Any]:
    """Return the current state and structured result envelope for an ADS simulation job."""
    return jobs.status(job_id)


@mcp.tool()
def ads_list_jobs(limit: int = 50) -> dict[str, Any]:
    """List recent ADS simulation jobs."""
    return jobs.list(limit=bounded_int(limit, minimum=1, maximum=500, name="limit"))


@mcp.tool()
def ads_tail_job_log(job_id: str, source: str = "simulator", lines: int = 200) -> dict[str, Any]:
    """Read a bounded tail of simulator, worker stdout, or worker stderr logs."""
    return jobs.tail_log(
        job_id,
        source=source,
        lines=bounded_int(lines, minimum=1, maximum=settings.max_log_lines, name="lines"),
    )


@mcp.tool()
def ads_cancel_job(job_id: str) -> dict[str, Any]:
    """Cancel one ADS simulation process tree launched by this MCP server."""
    return jobs.cancel(job_id)


@mcp.tool()
def ads_list_job_artifacts(job_id: str, limit: int = 200) -> dict[str, Any]:
    """List bounded result artifacts created by an ADS simulation job."""
    return jobs.artifacts(job_id, limit=bounded_int(limit, minimum=1, maximum=1000, name="limit"))


@mcp.tool()
def ads_dataset_info(dataset_path: str, timeout: float = 60.0) -> dict[str, Any]:
    """List variable blocks and independent/dependent variables in an ADS .ds dataset."""
    path = within(dataset_path, settings.ensure_workspace(), must_exist=True)
    return run_worker(settings, "dataset-info", {"dataset_path": str(path), "max_blocks": 200}, timeout=timeout)


@mcp.tool()
def ads_read_dataset_trace(
    dataset_path: str,
    block: str,
    variable: str,
    max_points: int = 2000,
    timeout: float = 60.0,
) -> dict[str, Any]:
    """Read one bounded variable trace from an ADS .ds dataset; complex values are returned as real/imag pairs."""
    path = within(dataset_path, settings.ensure_workspace(), must_exist=True)
    if not block.strip() or not variable.strip():
        raise ValueError("block and variable must be non-empty")
    return run_worker(
        settings,
        "dataset-trace",
        {
            "dataset_path": str(path),
            "block": block.strip(),
            "variable": variable.strip(),
            "max_points": bounded_int(max_points, minimum=1, maximum=settings.max_result_points, name="max_points"),
        },
        timeout=timeout,
    )


@mcp.tool()
def ads_evaluate_rf_metrics(
    dataset_path: str,
    block: str,
    metrics: list[dict[str, Any]],
    frequency_variable: str = "",
    max_points: int = 5000,
    include_series: bool = False,
    timeout: float = 90.0,
) -> dict[str, Any]:
    """Evaluate bounded RF traces and goals over a frequency band, including dB, VSWR, group delay, K, and mu."""
    path = within(dataset_path, settings.ensure_workspace(), must_exist=True)
    if not block.strip():
        raise ValueError("block must be non-empty")
    if not isinstance(metrics, list) or not metrics:
        raise ValueError("metrics must be a non-empty list")
    return run_worker(
        settings,
        "evaluate-rf-metrics",
        {
            "dataset_path": str(path),
            "block": block.strip(),
            "metrics": metrics,
            "frequency_variable": frequency_variable.strip(),
            "max_points": bounded_int(max_points, minimum=2, maximum=settings.max_result_points, name="max_points"),
            "include_series": include_series,
        },
        timeout=timeout,
    )


@mcp.tool()
def ads_sweep_netlist_parameters(
    template_path: str,
    parameters: dict[str, list[Any]],
    output_directory: str = "sweeps/latest",
    dataset_name: str | None = None,
    metric: dict[str, Any] | None = None,
    max_cases: int = 100,
    fail_fast: bool = False,
    timeout: float = 900.0,
) -> dict[str, Any]:
    """Run a Cartesian parameter sweep over {{name}} tokens in a workspace-bounded ADS netlist template."""
    template = within(template_path, settings.ensure_workspace(), must_exist=True)
    output = within(output_directory, settings.workspace_root)
    return run_worker(
        settings,
        "parameter-sweep",
        {
            "template_path": str(template),
            "output_dir": str(output),
            "parameters": parameters,
            "dataset_name": validate_dataset_name(dataset_name) or template.stem,
            "metric": metric or {},
            "max_cases": bounded_int(max_cases, minimum=1, maximum=500, name="max_cases"),
            "fail_fast": fail_fast,
        },
        timeout=timeout,
    )


@mcp.tool()
def ads_optimize_netlist_parameters(
    template_path: str,
    parameters: dict[str, list[Any]],
    metric: dict[str, Any],
    objective: str = "min",
    output_directory: str = "optimizations/latest",
    dataset_name: str | None = None,
    max_cases: int = 100,
    fail_fast: bool = False,
    timeout: float = 900.0,
) -> dict[str, Any]:
    """Grid-search {{name}} netlist parameters and return the completed case with the minimum or maximum metric."""
    objective_value = objective.strip().lower()
    if objective_value not in {"min", "max"}:
        raise ValueError("objective must be min or max")
    if not metric:
        raise ValueError("metric must be non-empty")
    template = within(template_path, settings.ensure_workspace(), must_exist=True)
    output = within(output_directory, settings.workspace_root)
    return run_worker(
        settings,
        "parameter-sweep",
        {
            "template_path": str(template),
            "output_dir": str(output),
            "parameters": parameters,
            "dataset_name": validate_dataset_name(dataset_name) or template.stem,
            "metric": metric,
            "objective": objective_value,
            "max_cases": bounded_int(max_cases, minimum=1, maximum=500, name="max_cases"),
            "fail_fast": fail_fast,
        },
        timeout=timeout,
    )


@mcp.tool()
def ads_detect_em_runtime() -> dict[str, Any]:
    """Detect the ADS xxPro/EMPro Python runtime without launching a simulation."""
    return find_empro_runtime(settings)


@mcp.tool()
def ads_submit_em_simulation(
    workspace_path: str,
    library: str,
    cell: str,
    view: str,
    engine: str,
    analysis_name: str = "",
    analysis_index: int = -1,
    confirm: bool = False,
) -> dict[str, Any]:
    """Run one existing configured Momentum or FEM analysis asynchronously; requires confirm=true."""
    if not confirm:
        raise RuntimeError("EM simulation requires explicit confirm=true")
    return em_jobs.submit(
        workspace_path,
        library,
        cell,
        view,
        engine,
        analysis_name=analysis_name,
        analysis_index=bounded_int(analysis_index, minimum=-1, maximum=999, name="analysis_index"),
    )


@mcp.tool()
def ads_get_em_job_status(job_id: str) -> dict[str, Any]:
    """Return the state and result envelope for an asynchronous ADS EM job."""
    return em_jobs.status(job_id)


@mcp.tool()
def ads_list_em_jobs(limit: int = 50) -> dict[str, Any]:
    """List recent asynchronous ADS EM jobs."""
    return em_jobs.list(limit=bounded_int(limit, minimum=1, maximum=500, name="limit"))


@mcp.tool()
def ads_tail_em_job_log(job_id: str, source: str = "stdout", lines: int = 200) -> dict[str, Any]:
    """Read a bounded tail of an EM worker stdout, stderr, or result log."""
    return em_jobs.tail_log(
        job_id,
        source=source.strip().lower(),
        lines=bounded_int(lines, minimum=1, maximum=settings.max_log_lines, name="lines"),
    )


@mcp.tool()
def ads_cancel_em_job(job_id: str) -> dict[str, Any]:
    """Cancel one EM process tree launched by this MCP server."""
    return em_jobs.cancel(job_id)


@mcp.tool()
def ads_list_em_job_artifacts(job_id: str, limit: int = 200) -> dict[str, Any]:
    """List bounded files in one isolated ADS EM job directory."""
    return em_jobs.artifacts(job_id, limit=bounded_int(limit, minimum=1, maximum=1000, name="limit"))


@mcp.tool()
def ads_get_em_result(job_id: str) -> dict[str, Any]:
    """Return verified metadata from a COMPLETED EM job with exported S-parameters."""
    return em_jobs.result(job_id)


@mcp.tool()
def ads_read_em_sparameter(
    job_id: str,
    row: int = 1,
    column: int = 1,
    max_points: int = 2000,
) -> dict[str, Any]:
    """Read one bounded S[row,column] trace from a COMPLETED EM job Touchstone artifact."""
    result = em_jobs.result(job_id)
    touchstone = within(result["touchstone_path"], settings.workspace_root, must_exist=True)
    return read_touchstone_trace(
        touchstone,
        row=bounded_int(row, minimum=1, maximum=999, name="row"),
        column=bounded_int(column, minimum=1, maximum=999, name="column"),
        max_points=bounded_int(max_points, minimum=1, maximum=settings.max_result_points, name="max_points"),
    )


@mcp.tool()
def ads_bridge_ping() -> dict[str, Any]:
    """Check whether the authenticated ADS Python Addon bridge is reachable."""
    return bridge.ping()


@mcp.tool()
def ads_bridge_session_info() -> dict[str, Any]:
    """Inspect the live ADS process and active workspace through the Addon bridge."""
    return bridge.call("session_info", timeout=20.0)


@mcp.tool()
def ads_bridge_workspace_info() -> dict[str, Any]:
    """Inspect the active ADS workspace, libraries, and write modes."""
    return bridge.call("workspace_info", timeout=20.0)


@mcp.tool()
def ads_bridge_list_cells(library_name: str) -> dict[str, Any]:
    """List cells and views in one open ADS library."""
    if not library_name.strip():
        raise ValueError("library_name must be non-empty")
    return bridge.call("list_cells", {"library_name": library_name.strip()}, timeout=30.0)


@mcp.tool()
def ads_bridge_create_workspace(
    relative_path: str,
    force: bool = False,
    confirmation: str = "",
) -> dict[str, Any]:
    """Create and open a new live ADS workspace under ADS_MCP_WORKSPACE; requires a configured token."""
    path = within(relative_path, settings.ensure_workspace())
    return bridge.call(
        "create_workspace",
        {"path": str(path), "force": force, "confirmation": confirmation},
        timeout=60.0,
    )


@mcp.tool()
def ads_bridge_open_workspace(
    relative_path: str,
    force: bool = False,
    confirmation: str = "",
) -> dict[str, Any]:
    """Open an existing live ADS workspace under ADS_MCP_WORKSPACE; requires a configured token."""
    path = within(relative_path, settings.ensure_workspace(), must_exist=True)
    return bridge.call(
        "open_workspace",
        {"path": str(path), "force": force, "confirmation": confirmation},
        timeout=60.0,
    )


@mcp.tool()
def ads_bridge_close_workspace(confirmation: str) -> dict[str, Any]:
    """Close the current ADS workspace; confirmation must be CLOSE_CURRENT_WORKSPACE."""
    return bridge.call("close_workspace", {"confirmation": confirmation}, timeout=60.0)


@mcp.tool()
def ads_bridge_design_info(
    library: str = "",
    cell: str = "",
    view: str = "schematic",
    current: bool = True,
) -> dict[str, Any]:
    """Inspect instances, parameters, and nets in the current or named live ADS design."""
    return bridge.call("design_info", _design_target(library, cell, view, current), timeout=30.0)


@mcp.tool()
def ads_bridge_validate_design(
    rules: dict[str, Any] | None = None,
    library: str = "",
    cell: str = "",
    view: str = "schematic",
    current: bool = True,
) -> dict[str, Any]:
    """Run read-only structural checks on the current or named ADS design and return actionable issues."""
    snapshot = bridge.call("design_info", _design_target(library, cell, view, current), timeout=30.0)
    return validate_design_snapshot(snapshot, rules)


@mcp.tool()
def ads_bridge_open_design_window(library: str, cell: str, view: str = "schematic") -> dict[str, Any]:
    """Open and activate a named Library:Cell:View in an ADS application design window."""
    payload = {
        "library": validate_ads_name(library, field="library"),
        "cell": validate_ads_name(cell, field="cell"),
        "view": validate_ads_name(view, field="view"),
    }
    return bridge.call("open_design_window", payload, timeout=45.0)


@mcp.tool()
def ads_bridge_create_design(
    library: str,
    cell: str,
    kind: str = "schematic",
    view: str = "",
    open_window: bool = False,
) -> dict[str, Any]:
    """Create and save a blank schematic or layout, optionally opening its ADS design window."""
    kind_value = kind.strip().lower()
    if kind_value not in {"schematic", "layout"}:
        raise ValueError("kind must be schematic or layout")
    return bridge.call(
        "create_design",
        {
            "library": validate_ads_name(library, field="library"),
            "cell": validate_ads_name(cell, field="cell"),
            "view": validate_ads_name(view or kind_value, field="view"),
            "kind": kind_value,
            "open_window": open_window,
        },
        timeout=60.0,
    )


@mcp.tool()
def ads_bridge_edit_schematic(
    components: list[dict[str, Any]] | None = None,
    wires: list[dict[str, Any]] | None = None,
    parameter_updates: list[dict[str, Any]] | None = None,
    delete_instances: list[str] | None = None,
    library: str = "",
    cell: str = "",
    view: str = "schematic",
    current: bool = True,
    save: bool = True,
    open_window: bool = False,
) -> dict[str, Any]:
    """Batch-edit a live schematic; open_window first opens/activates the named Library:Cell:View."""
    payload = _design_target(library, cell, view, current, open_window=open_window)
    payload.update(
        {
            "components": components or [],
            "wires": wires or [],
            "parameter_updates": parameter_updates or [],
            "delete_instances": delete_instances or [],
            "save": save,
        }
    )
    return bridge.call("edit_design", payload, timeout=60.0)


@mcp.tool()
def ads_bridge_place_component(
    master_library: str,
    master_cell: str,
    origin: list[float],
    name: str = "",
    parameters: dict[str, Any] | None = None,
    angle: float = 0.0,
    master_view: str = "symbol",
    library: str = "",
    cell: str = "",
    view: str = "schematic",
    current: bool = True,
    open_window: bool = False,
) -> dict[str, Any]:
    """Place one component, optionally opening the named ADS design window before drawing."""
    if len(origin) != 2:
        raise ValueError("origin must contain exactly [x, y]")
    component = {
        "master": {
            "library": validate_ads_name(master_library, field="master_library"),
            "cell": validate_ads_name(master_cell, field="master_cell"),
            "view": validate_ads_name(master_view, field="master_view"),
        },
        "origin": [float(origin[0]), float(origin[1])],
        "name": name.strip(),
        "angle": float(angle),
        "parameters": parameters or {},
    }
    payload = _design_target(library, cell, view, current, open_window=open_window)
    payload.update({"components": [component], "save": True})
    return bridge.call("edit_design", payload, timeout=45.0)


@mcp.tool()
def ads_bridge_add_wire(
    points: list[list[float]],
    label: str = "",
    library: str = "",
    cell: str = "",
    view: str = "schematic",
    current: bool = True,
    open_window: bool = False,
) -> dict[str, Any]:
    """Add one polyline wire, optionally opening the named ADS design window before drawing."""
    if len(points) < 2 or any(len(point) != 2 for point in points):
        raise ValueError("points must contain at least two [x, y] pairs")
    payload = _design_target(library, cell, view, current, open_window=open_window)
    payload.update({"wires": [{"points": points, "label": label.strip()}], "save": True})
    return bridge.call("edit_design", payload, timeout=45.0)


@mcp.tool()
def ads_bridge_set_instance_parameters(
    instance: str,
    parameters: dict[str, Any],
    library: str = "",
    cell: str = "",
    view: str = "schematic",
    current: bool = True,
    open_window: bool = False,
) -> dict[str, Any]:
    """Set one or more parameters on a placed component or simulation controller."""
    if not instance.strip() or not parameters:
        raise ValueError("instance and parameters must be non-empty")
    payload = _design_target(library, cell, view, current, open_window=open_window)
    payload.update({"parameter_updates": [{"instance": instance.strip(), "parameters": parameters}], "save": True})
    return bridge.call("edit_design", payload, timeout=45.0)


@mcp.tool()
def ads_bridge_add_simulation_controller(
    controller: str,
    origin: list[float],
    name: str = "",
    parameters: dict[str, Any] | None = None,
    library: str = "",
    cell: str = "",
    view: str = "schematic",
    current: bool = True,
    open_window: bool = False,
) -> dict[str, Any]:
    """Add a simulation controller, optionally opening the named schematic before drawing."""
    if len(origin) != 2:
        raise ValueError("origin must contain exactly [x, y]")
    payload = _design_target(library, cell, view, current, open_window=open_window)
    payload.update(
        {
            "controller": validate_ads_name(controller, field="controller"),
            "origin": origin,
            "name": name.strip(),
            "parameters": parameters or {},
            "save": True,
        }
    )
    return bridge.call("add_simulation_controller", payload, timeout=45.0)


@mcp.tool()
def ads_bridge_list_windows() -> dict[str, Any]:
    """List ADS top-level windows and dialogs visible to the Addon."""
    return bridge.call("ui_list_windows", timeout=20.0)


@mcp.tool()
def ads_bridge_list_ui_actions(query: str = "", limit: int = 500) -> dict[str, Any]:
    """List ADS menu and toolbar actions, optionally filtered by text or object name."""
    return bridge.call(
        "ui_list_actions",
        {"query": query, "limit": bounded_int(limit, minimum=1, maximum=2000, name="limit")},
        timeout=30.0,
    )


@mcp.tool()
def ads_bridge_trigger_ui_action(query: str, confirm: bool = False, match: str = "exact", allow_first: bool = False) -> dict[str, Any]:
    """Trigger one ADS menu/toolbar action after explicit confirmation; ambiguous matches are rejected by default."""
    return bridge.call(
        "ui_trigger_action",
        {"query": query, "confirm": confirm, "match": match, "allow_first": allow_first},
        timeout=30.0,
    )


@mcp.tool()
def ads_bridge_click_button(query: str, confirm: bool = False) -> dict[str, Any]:
    """Click one uniquely matched visible ADS dialog button after explicit confirmation."""
    return bridge.call("ui_click_button", {"query": query, "confirm": confirm}, timeout=30.0)


@mcp.tool()
def ads_bridge_manage_window(query: str, operation: str = "activate", confirm: bool = False) -> dict[str, Any]:
    """Activate, show, hide, or close one uniquely named ADS window; hide/close require explicit confirmation."""
    return bridge.call(
        "ui_manage_window",
        {"query": query, "operation": operation, "confirm": confirm},
        timeout=30.0,
    )


@mcp.tool()
def ads_bridge_generate_layout(confirm: bool = False, action_text: str = "") -> dict[str, Any]:
    """Trigger ADS Generate/Update Layout in the active schematic window after explicit confirmation."""
    return bridge.call("generate_layout", {"confirm": confirm, "action_text": action_text}, timeout=60.0)


@mcp.tool()
def ads_bridge_run_em_simulation(engine: str, confirm: bool = False, action_text: str = "") -> dict[str, Any]:
    """Trigger Momentum, RFPro, or FEM for the active configured design/view; this reports action launch, not solve completion."""
    return bridge.call(
        "run_em",
        {"engine": engine, "confirm": confirm, "action_text": action_text},
        timeout=60.0,
    )


@mcp.tool()
def ads_bridge_data_display_info(file_path: str = "") -> dict[str, Any]:
    """Open an optional workspace-bounded Data Display file and list open DDS files, pages, and windows."""
    payload: dict[str, Any] = {}
    if file_path:
        payload["file_path"] = str(within(file_path, settings.ensure_workspace(), must_exist=True))
    return bridge.call("dds_info", payload, timeout=60.0)


@mcp.tool()
def ads_bridge_data_display_save(file_path: str) -> dict[str, Any]:
    """Save one workspace-bounded ADS Data Display file through the live DDS application."""
    path = within(file_path, settings.ensure_workspace(), must_exist=True)
    return bridge.call("dds_save", {"file_path": str(path)}, timeout=60.0)


@mcp.tool()
def ads_bridge_data_display_export_image(file_path: str, output_path: str, page: str = "") -> dict[str, Any]:
    """Render one Data Display page and export the live DDS window as a workspace-bounded PNG image."""
    source = within(file_path, settings.ensure_workspace(), must_exist=True)
    output = within(output_path, settings.workspace_root)
    if output.suffix.lower() != ".png":
        raise ValueError("output_path must end with .png")
    return bridge.call(
        "dds_export_image",
        {"file_path": str(source), "output_path": str(output), "page": page.strip()},
        timeout=90.0,
    )


@mcp.resource("ads://environment")
def environment_resource() -> str:
    return json.dumps(detect_environment(settings), ensure_ascii=False, indent=2)


@mcp.resource("ads://agent-instructions")
def instructions_resource() -> str:
    return INSTRUCTIONS


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
