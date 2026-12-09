# KiCad MCP

[简体中文](README.zh-CN.md)

A local MCP server for step-by-step editing in KiCad, saved project review, and fabrication exports.

## Install and connect

Install KiCad 10 and Python 3.11 or later. Run these commands from this directory. The `ipc` extra enables live PCB tools.

~~~powershell
uv venv --python 3.13
uv pip install --python .\.venv\Scripts\python.exe -e '.[ipc]'
~~~

Add this entry to your Codex configuration and adjust the paths.

~~~toml
[mcp_servers.kicad_native]
command = 'E:\Code\EDA-Agent-Hub\MCP\KiCad\.venv\Scripts\kicad-agent-mcp.exe'

[mcp_servers.kicad_native.env]
KICAD_MCP_WORKSPACE = 'E:\Designs'
KICAD_MCP_CLI = 'C:\Program Files\KiCad\10.0\bin\kicad-cli.exe'
~~~

Restart the MCP client after updating the configuration. When calling live tools (or `connect_live_editor` directly), the server first probes running KiCad IPC sessions: if the target document is already open, it attaches directly; if KiCad is not running, or is running without the target document open (such as only the Project Manager or another project), it automatically ensures `api.enable_server` is `true` in the matching version's `kicad_common.json`, launches the matching local editor (`pcbnew` or `eeschema`) on the target file, and waits until IPC is ready (using an isolated temporary socket directory when another KiCad instance already holds the default socket). Optional environment variables:

- `KICAD_MCP_AUTO_LAUNCH`: Defaults to `true`; set to `false` to disable automatic launch.
- `KICAD_MCP_LAUNCH_TIMEOUT`: Defaults to `30` seconds to wait for a newly launched editor's IPC readiness.
- `KICAD_MCP_PCB_EDITOR` / `KICAD_MCP_SCH_EDITOR`: Optional explicit overrides for `pcbnew` / `eeschema` paths (derived from `KICAD_MCP_CLI` by default).
- `KICAD_MCP_PCB_SOCKET` / `KICAD_MCP_SCH_SOCKET` / `KICAD_API_SOCKET`: Pin a specific IPC endpoint; pinned sockets do not trigger GUI auto-launch. Every live tool verifies the open document path against the requested project.

## Draw in the editor

PCB live tools use KiCad 10 or newer. For schematic tools, use a KiCad 11 development build with schematic IPC and the matching official development bindings. Set up a separate environment for the development SDK.

~~~powershell
uv venv .venv-live --python 3.13
uv pip install --python .\.venv-live\Scripts\python.exe -e .
uv pip install --python .\.venv-live\Scripts\python.exe 'kicad-python @ git+https://gitlab.com/kicad/code/kicad-python.git@224f78a1db4e5ba2dfbd3b1ff52b4e2cad145733'
~~~

Use that environment's `kicad-agent-mcp.exe` and the corresponding `KICAD_MCP_CLI`. For separate schematic and PCB editor sessions, use `KICAD_MCP_SCH_SOCKET` and `KICAD_MCP_PCB_SOCKET` to bind the respective endpoints.

The desktop test used KiCad `10.99.0-7244-g261e1b10f3` and the official `kicad-python 0.10.0.dev0` checkout installed in `.venv-live`. The local development build is extracted under `.runtime/ki-7244`. A lite build can use the already installed symbol and footprint libraries.

1. Open the target schematic and place symbols one at a time on its root sheet with `place_live_schematic_symbol`. Set value or footprint with `set_live_schematic_fields`. Supply a reference to `inspect_live_schematic` for pin positions and use `add_live_schematic_wires` to draw electrical segments. Pass millimetre coordinates as decimal strings, for example `{"x_mm":"63.5","y_mm":"50.8"}`.
2. Save the schematic and use **Update PCB from Schematic (F8)** in KiCad. Move the resulting footprints with `move_live_footprint`, and use `inspect_live_pcb_pads` to read absolute pad coordinates and net names.
3. Call `add_live_pcb_tracks` on an existing board net with the copper layer, width, and explicit path points. Pass two points to show a single segment at a time. Run native DRC after routing.

Each edit is one KiCad undo step. For a live walkthrough, call one edit at a time and let each result appear before the next call. Save explicitly in KiCad or with `save_live_document` before running checks against the saved files.

## Use

