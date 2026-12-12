# Compatibility evidence — measured native 4.1.128

## Local build (Windows, 2026-12-10 UTC)

- Executable: `G:\Program Files\lceda-pro\lceda-pro.exe` (also on PATH).
- Passive PE version: **4.1.128**; CLI/MCP runtime: **4.1.128.eafc08c8**.
- SHA-256: `2093e35d77eab5b10e05f507fc5822de8893c30f8457a22c81793afbf068a3e5`.
- Identity is an official-name candidate, **not cryptographic publisher attestation**.
- [probe-local.json](probe-local.json) separates the help-only run from explicit
  native/live validation. No capability is enabled from cached reports.
- User-origin session was enumerated only. All engineering operations used new
  hidden sessions under `TEMP/easyeda-mcp-live-test-*`; no user project was opened,
  inspected, edited or closed. Owned sessions were destroyed and scratch removed.

## Actual protocol, not the old fake contract

Progressive read-only introspection used `--help` → `--search sch_Netlist` →
`doc api/format --help` → targeted classes/methods and `--mcp --help`.
No full doc corpus was fetched. The actual flags are:

```text
lceda-pro doc api --class-name SCH_Netlist --method-name getNetlist
lceda-pro doc format --class-name TDocHead
lceda-pro --mcp stdio
```

`doc/` in top-level help and `--class-name`/`--method-name` differ from the MVP's
hypothetical positional-symbol profile. Public `eda.sch_Netlist.getNetlist` is
safely normalized to the targeted class/method flags.

CLI execution envelope:

```json
{"ok":true,"value":{"example":"business value"},"logs":[],"durationMs":12}
```

Native MCP negotiates `2025-06-18`, serverInfo `JLCEDA Pro`, version
`4.1.128.eafc08c8`, and advertises **only**:

| Upstream tool | Actual input properties | Required |
|---|---|---|
| `lceda-pro.help` | `path: string` | none |
| `lceda-pro.discover` | `query: string`, `limit: number` | query |
| `lceda-pro.call` | `path: string`, `input: object` (additionalProperties=true) | path |

No readOnly/destructive annotations are supplied. The transport checks this exact
schema/identity/build and internally translates only package-owned operations.
**These three generic tools, arbitrary command paths and source snippets are not
exposed to agents.** The old fake list_sessions-style descriptors are no longer
accepted. Windows emits an initial blank/CR line; only bounded whitespace is
skipped, not arbitrary non-JSON banners.

MCP tools/call returns one text content JSON object:

```json
{"ok":true,"path":"invoke","data":{"example":"business value"}}
```

It is **not** the CLI `{ok,value}` envelope. Source methods may additionally return
`{ok:true,value:T}` inside `data`; each known business result is checked separately.
A design property named `error`, `ok` or a command-looking net name is only data,
not recursively interpreted as protocol status or code.

## Real async / wait contract

`SCH_SourcePrimitiveComponent.get/update/add`, `SCH_SourcePin.getGeometry` and
`SCH_SourcePrimitiveWire.add` use explicit `{projectId,schematicName,pageName}`;
Source has no implicit current page. The adapter still verifies the current
project/page immediately inside each invocation and never activates a page to
make a mismatched binding work.

A successful Source update only means it entered the asynchronous persistence
chain. There is no invented task polling method:

1. Explicit `eda.sch_Document.save()` must return true.
2. `eda.sch_SourceDocument.waitForPersistReady({projectId,timeoutMs})`.
3. `getPersistState({projectId})` must establish local `isFolder=true`, empty
   `pendingDocs` **and** `pendingManifest=false`; cloud `notApplicable` is not local
   disk verification. The wait result itself may omit pendingManifest.
4. Independent `eda.sch_Document.waitForAllDocsConsistent({timeoutMs})` must have
   `ok=true`; `{ok:false,timeout:false}` means unavailable, not successful waiting.
5. Close the bound tab, reopen exactly its document, waitForDocumentReady, then
   wait for canvas consistency again and read Source/netlist/files without caches.

`lastPersistAt` alone is not proof: observed values can remain unchanged across
Source updates. Fresh file/atom and model comparisons are the evidence.
Invocation timeout explicitly means execution **is not interrupted**; the late
result is discarded. Write requests enter OUTCOME_UNKNOWN and are never retried.

