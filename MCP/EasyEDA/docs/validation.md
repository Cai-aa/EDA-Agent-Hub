# Implementation and real-host validation

## Delivered and explicitly not claimed

Measured on **Windows JLCEDA Pro 4.1.128.eafc08c8**, executable
`G:\Program Files\lceda-pro\lceda-pro.exe`, SHA-256
`2093e35d77eab5b10e05f507fc5822de8893c30f8457a22c81793afbf068a3e5`.
The package remains independent from KiCad/ADS and read_only by default.

Delivered:

- Actual CLI doc flags, CLI vs MCP envelopes, native --mcp stdio handshake and
  three generic upstream descriptors calibrated; only fixed internal templates
  translate to the 23 typed downstream tools. No agent JS/eval/shell forwarding.
- Exact build/profile and legacy/unknown fail-closed gates; explicit native opt-in.
- Real schematic Source objects/pins, library search/device association/geometry,
  official JLCEDA netlist pinInfoMap, detailed schematic DRC, **native PCB reads**
  (components, real pads with `getConnectedPrimitives(false)`, active layers,
  layer-11 board outlines, copper lines/arcs/vias/pours/poured, paginated native
  ratlines via `eda.pcb_Document.getRatlines`, bounded local spatial pad
  neighborhood window `easyeda_inspect_pcb_pad_neighborhood`, open-connection
  diagnostics + DRC cross-check `easyeda_inspect_pcb_open_connections`, immutable
  session routing history `easyeda_get_pcb_routing_history`, detailed PCB DRC
  `eda.pcb_Drc.checkDetailed` with fail-closed `INCOMPLETE_RESULT`/truncation
  handling, cross-document schematic-to-PCB netlist parity), two-project
  isolation and baseline Delta coverage. Pure reads require official readiness
  barriers and leave project disk hashes unchanged; missing/truncated evidence
  cannot be passed.
- Real native `.eprj3` manifest/directory layout and header/object record grammar,
  DOCHEAD IDs/domains, nullable attributes, tombstones, EOF delimiter variant,
  schematic units/LINE geometry and keyed PAD_NET mapping. New sanitized native
  fixture includes a connected schematic, PCB footprint and panel.
- Current-project preview/confirm policy and **ten live-certified actions**
  on the measured 4.1.128 profile:
  - Schematic (4): `set_component_properties`, `move_component`, `place_component`,
    `connect_pins` — all four live-certified with whole-project `.esch2` atom
    and official `SCH_Netlist` verification.
  - PCB layout & sync (2):
    - `move_pcb_component`: unlocked, unconnected PCB component move/rotation/
      Top↔Bottom flip with exact `Decimal("0.0254")` `mil`/`mm` conversion, closed
      board-outline containment guard, measured PCB pad transform verification, and
      whole-project `.epcb2` atom checks (`COMPONENT`/`ATTR`/`DOCHEAD` only).
    - `sync_schematic_to_pcb`: headless popup-free `eda.pcb_Document.importChanges(schematicUuid, true)`
      gated by fresh disk-hash-verified authoritative `eda.sch_Netlist`, previewing
      exact schematic-vs-PCB parity diff, preserving matched component poses and
      copper/outline primitives, and verifying full post-sync parity + `.epcb2`
      `COMPONENT`/`ATTR`/`PAD_NET` and imported library scopes.
  - PCB controlled routing, copper pour & transactional rollback (4):
    - `route_pcb_net`: 100% independent Python deterministic bounded-budget
      (`work_budget`) 2-layer orthogonal/45° A* router (`routing.py`) with
      strong-typed `advice`, closed board-outline margin & via-in-pad guards,
      via-before-line native creation order (empirically measured on 4.1.128 so
      JLCEDA binds line-to-via connectivity immediately), native
      `eda.pcb_Drc.checkDetailed` baseline Delta `verify_mode="refuse"` instant
      rollback, `commit=false` dry-run, structured `stuck_report`, and fresh
      `.epcb2` `LINE`/`VIA` whole-project atom verification.
    - `pour_pcb_copper`: headless popup-free `eda.pcb_PrimitivePour.create` +
      `eda.pcb_PrimitivePour.rebuildCopperRegionsByLayer` (Top/Bottom layers,
      inward-inset closed board outline or explicit `polygon_mm`) with DRC Delta
      refuse/rollback, `commit=false` dry-run, and `.epcb2` `POUR`/`POURED` atom
      verification.
    - `rip_pcb_net` & `rollback_routing_state`: append-only immutable session
      `RoutingHistory` (`rt-0000`..`rt-NNNN`) strictly deleting/restoring ONLY
      session-tracked copper and refusing any deletion/modification of
      pre-existing or locked board copper.
  All ten actions enforce immutable hashes/target/revision/epoch/expiry,
  same-document locks plus global write admission, project-wide unsettled-edit
  protection, a server-wide uncertain-outcome fence, consumed previews, explicit
  save/disk+readiness barriers/protected tab reload/uncached model and whole-
  project atom verification, plus full editor-session close/reopen verification.
