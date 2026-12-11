# Implementation and real-host validation

## Delivered and explicitly not claimed

Measured on **Windows JLCEDA Pro 4.1.128.eafc08c8**, executable
`G:\Program Files\lceda-pro\lceda-pro.exe`, SHA-256
`2093e35d77eab5b10e05f507fc5822de8893c30f8457a22c81793afbf068a3e5`.
The package remains independent from KiCad/ADS and read_only by default.

Delivered:

- Actual CLI doc flags, CLI vs MCP envelopes, native --mcp stdio handshake and
  three generic upstream descriptors calibrated; only fixed internal templates
  translate to the 19 typed downstream tools. No agent JS/eval/shell forwarding.
- Exact build/profile and legacy/unknown fail-closed gates; explicit native opt-in.
- Real schematic Source objects/pins, library search/device association/geometry,
  official JLCEDA netlist pinInfoMap, detailed DRC, two-project isolation and
  baseline Delta coverage. Native reads require the official canvas consistency
  barrier; missing/truncated evidence cannot be passed.
- Real native `.eprj3` manifest/directory layout and header/object record grammar,
  DOCHEAD IDs/domains, nullable attributes, tombstones, EOF delimiter variant,
  schematic units/LINE geometry and keyed PAD_NET mapping. New sanitized native
  fixture includes a connected schematic, PCB footprint and panel.
- V1 preview/confirm/current-project policy and **four live-certified schematic
  actions** on the measured 4.1.128 profile:
  - `set_component_properties`: bounded business properties on single-part components.
  - `move_component`: disconnected single-part schematic components with real
    nonempty pin membership.
  - `place_component`: single-part electrical components (`symbol.type=2`) backed
    by real in-session library search/readback (`library_uuid` + `device_uuid`),
    measured CCW-rotation + X-mirror symbol pin prediction, collision rejection,
    and provenance-bound verification of newly imported `DEVICE`/`SYMBOL`/`FOOTPRINT`
    library copies alongside the single new `COMPONENT` and child `ATTR` atoms.
  - `connect_pins`: same-page single-part real schematic pins resolved from
    `SCH_SourcePin.getGeometry` (never guessed coordinates), supporting
    collision-free orthogonal wires and outward net-label stubs via
    `SCH_SourcePrimitiveWire.add`, net-conflict/ambiguity rejection, exact
    `WIRE`/`LINE`/`ATTR(NET)` atom checks, and authoritative `eda.sch_Netlist`
    (`pinInfoMap`) connectivity proof with zero unintended third-pin net changes.
  Direct native up-axis target storage, actual netlist component association and
  canonical folder-path/project identity must match before writing; missing/
  opaque/multipart storage is unsupported. Immutable hashes/target/revision/
  epoch/expiry, same-document locks plus global write admission, project-wide
  unsettled-edit protection and a server-wide uncertain-outcome fence, consumed
  previews, complete save/disk+canvas waits/reload/uncached model and whole-
  project atom verification remain enforced across all four actions.
- Parent MCP lifespan closes its private upstream child. Live setup explicitly
  destroys every owned editor session and deletes its disposable project folders.

**Do not claim connected-component movement, cross-page/multi-part wiring,
multi-part placement, PCB pin-to-pad remapping, full vendor format semantics,
full native PCB inspection, cross-platform live certification or production/
manufacturing sign-off.**

## Commands and observed results

Commands run from repository root unless stated otherwise. Python tests and
installations use `MCP/EasyEDA/.venv`, never KiCad/ADS environments. Runtime:
CPython **3.13.2**, MCP **2.3.0**, Pydantic **2.14.4**, pytest **9.2.0**.