For PCB documents (`EDMT_EditorDocumentType.PCB === 3`), `eda.sch_Document.waitForAllDocsConsistent`
is documented schematic-only (returning `{ok:false,timeout:false}` when PCB is active).
Measured 4.1.128 PCB consistency and persistence barriers are:

1. `eda.dmt_EditorControl.waitForDocumentReady(current.tabId)` gates live PCB reads.
2. Explicit `eda.pcb_Document.save()` must return `true`.
3. `eda.sch_SourceDocument.waitForPersistReady({projectId,timeoutMs})` and
   `getPersistState({projectId})` establish local folder disk quiescence (`isFolder=true`,
   `pendingDocs=[]`, `pendingManifest=false`) even when PCB is active.
4. Protected PCB tab close (`dmt_EditorControl.closeDocument(tabId)`) → reopen
   (`dmt_EditorControl.openDocument(pcbUuid)`) → `waitForDocumentReady(tab)` → uncached
   PCB snapshot + fresh `.epcb2` whole-project disk atom verification.

Measured on 4.1.128: running `eda.pcb_Drc.checkDetailed` lazily populates an in-memory
synthetic placeholder `UNIQUE<Designator>` on PCB components whose `Unique ID` is `""`
without editing disk; the adapter canonicalizes this placeholder in its PCB snapshot
digest so pure DRC reads never spuriously trigger revision drift.

## Measured matrix