- **Fabrication package export & independent verification closed loop**
  (`easyeda_build_fabrication_package`, `effect="artifact_write"`):
  - Runs in `read_only` or `controlled_write` mode against a bound native 4.1.128
    PCB without mutating the source project (full-project SHA-256 disk manifest
    verified identical before and after export).
  - Enforces sandboxed output strictly inside `EASYEDA_MCP_ARTIFACT_ROOT` (or a
    safe workspace artifact subdir; never overlapping the source project), checks
    `getPersistState` quiescence + live-vs-disk `.epcb2` sync (`UNSAVED_CHANGES`),
    and gates `verified` publishing on clean native PCB DRC (`status="passed"`,
    `complete=true`) + matched schematic-to-PCB parity (with strictly isolated
    `diagnostic_only` fallback via `allow_diagnostic_on_check_failure=true`).
  - Exports real Gerber/Excellon drill zip (`getGerberFile`), UTF-16LE TSV BOM
    (`getBomFile`), UTF-16LE TSV Pick-and-Place CPL (`getPickAndPlaceFile`), and
    optional 3D STEP (`get3DFile`) via `sys_FileSystem.saveFileToFileSystem` into
    a private staging directory; extracts with Zip-Slip & Zip-Bomb limits; runs
    independent Python RS-274X Gerber, Excellon drill, BOM, and CPL validators;
    writes per-file SHA-256 `manifest.json` (with non-DFM/non-sign-off
    disclaimer); and atomically publishes via `os.replace`.
- **Optional V2 Gateway compatibility track (read-only diagnosis/review)**:
  - Zero-dependency local loopback Node.js >= 20 bridge (`MCP/EasyEDA/bridge/server.mjs`,
    `ws_server.mjs`, `package.json`, `package-lock.json`, `dependencies: {}`)
    strictly implementing the verified `easyeda/eext-run-api-gateway` v1.0.9
    (Apache-2.0) wire protocol on `127.0.0.1:49620–49629` with single-session
    Bearer auth, Host/Origin hardening, masked RFC 6455 frame & byte limits,
    multi-window `windowId` + `connectionEpoch` tracking, zombie cleanup, and
    clean parent stdin-EOF teardown (`--exit-on-stdin-eof`).
  - Python `transports/gateway.py` + `gateway_templates.py` supporting loopback
    URL validation (anti-SSRF), `shell=False` Node >= 20 + trusted built-in
    script validation (never `npx`), 49620–49629 discovery, audited read-only
    `eda.*` templates with JSON-serialized parameter binding (both V4 Source and
    V3.2 fallback), full schematic & PCB read-only parity + Baseline Delta review,
    zero cross-track drift, and strict `UNSUPPORTED_CAPABILITY` refusal for all
    Gateway design writes, save/reload, and fabrication package export.
  - Real local Node Bridge + simulated official `eext-run-api-gateway` WS
    protocol end-to-end (including real outer Python `stdio` MCP `ClientSession`
    spawning and cleaning up the Node Bridge subprocess) is **automated and
    verified in pytest**.
  - **Real EasyEDA V3.2+ desktop and web edition live hosts remain `unverified`**
    (never installs `.eext` or alters user EDA permissions; explicit opt-in
    `EASYEDA_MCP_GATEWAY_LIVE_TEST=1` acceptance test provided in
    `tests/test_live_gateway.py`).
