# EasyEDA Pro / JLCEDA Pro MCP

Independent Python stdio MCP package. **Read-only by default; V1 controlled writes
are explicit opt-in.** No Node dependency, third-party `easyeda` CLI, GUI fallback,
automatic extension installation or client configuration changes.

[中文](README.zh-CN.md) · [Architecture](ARCHITECTURE.md) ·
[Measured compatibility](docs/compatibility.md) · [Tools](docs/tool-inventory.md) ·
[Validation evidence](docs/validation.md)

## Verified scope

- 21 typed tools, two resources, strict session/document/epoch binding.
- Windows **JLCEDA 4.1.128.eafc08c8**: real official CLI and child MCP mapping,
  schematic Source reads, true pin geometry, official `eda.sch_Netlist`, native
  schematic DRC, library search/read, **native PCB reads** (components, pads,
  layers, board outline, copper summary, bounded local spatial pad neighborhood
  window via `easyeda_inspect_pcb_pad_neighborhood`, detailed `eda.pcb_Drc.checkDetailed`
  + Baseline Delta, and cross-document schematic-to-PCB netlist parity), and
  two-project isolation. Unknown native builds/profiles fail closed. V3 never
  launches; version alone never enables a write.
- Local folder projects: real `.eprj3` JSON **manifest file inside a directory**,
  streamed `.esch2/.epcb2/.epan2/.ecfg` header/object records, DOCHEAD scopes,
  deletion atoms, keyed PAD_NET identities, schematic units and semantic diff.
  Historical fixture arrays remain supported; uncertified positional layouts and
  other vendor records remain **opaque**, not guessed. Coverage is incomplete.
- **Six live-certified controlled-write actions** (all requiring
  `EASYEDA_MCP_MODE=controlled_write`, read-only preview, strict boolean
  `confirm=true`, and `save_and_verify` with disk/readiness barriers, protected
  reload, uncached model/netlist/parity, and whole-project atom checks — plus
  full editor-session close/reopen verification):
  - Schematic: `set_component_properties` (bounded business properties on
    single-part components), `move_component` (disconnected single-part schematic
    components), `place_component` (in-session library-verified single-part
    electrical components with provenance-bound library import verification),
    and `connect_pins` (same-page real-pin orthogonal wires / net-label stubs
    verified by official `eda.sch_Netlist`).
  - PCB:
    - `move_pcb_component`: unlocked, unconnected PCB component move/rotation/
      Top↔Bottom layer flip with exact `mil`/`mm` Decimal conversion, board
      outline containment guard, pad transform prediction, and whole-project
      `.epcb2` atom verification.
    - `sync_schematic_to_pcb`: headless schematic-to-PCB import via official
      `eda.pcb_Document.importChanges(schematicUuid, true)` (verified popup-free
      on 4.1.128), previewing exact schematic-vs-PCB parity diff, preserving
      existing matched component poses & copper/outline primitives, and verifying
      full post-sync parity & fresh disk `.epcb2` `COMPONENT`/`ATTR`/`PAD_NET`
      atoms.
- **Fabrication package export & independent verification closed loop**
  (`easyeda_build_fabrication_package`, `effect="artifact_write"`): runs safely
  in `read_only` mode without modifying source project files (full-project
  SHA-256 verified identical before/after). Exports headless Gerber + Excellon
  drill zip, UTF-16LE TSV BOM, UTF-16LE TSV Pick-and-Place (CPL), and optional
  3D STEP into sandboxed `EASYEDA_MCP_ARTIFACT_ROOT` (never the source project),
  gates `verified` release on clean native PCB DRC + schematic-PCB parity +
  saved disk sync, validates every artifact independently in Python with
  Zip-Slip/Zip-Bomb guards, and atomically publishes a per-file SHA-256
  `manifest.json` (`verified` vs strictly isolated `diagnostic_only`).
- Connected-component movement (schematic or PCB with attached copper), locked
  PCB movement, multi-part/cross-page wiring, multi-part placement, PCB copper
  routing/pour, native panel reads/writes, Gateway, and automated ordering/upload
  remain **UNSUPPORTED_CAPABILITY**. See measured limitations, not blanket claims.

Only official `eda.sch_Netlist` establishes actual pin connectivity. Offline
labels/geometry are never proof of connectivity, NC, ERC/DRC or manufacturability.
Baseline Delta review distinguishes historical, introduced and resolved findings;
unavailable or truncated checks cannot produce a passing Delta.

## Install (Python >=3.11)

From `MCP/EasyEDA`:

```powershell
uv venv --python 3.11
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
$env:EASYEDA_MCP_WORKSPACE = "C:/explicitly/allowed/workspace"
$env:EASYEDA_MCP_MODE = "read_only"
.venv/Scripts/easyeda-agent-mcp
```

Alternatively use `python -m venv` and pip. The locked install is
`uv sync --extra dev --frozen`. On Unix use `.venv/bin/python` and the equivalent
console entrypoint; **native Unix hosts are not live-certified**. Do not install
into the KiCad/ADS environments. Manually merge the
[client example](examples/codex_config.example.toml); `.env.example` is not loaded
or edited automatically. The workspace must exist; there is no home-folder default.