| Capability | 4.1.128 observation / adapter status |
|---|---|
| PE/hash, help/search/targeted docs | available, measured |
| Native MCP initialize/tools/list/call | available, real schemas above |
| Session/document binding | live-verified, two distinct projects with same page IDs remain isolated |
| Schematic component Source + pin geometry | live-verified on local folder project |
| Official `sch_Netlist.getNetlist('JLCEDA')` | live-verified, JSON version 2.0.0; `components` is an object and pin networks live in `pinInfoMap` |
| Native DRC / review | live-verified for schematic (`eda.sch_Drc.check`) and PCB (`eda.pcb_Drc.checkDetailed({includeGroups:true})`); incomplete/failed-rule/truncated reports never pass; Baseline Delta compares semantic findings |
| Library search / device / symbol geometry | live-verified search/get and symbol geometry; get uses device.association.symbol, not search's top-level symbol; single-part symbol geometry verified for schematic placement; PCB pin-to-pad remapping remains uncertified |
| `set_component_properties` | live-verified preview/apply/save/barriers/reload/fresh atoms/full session reopen |
| `move_component` | same chain live-verified **only on unconnected single-part schematic components with real pins** |
| `place_component` | live-verified preview/apply/save/barriers/reload/fresh atoms/full session reopen **only for single-part electrical components (`symbol.type=2`) backed by in-session library search/readback**, with provenance-bound `DEVICE`/`SYMBOL`/`FOOTPRINT` import verification and measured CCW-rotation + X-mirror pin prediction |
| `connect_pins` | live-verified preview/apply/save/barriers/reload/fresh atoms/full session reopen **only for same-page single-part real pins** resolved from `SCH_SourcePin.getGeometry`; supports collision-free orthogonal wires and outward net-label stubs via `SCH_SourcePrimitiveWire.add`, verified by official `SCH_Netlist` (`pinInfoMap`) and whole-project atom checks |
| Native PCB reads, spatial window & open connections | live-verified components, real pads (`getAllPinsByPrimitiveId` + `getConnectedPrimitives(false)`), active layers, board outlines (layer 11 polylines; `IPCB_Polygon.discretize()` throws `Not implemented` on 4.1.128 so `getSource()` is used), copper lines/arcs/vias/pours/poured, paginated native ratlines (`eda.pcb_Document.getRatlines`), PCB nets, bounded spatial pad neighborhood (`easyeda_inspect_pcb_pad_neighborhood`), open-connection + DRC cross-check (`easyeda_inspect_pcb_open_connections`), immutable session routing history (`easyeda_get_pcb_routing_history`), and cross-document schematic-to-PCB netlist parity; zero disk hash changes |
| `move_pcb_component` | live-verified preview/apply/save/barriers/reload/fresh `.epcb2` atoms/full session reopen for **unlocked, unconnected** PCB components (exact Decimal `mil`/`mm`, CCW rotation, Top↔Bottom flip, closed board-outline containment guard) |
| `sync_schematic_to_pcb` | live-verified headless popup-free `eda.pcb_Document.importChanges(schematicUuid, true)` gated by fresh disk-hash-verified authoritative `eda.sch_Netlist`, verifying 100% post-sync parity, preserved existing component poses & copper/outline primitives, and fresh `.epcb2` `COMPONENT`/`ATTR`/`PAD_NET` + imported library scopes |
| `route_pcb_net` | live-verified deterministic bounded-budget (`work_budget`) 2-layer orthogonal/45° A* router (`routing.py`) + `eda.pcb_PrimitiveVia.create` / `eda.pcb_PrimitiveLine.create` (vias created before lines so 4.1.128 binds connectivity) + native `eda.pcb_Drc.checkDetailed` baseline Delta `verify_mode="refuse"` auto-rollback + `commit=false` dry-run + structured `stuck_report` + fresh `.epcb2` `LINE`/`VIA` atoms & full session reopen |
| `pour_pcb_copper` | live-verified headless popup-free `eda.pcb_PrimitivePour.create` + `eda.pcb_PrimitivePour.rebuildCopperRegionsByLayer` (Top/Bottom layers, inward-inset closed board outline or explicit `polygon_mm`) + native DRC Delta `verify_mode="refuse"` auto-rollback + `commit=false` dry-run + fresh `.epcb2` `POUR`/`POURED` atoms & full session reopen |
| `rip_pcb_net` & `rollback_routing_state` | live-verified append-only immutable session `RoutingHistory` (`rt-0000`..`rt-NNNN`) ripping/restoring ONLY session-tracked copper via `pcb_PrimitiveLine.delete` / `pcb_PrimitiveVia.delete` / `pcb_PrimitivePour.delete` / `pcb_PrimitivePoured.delete` while strictly protecting pre-existing & locked copper |
| Fabrication package (`easyeda_build_fabrication_package`) | live-verified headless popup-free `eda.pcb_ManufactureData.{getGerberFile,getBomFile,getPickAndPlaceFile,get3DFile}` + `eda.sys_FileSystem.saveFileToFileSystem` to sandboxed `EASYEDA_MCP_ARTIFACT_ROOT` with zero source disk hash changes; independent Python RS-274X Gerber, Excellon drill (PTH/NPTH + via-subset dedup), UTF-16LE TSV BOM & CPL validators, Zip-Slip/Zip-Bomb guards, SHA-256 `manifest.json`, and atomic publish (`verified` vs isolated `diagnostic_only`); `getManufactureData()` (private-deployment only) and ordering/upload APIs remain closed/unsupported |
| Vendor black-box autorouting / inner-layer routing / panel native reads | unsupported (`UNSUPPORTED_CAPABILITY`) — `pcb_Document.autoRouting` has an uninterruptible 900s hard cap and opaque multi-net mutations without per-net rollback or `stuck_report`, so `submit_routing_job` stays closed |
| Actual `.eprj3` parsing/diff | header/object subset measured; keyed PAD_NET and LINE semantics, unknowns opaque |
| Historical positional arrays | retained opaque; no vendor slot table is certified |
| Cloud persistence, macOS/Linux native hosts | unverified, writes refused |
| Other V4 builds | CLI diagnostics V4.1.70+ gated; native child refused before launch without exact measured profile |
| V3 / unknown passive metadata | no native CLI help/search/doc/MCP launch; optional read-only Gateway track available if user manually installs official `eext-run-api-gateway` |
| Gateway / Node (`transport="gateway"`) | **Pinned zero-dep loopback Node Bridge + simulated official extension WS protocol verified end-to-end** (read-only schematic/PCB/netlist/library/DRC/parity/Delta); **real V3.2+ desktop / web live hosts remain `unverified`**; all Gateway writes, save/reload, and fabrication exports return `UNSUPPORTED_CAPABILITY` |
| Vendor black-box autorouting | unsupported (`UNSUPPORTED_CAPABILITY`) |