- Parent MCP lifespan closes its private upstream child and any spawned Gateway
  bridge subprocess. Live setup explicitly destroys every owned editor session
  and deletes its disposable project folders.

**Do not claim connected-component movement (schematic or PCB with attached copper),
locked PCB movement, cross-page/multi-part wiring, multi-part placement, vendor
black-box autorouting (`submit_routing_job` / `pcb_Document.autoRouting`),
inner-layer/4+-layer routing, PCB pin-to-pad remapping, native panel engineering
reads/writes, Gateway design writes/save/fabrication export, live real-host
V3.2+/web Gateway certification, automated ordering/upload, full vendor format
semantics, cross-platform live certification or manufacturer DFM/human
engineering sign-off.**

## Commands and observed results

Commands run from repository root unless stated otherwise. Python tests and
installations use `MCP/EasyEDA/.venv`, never KiCad/ADS environments. Runtime:
CPython **3.13.2**, MCP **2.3.0**, Pydantic **2.14.4**, pytest **9.2.0**.

```powershell
MCP/EasyEDA/.venv/Scripts/python -m pytest MCP/EasyEDA/tests -q --tb=short
# 314 passed, 6 skipped (5 native live tests + 1 live Gateway test require explicit opt-in)

MCP/EasyEDA/.venv/Scripts/python MCP/EasyEDA/stdio_smoke.py
# stdio_ok=true tools=23 resources=2 offline_read_only=true
# source_unchanged=true writes_denied=true strict_confirm=true

MCP/EasyEDA/.venv/Scripts/python -m compileall -q MCP/EasyEDA/src
# successful

$env:PYTHONUTF8='1'
MCP/EasyEDA/.venv/Scripts/python MCP/EasyEDA/probe_environment.py
# PE 4.1.128; CLI 4.1.128.eafc08c8; help/search/doc api/doc format/mcp_help available
# passive/diagnostic run launches no MCP server or project

uv build --project MCP/EasyEDA --out-dir MCP/EasyEDA/dist
# sdist + py3-none-any wheel built successfully (verified free of node_modules/caches)

# Optional live Gateway host verification (requires manually installed official
# eext-run-api-gateway + user-enabled "Allow external interaction"):
$env:EASYEDA_MCP_GATEWAY_LIVE_TEST='1'
$env:EASYEDA_MCP_GATEWAY_SPAWN='1'
MCP/EasyEDA/.venv/Scripts/python -m pytest MCP/EasyEDA/tests/test_live_gateway.py -q -s --tb=short
Remove-Item Env:EASYEDA_MCP_GATEWAY_LIVE_TEST
Remove-Item Env:EASYEDA_MCP_GATEWAY_SPAWN

# Explicit real editor integration, including actual OUTER stdio MCP
# (SCH + PCB Sync/Move + Routing/Pour/Rollback + Fabrication):
$env:EASYEDA_MCP_LIVE_TEST='1'
$env:EASYEDA_MCP_MODE='controlled_write'
MCP/EasyEDA/.venv/Scripts/python -m pytest MCP/EasyEDA/tests/test_live_workflow.py -q -s --tb=short
Remove-Item Env:EASYEDA_MCP_LIVE_TEST
Remove-Item Env:EASYEDA_MCP_MODE
# 5 passed in 714.92s (full five-test run; see log below)

git diff --check
# clean

git diff --name-only -- MCP/KiCad MCP/ADS
# empty
```