## Read workflow

1. Detect environment/capabilities. Discovery is passive and never opens a project.
2. Offline: `easyeda_list_sessions(project="board.eprj3", transport="offline")`.
   A manifest path or a directory containing one manifest is also accepted.
3. Native: explicitly set `EASYEDA_MCP_NATIVE_MCP=1`, choose `transport="native"`,
   enumerate sessions/documents already open in the desktop. Native startup can
   precede project readiness; an unavailable project is not an empty design.
4. Bind exact session/document IDs. Bind never activates an editor page. Native
   reads refuse a page/project mismatch instead of silently switching the editor.
5. Inspect with `binding_id`; review with explicit page/component/pin/unit/net
   expectations. An empty net string represents the vendor's unassigned net, not
   a guessed No-Connect. Optional `baseline` enables scoped Delta review.
6. Saved-file comparisons are always `authoritative=false`. Native schematic
   reads are scoped to page components/pins and the official project netlist,
   not a complete drawing-primitive schema or certified PCB inspection.

## Controlled writes

Only opt in when edits are intended:

```powershell
$env:EASYEDA_MCP_MODE = "controlled_write"
$env:EASYEDA_MCP_NATIVE_MCP = "1"
```

`confirm=true` may modify the **current project directly**; neither an external
approval service nor a disposable-copy-only policy is required. It never bypasses
these checks:

1. `easyeda_preview_change(binding_id, operation)` returns `preview_id`,
   `target_digest`, `base_revision`, `operations_hash`, bound epoch and expiry.
   Preview performs no source write. Example operations:
   - `{"action":"set_component_properties","component_id":"<real primitive ID>","properties":{"Value":"12k"}}`
   - `{"action":"move_component","component_id":"<real disconnected ID>","x":310,"y":110}` (native **0.01-inch** units)
   - `{"action":"place_component","library_uuid":"<searched lib>","device_uuid":"<searched dev>","x":440,"y":220,"rotation":90,"designator":"SW1","properties":{"Value":"LIVE_SW"}}`
   - `{"action":"connect_pins","from_pin":{"component_id":"<c1>","pin":"2"},"to_pin":{"component_id":"<c2>","pin":"1"},"net":"NET_LINK","strategy":"auto"}`
   - `{"action":"move_pcb_component","component_id":"<unlocked unconnected PCB id>","x":25.4,"y":25.4,"unit":"mm","rotation":90,"layer":"bottom"}`
   - `{"action":"sync_schematic_to_pcb"}` (requires fresh authoritative `easyeda_query_schematic_nets` read for the project)
2. `easyeda_apply_change` requires the same binding, preview/digest/revision and
   **strict boolean** `confirm=true`. It rechecks live and complete saved-file
   revisions, serializes writers by project/document and rejects expired,
   consumed, tampered, changed-page or changed-epoch previews before writing.
3. `easyeda_save_and_verify` takes the same request fields and confirmation. Apply
   success is **not saved success**. Both official barriers, reload, uncached
   Source/netlist and every saved atom (including opaque atoms) must match the
   plan. Checks still report separately; persistence never implies DRC passed.
4. Timeout/disconnect yields **OUTCOME_UNKNOWN**, never automatic retry, and a
   server-wide write fence (including queued other documents and save). Failed
   persistence remains **PERSISTENCE_UNVERIFIED**; other edits in that project
   cannot overlap an unsettled full-project baseline.
   These fences are process-local: do not restart a server merely to bypass one;
   inspect the actual project and establish a fresh intentional baseline first.

Properties are whole-table Source writes: reserved library/identity fields cannot
be edited; preview discloses inherited values that will be materialized on the
target. Unrelated atoms/objects must not change. V1 requires a workspace-contained
local folder project; cloud persistence is not certified. Same-user GUI/external
writers must be quiescent: the vendor supplies no revision-CAS transaction.

## Diagnostics and tests

```powershell
.venv/Scripts/python probe_environment.py
.venv/Scripts/python -m pytest -q
.venv/Scripts/python stdio_smoke.py
# Explicit live write integration, only temporary fixture copies:
$env:EASYEDA_MCP_LIVE_TEST = "1"
$env:EASYEDA_MCP_MODE = "controlled_write"
.venv/Scripts/python -m pytest tests/test_live_workflow.py -q -s
```

The passive probe only runs bounded help/search/targeted docs, never MCP or a
project. `--mcp stdio` is a separate opt-in connection. Only package-owned fixed
Source templates execute internally: **no upstream tool name, JS/eval, shell or
argv is accepted from the agent**. Path checks reject traversal, UNC, alternate
streams and links/reparse points. This is an API boundary, not an OS sandbox
against an attacker controlling the same account.

[Original progressive workflow Skill](skills/easyeda-project-workflow/SKILL.md).
No push, PR, remote operation or KiCad/ADS dependency change is part of this work.