Native write policy baseline remains **fully capability-probed V4.1.118+**, not
blanket permission for all V4 versions. This deliverable certifies the exact local
4.1.128 profile only. Unknown descriptors/builds never fall back to GUI or shell.

## Known certification limits

- Measured on 4.1.128 PCB routing & copper pour:
  - **Via-before-Line creation order (critical empirical finding)**: when `eda.pcb_PrimitiveLine.create` is called before `eda.pcb_PrimitiveVia.create`, JLCEDA 4.1.128 does not immediately bind the already-created line endpoints to the later-created via in its incremental connectivity graph (producing `No Connection` DRC errors on all segments). Creating vias **before** lines in both `PCB_ROUTE` and `PCB_RIP_OR_ROLLBACK` binds connectivity immediately (`getAdjacentPrimitives().length === 2`, 0 ratlines, 0 DRC errors).
  - **Via-in-pad guard**: the Python A* planner explicitly keeps through-vias clear of both foreign obstacles AND same-net SMD pads so vias always step outside SMD pads before dropping layers.
  - **Copper pour rebuild & island stripping**: `eda.pcb_PrimitivePour.create` + `eda.pcb_PrimitivePour.rebuildCopperRegionsByLayer(layer)` runs 100% headlessly with zero popups. With `preserve_silos=false`, JLCEDA strips copper islands on any layer that has zero same-net pads/vias/tracks (returning `rebuiltFillCount=0`), which preview explicitly warns about. Deleting a `POUR` removes it and its `POURED` from the live model (our template explicitly deletes matching `pcb_PrimitivePoured` entries before deleting the `POUR`), while JLCEDA may retain an empty/historical `["POURED", pourId]` keyed atom on `.epcb2` disk; verification enforces live absence of the deleted pour/poured and checks all unrelated disk atoms remain untouched.
  - **Vendor black-box `pcb_Document.autoRouting`**: documented as blocking up to 900s (cannot be overridden by CLI `--timeout`) and discarding/applying opaque multi-net changes without per-net deterministic rollback or `stuck_report`. Intentionally kept closed (`UNSUPPORTED_CAPABILITY`).
- Measured on 4.1.128 manufacturing export:
  - `eda.pcb_ManufactureData.getGerberFile` returns a `File` (`application/zip`) containing RS-274X layers (`Gerber_*.G*`, `mm`, `4:5`, `M02*`), conditional Excellon drill files (`Drill_PTH_Through.DRL`, `Drill_PTH_Through_Via.DRL`, `Drill_NPTH_Through.DRL` with explicit decimal mm coordinates and `M30`, omitted when a board has zero holes of that type), plus informational `PCB下单必读.txt`.
  - `eda.pcb_ManufactureData.getBomFile(..., 'csv')` and `eda.pcb_ManufactureData.getPickAndPlaceFile(..., 'csv', 'mm')` both emit **UTF-16LE with `FF FE` BOM and TAB (`\t`) delimiter** despite `.csv` naming; BOM excludes `Add into BOM=no` (DNP) parts by default while CPL still lists them (`getState_AddIntoBom()` is read on PCB components to cross-check DNP cleanly).
  - `eda.pcb_ManufactureData.get3DFile(..., 'step', ...)` works headlessly (optional `include_step=true`). `eda.pcb_ManufactureData.getManufactureData()` throws on non-private builds and is never called; ordering/upload APIs (`place*Order`, `get*OrderUrl`) are strictly closed.
  - `IPCB_Polygon.discretize()` throws `Not implemented` on real 4.1.128 board outlines; the adapter safely falls back to `poly.getSource()`.
- `move_pcb_component` uses `eda.pcb_PrimitiveComponent.modify(id, {x, y, rotation, layer})`
  in native `mil` units (with exact `Decimal("0.0254")` `mm` conversion). Measured on 4.1.128:
  JLCEDA's native `modify` API does **not** reject locked components; our MCP layer enforces
  the locked-component refusal AND connected-copper refusal (`getConnectedPrimitives(false)` +
  copper track endpoint proximity check) at preview, preflight, and inside the write template.
  Measured Top↔Bottom flip transform mirrors local Y (`ly -> -ly`) prior to CCW rotation by
  `rotation`, verified against real asymmetric footprints (e.g. `C1525`).