The SDK logs the deliberate unknown-argument and string-confirmation rejections
on stderr during smoke. These are expected test outcomes, not stdout pollution.
The no-EDA suite uses a self-owned emulator of the *measured* MCP descriptor and
envelope shapes; that emulator does not evaluate Source text and is not itself
live-host evidence. The two opt-in tests provide that evidence separately.

The source distribution includes new `.eprj3` JSON manifest, `.ecfg` and fixture
provenance as well as the Python tests/docs/Skill; build/runtime/cache artifacts
are ignored and excluded. Native fixture lines are pinned to LF in .gitattributes.

## Real live evidence

Observed complete log from the five-test run:

```text
LIVE readonly_hashes_unchanged=true dual_project_binding_isolated=true official_netlist_review=true
LIVE rejected_bad_device_pin=true rejected_missing_confirm=true rejected_read_only=true rejected_other_project=true rejected_page_switch=true rejected_revision_drift=true
LIVE set_component_properties preview_apply_save_barriers_reload_fresh_verified=true
LIVE move_component preview_apply_save_barriers_reload_fresh_verified=true
LIVE place_component preview_apply_save_barriers_reload_fresh_verified=true
LIVE connect_pins wire_and_net_label_netlist_verified=true
LIVE full_session_close_reopen_verified=true untouched_beta_hashes=true
LIVE owned_sessions_destroyed=true temporary_projects_removed=true
LIVE_STDIO native_netlist_review=true six_confirmed_actions_persisted=true pcb_sync_and_move_reopen=true
LIVE_STDIO owned_sessions_destroyed=true temporary_project_removed=true
LIVE_PCB readonly_hashes_unchanged=true spatial_window=true drc_and_parity=true
LIVE_PCB sync_schematic_to_pcb_verified=true drc_delta_netlist_error_resolved=true
LIVE_PCB rejected_locked_and_connected=true move_pcb_component_verified=true
LIVE_PCB full_session_close_reopen_verified=true
LIVE_PCB owned_sessions_destroyed=true temporary_project_removed=true
LIVE_FAB blocked_on_drc=true diagnostic_isolated=true source_unchanged_before_clean=true
LIVE_FAB verified_package_with_step=true gerber_drill_bom_cpl_validated=true manifest_sha256_verified=true source_unchanged=true
LIVE_FAB_STDIO outer_stdio_verified_package=true sandbox_escape_blocked=true source_unchanged=true
LIVE_FAB owned_sessions_destroyed=true temporary_project_removed=true
LIVE_ROUTE open_connections_and_readonly_hashes=true
LIVE_ROUTE stuck_report_verified=true
LIVE_ROUTE dry_run_rollback_verified=true
LIVE_ROUTE two_layer_via_route_0_drc_verified=true
LIVE_ROUTE pour_pcb_copper_rebuild_0_drc_verified=true
LIVE_ROUTE rip_rollback_preexisting_protection_verified=true
LIVE_ROUTE full_session_close_reopen_verified=true
LIVE_ROUTE_STDIO full_chain_sch_sync_move_route_pour_0drc_fab_verified=true
LIVE_ROUTE owned_sessions_destroyed=true temporary_projects_removed=true
5 passed in 714.92s
```

Test 1 runs the registered tool wrappers against real native child MCP on two
simultaneously open hidden projects. The projects intentionally share document
IDs but have distinct actual project IDs, so accidental page-ID-only routing is
exposed. It checks actual R1/R2 MCP_TEST connectivity against explicit scoped pin
expectations, actual floating-pin DRC findings, complete baseline Delta, real
Source pin geometry and library search/device/symbol readback (both existing
fixture device `C25744` and brand-new library device `C1525`). Both full project
hash manifests are **identical before/after the read-only phase**, including
library, DRC and review calls. Preview also leaves the source unchanged.

