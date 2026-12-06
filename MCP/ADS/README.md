# Keysight ADS MCP

An MCP server for safe, reproducible automation of Keysight Advanced Design System. Version 0.5 combines four execution paths:

- MCP Python SDK 2.x over stdio for Codex tool discovery and calls.
- Keysight EDA Toolbox plus `hpeesofsim` for headless circuit simulation and dataset access.
- A localhost ADS Python Addon bridge for editing schematics/layouts, controlling ADS/DDS UI, and managing the live workspace.
- An ADS xxPro/EMPro worker for asynchronous execution of configured Momentum or FEM analyses and Touchstone/ADS Dataset export.

The server does not expose arbitrary Python, AEL, shell, or unrestricted filesystem execution.

## Verified target

The implementation was developed against Advanced Design System 2026 Update 1 on Windows. ADS 2026 uses its bundled Python 3.13 runtime for EDA Toolbox workers; the MCP server runs in its own Python environment.

## Install

```powershell
Set-Location 'C:\path\to\EDA-Agent-Hub\MCP\ADS'
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

Set `ADS_INSTALL_ROOT` if registry detection does not find ADS:

```powershell
$env:ADS_INSTALL_ROOT = 'G:\Program Files\Keysight\ADS2026_Update1'
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe .\probe_environment.py
```

## Register in Codex

The helper creates `.runtime\bridge_config.json` with a random token and registers the stdio server:

```powershell
.\register_codex_mcp.ps1 -InstallRoot 'G:\Program Files\Keysight\ADS2026_Update1'
```

`.runtime` is ignored by Git. The MCP server and ADS Addon read the same host, port, token, and workspace root from this file. A manual TOML example is available in `examples\codex_config.example.toml`.

Restart Codex after changing MCP registration.

## Install the live ADS Addon

1. With ADS closed, run `& '<ADS install>\tools\python\python.exe' .\ads_addon\install_addon.py`, then start ADS; or run the same script from the ADS Python Console while ADS is open.
2. Call `ads_bridge_ping` from Codex.

Inside ADS, the installer uses the official `keysight.ads.de.app.Addon` API. Offline, it updates only the named entry in the user `eesof_addons.xml` registry, preserving all other entries. The bridge listens only on loopback, uses the shared random token, and dispatches ADS database calls on the ADS/Qt main thread. Run `ads_addon\uninstall_addon.py` inside or outside ADS to remove it.

## Minimal real simulation

From Codex, call the tools in this order:

1. `ads_detect_environment`
2. `ads_create_voltage_divider_example`
3. `ads_submit_circuit_simulation` with the returned netlist and dataset name
4. Poll `ads_get_job_status`
5. Inspect `ads_tail_job_log` and `ads_list_job_artifacts`
6. Call `ads_dataset_info` and `ads_read_dataset_trace` for the generated `.ds` file

The voltage-divider netlist comes from the EDA Toolbox documentation shipped with ADS. Do not treat a completed process as proof of an RF design target; inspect the requested variables and metrics.

## Tool groups

| Group | Tools |
|---|---|
| Environment | `ads_detect_environment`, `ads_detect_em_runtime` |
| Workspace files | `ads_generate_netlist`, `ads_archive_workspace`, `ads_unarchive_workspace` |
| Circuit jobs | `ads_submit_circuit_simulation`, `ads_get_job_status`, `ads_list_jobs`, `ads_tail_job_log`, `ads_cancel_job`, `ads_list_job_artifacts` |
| Results and acceptance | `ads_dataset_info`, `ads_read_dataset_trace`, `ads_evaluate_rf_metrics` |
| Sweep and optimization | `ads_sweep_netlist_parameters`, `ads_optimize_netlist_parameters` |
| Live workspace | `ads_bridge_ping`, `ads_bridge_session_info`, `ads_bridge_workspace_info`, `ads_bridge_list_cells`, `ads_bridge_create_workspace`, `ads_bridge_open_workspace`, `ads_bridge_close_workspace` |
| Schematic/layout | `ads_bridge_design_info`, `ads_bridge_validate_design`, `ads_bridge_open_design_window`, `ads_bridge_create_design`, `ads_bridge_edit_schematic`, `ads_bridge_place_component`, `ads_bridge_add_wire`, `ads_bridge_set_instance_parameters`, `ads_bridge_add_simulation_controller`, `ads_bridge_generate_layout` |
| ADS UI | `ads_bridge_list_windows`, `ads_bridge_manage_window`, `ads_bridge_list_ui_actions`, `ads_bridge_trigger_ui_action`, `ads_bridge_click_button` |
| EM jobs | `ads_submit_em_simulation`, `ads_get_em_job_status`, `ads_list_em_jobs`, `ads_tail_em_job_log`, `ads_cancel_em_job`, `ads_list_em_job_artifacts`, `ads_get_em_result`, `ads_read_em_sparameter` |
| EM UI trigger | `ads_bridge_run_em_simulation` (Momentum, RFPro, FEM) |
| Data Display | `ads_bridge_data_display_info`, `ads_bridge_data_display_save`, `ads_bridge_data_display_export_image` |
| Demo | `ads_create_voltage_divider_example` |

## Batch schematic editing

`ads_bridge_edit_schematic` accepts `components`, `wires`, `parameter_updates`, and `delete_instances` in one ADS-main-thread operation. Target the active schematic or an explicit `library/cell/view`. Component masters use `{library, cell, view}` and positions use ADS user-unit `[x, y]` coordinates. Wires accept explicit `points` or pin endpoints using `{from: {instance, pin/pin_index}, to: {...}, via: [...]}`.

Call `ads_bridge_open_design_window(library, cell, view)` to open and activate an existing ADS Library:Cell:View. To make drawing visible automatically, pass `open_window=true` plus the named `library`, `cell`, and `view` to `ads_bridge_edit_schematic`, `ads_bridge_place_component`, `ads_bridge_add_wire`, `ads_bridge_set_instance_parameters`, or `ads_bridge_add_simulation_controller`. The Addon opens the design through the ADS application API on the Qt main thread, then edits that same visible design context.

Sweeps and grid optimization replace `{{parameter}}` tokens in a netlist template. Every case is isolated and the best completed case can be selected from a dataset block/variable using `first`, `last`, `min`, `max`, or `mean` reduction.

## RF acceptance and design checks

`ads_evaluate_rf_metrics` performs a bounded evaluation over a selected frequency range in an ADS `.ds` dataset. Single-variable metrics include `magnitude`, `db`/`gain_db`, `phase_deg`, `real`, `imag`, `vswr`, `return_loss_db`, `insertion_loss_db`, and `group_delay_ns`. Four-trace S-parameter maps support `stability_k` and `stability_mu`. Goals accept `<`, `<=`, `>`, `>=`, `between`, or `outside`; by default every point in the band must pass, while `scope=reduced` checks a `first`, `last`, `min`, `max`, or `mean` summary.

```json
{
  "dataset_path": "jobs/example/amplifier.ds",
  "block": "SP1.SP",
  "metrics": [
    {
      "name": "S11_spec",
      "kind": "db",
      "variable": "S[1,1]",
      "frequency_min": 2400000000,
      "frequency_max": 2500000000,
      "reduction": "max",
      "goal": {"operator": "<=", "target": -10, "scope": "all"}
    }
  ]
}
```

`ads_bridge_validate_design` is read-only. Its `rules` can require a schematic/layout, minimum instance count, inspectable nets, ground, simulation controller, named instances, and non-empty parameters. It returns stable issue codes, context, and Pass/Fail, but does not replace electrical-connectivity, convergence, or RF-goal verification.

## Asynchronous EM solve loop

`ads_submit_em_simulation` uses the xxPro/EMPro Python APIs shipped with ADS 2026 to load an explicit `workspace/library/cell/view`, select an existing analysis, and run it in an isolated process. It does not rewrite substrate, ports, mesh, or sweep settings; `engine` declares the expected configured analysis type, and the worker checks the actual simulator before solving. Submission launches an external solver and can consume a license, so `confirm=true` is required.

Recommended sequence:

1. Call `ads_detect_em_runtime` for a read-only xxPro/EMPro runtime check.
2. Call `ads_submit_em_simulation(..., engine="momentum"|"fem", confirm=true)`.
3. Poll `ads_get_em_job_status`; inspect logs or cancel when needed.
4. Call `ads_get_em_result` only after the job is `COMPLETED`.
5. Read `S[row,column]` with `ads_read_em_sparameter`, then evaluate bandwidth, return loss, insertion loss, or other engineering goals.

`COMPLETED` requires a successful worker exit, readable `CircuitResults`, and a successfully exported Touchstone file. The bounded reader supports Touchstone 1.x S-parameters in RI, MA, or DB form; Touchstone 2.x is not yet parsed. Process completion is still not proof that the design meets its specification.

## Safety and current limits

- All project, netlist, dataset, archive, and result paths must remain under `ADS_MCP_WORKSPACE`.
- Live writes require a non-empty token. Closing or force-replacing the active workspace requires the confirmation phrase `CLOSE_CURRENT_WORKSPACE`.
- Long circuit and EM simulations run as isolated jobs with bounded logs, artifacts, status, and cancellation.
- Dataset reads are point-limited and complex values use `{real, imag}` objects.
- RF metric evaluation is also bounded by `ADS_MCP_MAX_RESULT_POINTS`; oversized traces are rejected instead of reporting a misleading full-band pass from truncated data.
- External workers preserve `ADS_LICENSE_FILE`. Otherwise the standard local Keysight `agileesofd.lic` is detected and passed as `ADS_LICENSE_FILE`; license contents are not returned.
- Menu actions, button clicks, layout generation, and EM launch require `confirm=true`; ambiguous matches are rejected by default.
- `ads_bridge_run_em_simulation` only triggers a Momentum/RFPro/FEM UI action in the active view. The asynchronous EM job tools track a process and require exported S-parameters; neither path replaces engineering-goal acceptance.
- Data Display PNG export captures the real DDS page window, so DDS must launch and render the requested page.
- The environment tool never claims a license is available without a real solve.

## Validate

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q src tests ads_addon
.\.venv\Scripts\python.exe .\stdio_smoke.py
.\.venv\Scripts\python.exe .\live_bridge_smoke.py
& '<ADS install>\tools\python\python.exe' .\live_design_e2e.py
$env:ADS_INSTALL_ROOT = 'G:\Program Files\Keysight\ADS2026_Update1'
.\.venv\Scripts\python.exe .\circuit_e2e_smoke.py
```

`live_bridge_smoke.py` requires ADS to be running with the Addon loaded. It opens a fresh stdio MCP
session and verifies the authenticated bridge, active workspace, writable library, and its cells/views.
Set `ADS_MCP_SMOKE_LIBRARY` to select a writable library when a workspace contains more than one.

See `ARCHITECTURE.md` for protocol and trust-boundary details.