- `sync_schematic_to_pcb` uses `eda.pcb_Document.importChanges(schematicUuid, true)` (`force=true`
  skips confirmation dialogs in headless sessions and waits for import completion). It requires
  a fresh in-session `eda.sch_Netlist` read whose `.esch2`/`.ecfg` disk hashes have not drifted,
  so preview and post-save verification never guess connectivity from offline files or switch tabs.
- Placement imports engineering-library `SYMBOL`/`FOOTPRINT`/`DEVICE` copies into
  the target `.esch2` when the device is not already in the project library; disk
  verification binds each newly imported scope strictly to the preflight-verified
  `META.source` (`<uuid>|<libraryUuid>`) and the placed component's `Device`/`Symbol`/
  `Footprint` references. Multi-part placement (`len(subPartNames) > 1`), non-electrical
  symbols (`symbol.type != 2`), and PCB-level pin-to-pad remapping remain unsupported.
- `connect_pins` uses `SCH_SourcePrimitiveWire.add` (never guessing pin coordinates;
  always resolving from `SCH_SourcePin.getGeometry`). Measured on 4.1.128: attaching an
  unnamed second wire to an already-wired pin produces `SHOWDANDLING` and does not merge
  into the existing net, whereas either a named outward stub wire (joining a named net) or
  a collision-free orthogonal wire on unconnected pins merges cleanly with zero introduced
  DRC warnings. Cross-page wiring, multi-part component wiring, merging two conflicting
  existing nets, connecting to anonymous `$...` auto-nets, and complex maze autorouting
  remain `UNSUPPORTED_CAPABILITY`.
- Source `properties` writes materialize inherited null values and may create new
  ATTR atoms. V1 property previews disclose that materialization, and verification
  permits only predicted values on the target.
- V1 additionally requires direct native up-axis target component/attribute storage
  and the measured project identity SHA-256 of the canonical folder path. A missing
  path association, multipart/group propagation or opaque target storage is
  unsupported before writing. Actual target values/coordinates must be present on
  fresh disk, not just in Source cache, even when both barriers return success.
- No native revision-CAS/transaction exists in this profile. Server-local locks,
  full preflight file/live revisions and in-invocation target/snapshot checks
  protect against ordinary drift, not a malicious or concurrent same-user editor
  racing the final check. Quiesce external writers; undo is not a transaction.
- Outcome/persistence fences are process-local; restarting is not a recovery
  mechanism. No automatic retry/reconnect or cross-transport fallback exists.
- Cold `open` returns a session before a project is ready. Live test setup polls
  the documented readiness read with a deadline, not a write retry or GUI action.

## Verified Official Run API Gateway Wire Protocol (V2 Compatibility Track)

Verified directly against upstream official repositories on 2026-12-10:

- Extension: `easyeda/eext-run-api-gateway` v**1.0.9** (commit `72f2f17ef594bd4af761aed476699c56e7eb2c17`, license **Apache-2.0**, `src/index.ts`).
- Reference skill bridge inspected for protocol cross-check only (no code copied): `easyeda/easyeda-api-skill` v**1.1.104** (commit `ea284cae493470591cff6fa8b4887b3f14cc8d76`, GitHub SPDX license field `null`).

Exact extension wire contract (`ws://127.0.0.1:<port>/eda`, ports `49620–49629`):

1. **Port scan & handshake**: Extension scans `49620–49629` on `127.0.0.1` via `eda.sys_WebSocket.register(wsId, 'ws://127.0.0.1:' + port + '/eda', ...)` (2500 ms per-port timeout). Bridge immediately sends:
   ```json
   {"type":"handshake","service":"easyeda-bridge","clientType":"eda","protocolVersion":"1","timestamp":1700000000000}
   ```
   Extension verifies `msg.type === "handshake"` and `msg.service === "easyeda-bridge"`.