Negative cases reject unsearched/nonexistent library devices, mismatched
`library_uuid`, nonexistent pins, cross-page `connect_pins`, missing confirmation,
`read_only` mode, the other project's binding, a real switch to PCB and an older
preview after **another separately previewed/confirmed native Source property
update** changes the revision. Beta remains unchanged through all alpha writes.
Property update, disconnected R3 move, brand-new `place_component` (importing
`DEVICE` + `SYMBOL` + `FOOTPRINT` scopes into `P1.esch2`), direct orthogonal
`connect_pins` (`NET_SW_LINK`), and existing-net `net_label` stub `connect_pins`
(`MCP_TEST`) each complete `save_and_verify` including protected tab reload,
authoritative `SCH_Netlist` check, and baseline Delta DRC review (`introduced=[]`,
newly wired pins resolved from `CHECKFLOATPIN`). Final full editor-session
close/reopen rechecks all persisted values, coordinates, placed component/pins
and connected nets.

Test 2 uses a **real MCP ClientSession over the parent Python stdio server**, then
that server's real native child stdio, the editor and disk. It executes **all six**
controlled actions (`set_component_properties`, `move_component`, `place_component`
reusing project library `C25744`, `connect_pins` wiring `R3.2` to `R4.1` on
`STDIO_NET`, then switching to `PCB1` for `sync_schematic_to_pcb`, bounded local
pad neighborhood inspection via `easyeda_inspect_pcb_pad_neighborhood`, and
`move_pcb_component` moving/rotating/flipping `R4` in `mm` units to `25.4, 25.4 mm`,
`90°`, `bottom`) through public MCP schemas, applies with strict `confirm=true`,
saves/verifies, closes/reopens the entire editor session and rechecks every persisted
schematic & PCB component and pad net through public read tools.

Test 3 verifies dedicated native PCB read-only hash invariance (`inspect_project`,
`inspect_document`, `inspect_pins`, `inspect_pcb_pad_neighborhood`, `check_design`
via `pcb_Drc.checkDetailed`, `review_design` with schematic-to-PCB parity),
`sync_schematic_to_pcb` + Baseline DRC Delta (`Netlist Error` resolved), real native
locked-component and connected-copper-track safety rejections on `R1`/`R2`,
`read_only`/page-switch rejections, `move_pcb_component` on `R3` (`30.0, 20.0 mm`,
`90°`, `bottom`), and full editor-session close/reopen verification.

Test 4 verifies the full real-host fabrication package closed loop on 4.1.128:
blocking `verified` release when native PCB DRC / parity fail (with zero staging
residue and zero source hash drift), strictly isolated `diagnostic_only` output
(`unsynced_pkg__diagnostic_only`, `fabrication_ready=false`), preparing a clean
0-DRC PCB (50.8×40.64 mm closed outline, Top+Bottom components, routed `MCP_TEST`
track + PTH via + NPTH mounting hole), exporting Gerber + PTH/NPTH Excellon drill
+ BOM + CPL + optional 3D STEP in `read_only` mode (`effect="artifact_write"`),
independently validating every exported artifact in Python, confirming 100% file
existence and SHA-256 digest matches in `manifest.json`, verifying zero source
project hash drift before/after export, and repeating the verified fabrication
package + sandbox `PATH_ESCAPE` rejection through a real outer Python `stdio`
MCP `ClientSession`.

Test 5 verifies the complete real-host PCB controlled routing, copper pour,
structured Stuck Report, and immutable session rollback closed loop on 4.1.128:
pure read-only `easyeda_inspect_pcb_open_connections` (native `getRatlines` +
geometric MST + DRC `No Connection` cross-check, zero disk hash drift), deliberate
`ROUTING_STUCK` (`layer_limit`) structured `stuck_report`, live `commit=false`
dry-run + DRC Delta rollback, real 2-layer via-crossing `route_pcb_net` (with
via-before-line creation order, `verify_mode="refuse"` DRC Delta = 0 introduced
violations, 2 resolved `No Connection` errors, `rt-0001`), headless
`pour_pcb_copper` + `rebuildCopperRegionsByLayer` (`rt-0002`, `rebuilt_fill_count >= 1`,
0 introduced DRC errors), ironclad refusal to rip pre-existing `PRE_GUARD_NET`
copper, `rip_pcb_net` (`rt-0003`) removing only session-tracked copper, branch
`rollback_routing_state` (`rt-0003` -> `rt-0001` -> `rt-0004`) restoring exact
2-layer track+vias without the pour, full editor-session close/reopen verification,
and a real outer Python `stdio` MCP `ClientSession` end-to-end chain from
**Schematic → Sync PCB → Move → Route → Pour → 0-DRC → Independently Verified
Fabrication Package** (Gerber/Drill/BOM/CPL + SHA-256 manifest).