```powershell
MCP/EasyEDA/.venv/Scripts/python -m pytest MCP/EasyEDA/tests -q --tb=short
# 216 passed, 2 skipped (both live tests require explicit opt-in)

MCP/EasyEDA/.venv/Scripts/python MCP/EasyEDA/stdio_smoke.py
# stdio_ok=true tools=19 resources=2 offline_read_only=true
# source_unchanged=true writes_denied=true strict_confirm=true

MCP/EasyEDA/.venv/Scripts/python -m compileall -q MCP/EasyEDA/src
# successful

MCP/EasyEDA/.venv/Scripts/python MCP/EasyEDA/probe_environment.py
# PE 4.1.128; CLI 4.1.128.eafc08c8; help/search/doc api/doc format/mcp_help available
# passive/diagnostic run launches no MCP server or project

uv build --project MCP/EasyEDA --out-dir MCP/EasyEDA/dist
# sdist + py3-none-any wheel built successfully (ignored output)

# Explicit real editor integration, including actual OUTER stdio MCP:
$env:EASYEDA_MCP_LIVE_TEST='1'
$env:EASYEDA_MCP_MODE='controlled_write'
MCP/EasyEDA/.venv/Scripts/python -m pytest MCP/EasyEDA/tests/test_live_workflow.py -q -s --tb=short
Remove-Item Env:EASYEDA_MCP_LIVE_TEST
Remove-Item Env:EASYEDA_MCP_MODE
# 2 passed in 170.84s (full two-test run; see log below)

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

Observed complete log from the two-test run:

```text
LIVE readonly_hashes_unchanged=true dual_project_binding_isolated=true official_netlist_review=true
LIVE rejected_bad_device_pin=true rejected_missing_confirm=true rejected_read_only=true rejected_other_project=true rejected_page_switch=true rejected_revision_drift=true
LIVE set_component_properties preview_apply_save_barriers_reload_fresh_verified=true
LIVE move_component preview_apply_save_barriers_reload_fresh_verified=true
LIVE place_component preview_apply_save_barriers_reload_fresh_verified=true
LIVE connect_pins wire_and_net_label_netlist_verified=true
LIVE full_session_close_reopen_verified=true untouched_beta_hashes=true
LIVE owned_sessions_destroyed=true temporary_projects_removed=true
LIVE_STDIO native_netlist_review=true four_confirmed_actions_persisted=true full_session_reopen=true
LIVE_STDIO owned_sessions_destroyed=true temporary_project_removed=true
2 passed in 170.84s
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
that server's real native child stdio, the editor and disk. It calls netlist and
review, submits JSON operations for **all four** schematic actions
(`set_component_properties`, `move_component`, `place_component` reusing project
library `C25744`, and `connect_pins` wiring `R3.2` to `R4.1` on `STDIO_NET`)
through the public MCP schemas, applies with strict `confirm=true`, saves/verifies,
closes/reopens the entire editor session and rechecks every persisted component
and authoritative net through the public `inspect_document` and
`query_schematic_nets` tools. Internal snapshot data is not exposed as an
unpaginated public duplicate.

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
2. Move is restricted to unconnected, single-part electrical components with real
   pin membership. Multipart/group propagation, connected rerouting, and all
   native PCB/panel engineering reads/writes remain unsupported.
3. The vendor has no revision-CAS transaction. Server locks, preflight file/live
   revisions and same-invocation target checks cannot prevent a hostile/concurrent
   same-user writer racing the final check. Quiesce other writers; undo is not a
   transaction. Fences/plans are process-local; restarting must not bypass outcome
   investigation. No automatic write retry/reconnect is implemented.
4. Only the exact local Windows native profile is certified. Other V4 builds,
   macOS/Linux native hosts, cloud persistence, positional schemas and full format
   semantics require separate probes/tests. Old 3.x and unknown native profiles
   remain safely closed. Gateway/Node/routing/manufacturing remain V2.
5. Historical V3.2.186 help timeout and its safety fix remain in compatibility.md;
   it is not rewritten as a successful native probe.

Only `MCP/EasyEDA` is changed. Local branch: `feat/easyeda-place-connect`; no
push, PR, GitHub/API or remote operation is performed.