2. **Window registration**: Extension sends `{"type":"register","windowId":"<sessionStorage-uuid>","timestamp":<ms>}`. Because `windowId` persists per tab across reconnects, our bridge assigns a fresh `connectionEpoch` per socket registration and guards `close` by socket identity (`entry.ws === ws`) so a reconnected tab invalidates old Python bindings without letting the superseded socket's close event evict the new connection.
3. **Heartbeat & zombie cleanup**: Extension sends `{"type":"ping","id":"hb-<ms>","timestamp":<ms>}` every 15 s (45 s silence limit). Bridge replies `{"type":"pong","id":msg.id,"timestamp":<ms>}` and evicts silent zombie sockets (default 60 s).
4. **Execution envelope**: Bridge sends `{"type":"execute","id":"<uuid>","code":"<compiled read-only template>","windowId":"<windowId>","timestamp":<ms>}`. Extension executes `new AsyncFunction('eda', msg.code)` and replies `{"type":"result","id":msg.id,"result":<value|null>}` or `{"type":"error","id":msg.id,"error":"<message>"}`. Bridge matches replies strictly by `(requestId, windowId, ws)`.
5. **Control plane hardening (our independent `MCP/EasyEDA/bridge/server.mjs`)**:
   - Hardcoded `127.0.0.1` bind (refuses `0.0.0.0`); zero third-party npm dependencies (`dependencies: {}`).
   - Exposes ONLY `GET /health`, `GET /windows`, and `POST /execute` (explicit `windowId` required; optional `connectionEpoch` verified). No `/agent` WebSocket, no `Access-Control-Allow-Origin: *`, no file I/O, no shell.
   - Requires constant-time `Authorization: Bearer <token>` (single-session token injected via env when spawned by Python), validates loopback peer + `Host` header, and rejects any HTTP `Origin` header (`403`).
   - Enforces RFC 6455 masked client frames (`1002`), rejects binary frames (`1003`) and disallowed WS `Origin` (`403`), bounds frame/message sizes (`1009`), and exits on parent stdin EOF (`--exit-on-stdin-eof`).
   - **Residual risk**: `"easyeda-bridge"` on `/eda` is not cryptographic authentication; another process on the same host could connect to `/eda`.

### Live Gateway Host Status & Manual Verification Procedure

- **Automated protocol verification**: **Passed** (real `MCP/EasyEDA/bridge/server.mjs` + self-owned RFC 6455 simulator of `eext-run-api-gateway` running real V8 `AsyncFunction` + real outer Python `stdio` MCP `ClientSession`).
- **Real EasyEDA V3.2+ desktop / web edition hosts**: **`unverified`** (this repository never installs extensions or modifies user EDA external-interaction settings).
- **Manual opt-in verification steps** (for users with a non-production demo project open):
  1. Manually install official `easyeda/eext-run-api-gateway` in EasyEDA Pro V3.2+ desktop or web edition and enable **Allow external interaction** ("允许外部交互").
  2. Run:
     ```powershell
     $env:EASYEDA_MCP_GATEWAY_LIVE_TEST='1'
     $env:EASYEDA_MCP_GATEWAY_SPAWN='1'
     MCP/EasyEDA/.venv/Scripts/python -m pytest MCP/EasyEDA/tests/test_live_gateway.py -q -s
     Remove-Item Env:EASYEDA_MCP_GATEWAY_LIVE_TEST
     Remove-Item Env:EASYEDA_MCP_GATEWAY_SPAWN
     ```
     (Or start `MCP/EasyEDA/bridge/server.mjs` manually with `EASYEDA_MCP_GATEWAY_TOKEN` and pass `EASYEDA_MCP_GATEWAY_URL` + `EASYEDA_MCP_GATEWAY_TOKEN` instead of `EASYEDA_MCP_GATEWAY_SPAWN=1`.)

## Historical 3.2.186 observation

The prior MVP found JLCEDA 3.2.186 (SHA-256
`136036811ae7743f5afe2cab9e31027de9844fb213b6ce9b64a26d7d43f90225`).
An early development `--help` attempt timed out at 15 seconds and was terminated;
no engineering/save/config command was sent, but absence of all GUI/config side
effects was not certified. The corrected passive V4.1.70+ gate prevents repeating
that attempt. This history is retained rather than rewritten as a successful
no-launch probe of V3.