Test setup only uses exact paths under newly created
`TEMP/easyeda-mcp-live-test-*` directories. Native open returns a session before
project bootstrap: setup polls only the documented getReadyState read with a
45-second deadline, then opens/waits for the known test page. This is not a write
retry or GUI workaround. Every owned session is closed with `--destroy true` in
finally, including failure cases, before TemporaryDirectory cleanup. Separate
manual probe/fixture-generation sessions were also destroyed and their scratch
root removed. Final enumeration left **one pre-existing user-origin window**, no
owned live editor session; no user project was opened/read/modified/closed.

## Probe / format calibration evidence

Actual progressive CLI commands included:

```text
lceda-pro --help
lceda-pro --search sch_Netlist
lceda-pro doc api --help
lceda-pro doc format --help
lceda-pro doc api --class-name SCH_Netlist --method-name getNetlist
lceda-pro doc api --class-name SCH_SourceDocument --method-name waitForPersistReady
lceda-pro doc api --class-name SCH_Document --method-name waitForAllDocsConsistent
lceda-pro doc format --class-name TDocHead
lceda-pro --mcp --help
```

Only targeted docs were read; no full doc dump. Actual upstream names, fields and
envelopes are recorded in compatibility.md and probe-local.json's separate
live_validation section. The passive probe subreport correctly leaves native
execution capabilities unverified because it does not launch a server; cached
live observations are never used as authorization.

Official `format validate --file <fixture-file> --lenient true --max-problems 2`
was run on each native document specimen:

| File | Errors | Warnings / info |
|---|---:|---|
| panel/Panel1.epan2 | 0 | 1 companion warning |
| pcb/PCB1.epcb2 | 0 | 4 legacy required-field warnings, 1 unverifiable-reference info |
| sch/Schematic1/P1.esch2 | 0 | 1 companion warning, 1 unverifiable-reference info |
| sch/Schematic1/Schematic1.ecfg | 0 | 1 unverifiable-reference info |

Lenient validation is **not strict schema certification**. The fixture is a
minimized/sanitized native export, not an unchanged full project. It includes small
public system-library primitive fragments; its PROVENANCE.md identifies their
origin and redistribution-review boundary. No customer project or vendor runtime
code was imported. Positional slot tables, opaque types, library inheritance and
complete PCB geometry/rules remain unverified. Offline snapshots honestly remain
incomplete/authoritative=false.

## Tests cover

- Default-deny effects, exact bool confirmation, preview expiry (including expiry
  during preflight and a final native dispatch check), operation hash/target/
  revision/epoch drift, alias-binding single-writer locks, consumed plans, missing
  real pins/multipart guards, unsupported actions and reserved properties.
- No retry after timeout, OUTCOME_UNKNOWN fences, separated execution/persistence/
  engineering states, failed barriers, fresh-read mismatch, off-plan atoms and
  inherited-property materialization verification. Saved target properties,
  component and dependent attribute coordinates must actually match on fresh disk;
  successful save/barriers plus an unchanged old disk image are explicitly tested
  and rejected, even when Source cache claims the expected state.
- Real-header and legacy-array dialects, no DOCHEAD outer ID, compound/keyed IDs,
  null attributes, tombstones, final-record delimiter variants, unknown positional
  payloads preserved opaque, source drift, native geometry and semantic diff.