1. Call `get_kicad_environment` and `inspect_project` with an existing `.kicad_pro` in the workspace, such as `Demo/Demo.kicad_pro`.
2. Use `query_schematic_nets` for an exact net name or component reference. Use `check_design` for native ERC, DRC, or DRC with schematic parity on saved files.
3. Use `inspect_live_board` and `select_live_footprint` to read positions or select a footprint in the matching editor. Live positions can include unsaved edits.
4. Call `preview_project_change` with one change. Examples are `{"operation":"move_footprint","uuid":"…","x_mm":"32.5","y_mm":"24"}` and `{"operation":"set_symbol_value","uuid":"…","value":"4.7k"}`.
5. Pass the same change, `source_revision`, and `preview_id` to `stage_project_change`. Open the returned `candidate_project` for review. Native JSON reports are saved alongside the candidate, with separate statuses for findings and check execution errors.

Staging supports single-sheet projects using the standard library tables. A footprint translation changes the X/Y position. Existing trace geometry stays at its original coordinates and may need rerouting. The schematic operation changes a single symbol's Value field. Use KiCad for schematic-to-PCB synchronization, routing, and release review.

## Review a design

- Use `review_saved_design` for native ERC and, in project scope, PCB DRC with schematic parity. Provide exact `pin_expectations` such as `[{"reference":"R1","pin":"1","expected_net":"/SIGNAL"}]`. The response includes observed nets, the saved input revision, and separate check and finding statuses.
- Use `compare_schematic_connectivity` to locate added, removed, and changed pin memberships between two saved projects. Follow `next_offset` for more results. Schematic membership comes from the netlist. Board continuity is checked by native DRC.
- The bundled [KiCad project review skill](skills/kicad-project-review/SKILL.md) describes how to use these tools. [Upstream ideas and license records](docs/upstream-integration.md)

## Prepare fabrication files

1. Save the schematic and PCB. Call `audit_bom` with the project path to review missing values, footprints, datasheets, manufacturing part numbers, and manufacturer names. The tool also flags different values or footprints assigned to the same manufacturer and part number. It uses KiCad's default variant and excludes DNP and BOM-excluded symbols. The default symbol properties are `Manufacturer` and `MPN`. Set `manufacturer_field` and `mpn_field` for projects that use other names.
2. Call `build_fabrication_package` with the project path. To build the version already reviewed, also pass the `source_revision` returned by `review_saved_design` with project scope. Active ERC or DRC errors and critical schematic-to-PCB discrepancies block the build. Other findings and exclusions remain in the native reports.
3. Retrieve the returned ZIP from the `kicad-fabrication-*` directory next to the project. It contains Gerbers for enabled copper layers, the board outline and enabled mask, paste and silkscreen layers, separate Excellon PTH/NPTH files, a millimetre placement CSV for both sides, the BOM and its audit, and KiCad's JSON reports. The manifest records the saved project revision, KiCad version and each artifact's SHA-256.

The ZIP is for local handoff. Review the BOM findings and confirm the board house and assembly requirements before ordering.

## Verify

~~~powershell
$env:KICAD_MCP_TEST_CLI = 'C:\Program Files\KiCad\10.0\bin\kicad-cli.exe'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
~~~

The native test opens a fresh stdio MCP session and runs KiCad against a temporary test project. The file-edit and workspace tests also run without KiCad.

`tests/test_live_workflow.py` runs against the native IPC server. Set `KICAD_MCP_IPC_TEST_CLI` for the headless PCB case and `KICAD_MCP_IPC_TEST_SCHEMATIC=1` to enable the schematic case with the development SDK. Set `KICAD_MCP_GUI_TEST_CLI` to run the live GUI auto-launch, reuse, and multi-project test cases. Use `KICAD_MCP_IPC_DEVICE_LIBRARY` to point a lite build to an existing `Device.kicad_sym` file.

## Implementation sources

This server was implemented independently using the public KiCad file formats and official APIs. It calls a separately installed `kicad-cli` and uses the official MIT-licensed `kicad-python` binding for IPC.

- [KiCad IPC developer documentation](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/)
- [KiCad 10 CLI](https://docs.kicad.org/10.0/en/cli/cli.html)
- [KiCad file formats](https://dev-docs.kicad.org/en/file-formats/)
- [kicad-python 0.7.1 package metadata](https://pypi.org/project/kicad-python/0.7.1/)
- [Official MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk)