- Actual descriptor/stdio/envelope contracts, unknown native build no-launch,
  old/unknown help no-launch, targeted doc flags, bounded malformed frames and
  untrusted design properties not recursively treated as protocol errors.
- Delta historical/introduced/resolved classification, individual aggregate DRC
  primitives, target/expectation/provenance matching, truncated/paginated/
  unavailable coverage never passed.
- `place_component` and `connect_pins` unit tests: real library readback &
  session-search binding, single-part/symbolType/pin-collision/designator checks,
  all 8 measured rotation/mirror transforms, allowed provenance-bound
  `DEVICE`/`SYMBOL`/`FOOTPRINT` library imports vs rogue library or existing-atom
  tampering, same-page real pin geometry checks, cross-page/multi-part/duplicate-
  pin/net-conflict/anonymous-`$...`-net rejections, orthogonal waypoint & obstacle
  checks, authoritative `SCH_Netlist` connectivity + third-pin-short rejection,
  exact `WIRE`/`LINE`/`ATTR(NET)` disk verification, and expiry/drift/timeout
  `OUTCOME_UNKNOWN` fences.
- Existing path traversal/UNC/ADS/link/reparse, coordinate precision/expansion,
  manifest bounds, duplicate/deep/large/malformed records and engineering authority
  rules remain covered.

## Residual limits / required next work

1. **Tightened scope boundaries for `place_component` and `connect_pins`
   (explicit `UNSUPPORTED_CAPABILITY`):**
   - `place_component` is restricted to single-part electrical components
     (`symbol.type == 2`, `len(subPartNames) <= 1`) with in-session library
     readback, orthogonal rotation (`0/90/180/270`), and non-colliding pins.
     Multi-part placement, non-electrical symbol placement, and PCB-level
     pin-to-pad remapping remain unsupported.
   - `connect_pins` is restricted to same-page single-part real pins resolved
     from `SCH_SourcePin.getGeometry`. Cross-page wiring, multi-part component
     wiring, merging two conflicting existing nets, connecting to unnamed
     auto-generated `$...` nets (measured on 4.1.128 to risk `SHOWDANDLING` and
     non-merge when adding a second unnamed wire), and general maze autorouting
     around dense obstacles remain `UNSUPPORTED_CAPABILITY`.
2. Component moves are restricted to unconnected, single-part schematic
   components (with real pin membership) and unlocked, unconnected PCB
   components (`move_pcb_component`). Multipart/group propagation, connected
   rerouting, vendor black-box autorouting (`submit_routing_job` /
   `pcb_Document.autoRouting`), inner-layer/4+-layer routing, and native panel
   engineering reads/writes remain unsupported (`UNSUPPORTED_CAPABILITY`).
3. The vendor has no revision-CAS transaction. Server locks, preflight file/live
   revisions and same-invocation target checks cannot prevent a hostile/concurrent
   same-user writer racing the final check. Quiesce other writers; undo is not a
   transaction. Fences/plans are process-local; restarting must not bypass outcome
   investigation. No automatic write retry/reconnect is implemented.
4. Only the exact local Windows native profile is certified for writes. Other V4
   builds, macOS/Linux native hosts, cloud persistence, positional schemas and
   full format semantics require separate probes/tests. Old 3.x and unknown
   native profiles remain safely closed for native CLI/MCP. The optional V2
   Gateway compatibility track has been verified end-to-end against the real
   pinned local Node Bridge + simulated official extension WS protocol, while
   real V3.2+ desktop / web live hosts remain `unverified` and all Gateway
   writes/save/fabrication exports return `UNSUPPORTED_CAPABILITY`. Vendor
   black-box autorouting remains unsupported. Local fabrication validation never
   replaces manufacturer DFM, impedance engineering, supply-chain procurement,
   or human engineering sign-off.
5. Historical V3.2.186 help timeout and its safety fix remain in compatibility.md;
   it is not rewritten as a successful native probe.

Only `MCP/EasyEDA` is changed. Local branch: `feat/easyeda-gateway`; no
push, PR, GitHub/API write or remote operation is performed.
