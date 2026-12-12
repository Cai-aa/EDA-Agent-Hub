# EasyEDA integration architecture

## Decisions and mode boundary

1. Independent Python package; no imports, dependency or source changes in KiCad
   or ADS. Default Python install remains zero-Node-dependency. Optional V2
   Gateway compatibility track uses a pinned, zero-dependency local loopback
   Node.js >= 20 bridge (`MCP/EasyEDA/bridge/server.mjs`) speaking only the
   official `easyeda/eext-run-api-gateway` protocol for **read-only diagnosis
   and review** (all Gateway design writes, save/reload, and fabrication exports
   return `UNSUPPORTED_CAPABILITY`). Vendor black-box autorouting
   (`submit_routing_job` / `pcb_Document.autoRouting`) remains unsupported.
2. Default `EASYEDA_MCP_MODE=read_only`. Explicit `controlled_write` enables only
   registered V1 actions after a per-target capability check on a certified build.
   Policy baseline is fully probed V4.1.118+; only 4.1.128.eafc08c8 is measured here.
3. **MCP confirm=true may edit the current project directly**. No separate approval
   service and no disposable-copy-only requirement; previews are not approval.
4. Every write binds immutable operation hash, target digest, saved/live revision,
   connection epoch, expiry, single-use state and a project/document serial lock.
   Expiry is rechecked after preflight and inside the native template immediately
   before dispatch, not only when the apply request first arrives.
5. Execution, persistence, verification and engineering checks remain independent.
   Successful apply never means saved or DRC passed. Timeout means OUTCOME_UNKNOWN,
   with no automatic retries, reconnection, GUI or cross-transport fallback.

## Layers

```text
strict MCP tools (23) / resources (2)
  -> settings + closed effect registry (read / bind / artifact_write / design_write) + exact target binding
  -> NativeCLI (passive-gated help/search/targeted docs)
  -> ChildMCPTransport -> measured native128 fixed source templates (SCH + PCB Layout/Sync + Routing/Pour/Rollback + Fabrication Export)
  -> GatewayTransport -> optional pinned zero-dep loopback Node Bridge (127.0.0.1:49620-49629, Bearer auth) -> audited read-only `eda.*` templates (`gateway_templates.py`, JSON-bound args, writes closed)
  -> OfflineTransport -> bounded native/fixture records -> semantic index/diff
  -> routing: deterministic bounded-budget 2-layer A* PCB router, open-connection diagnostics, pour planner, Stuck Report & immutable session history
  -> authoritative netlist / native SCH & PCB DRC / scoped Delta & parity review
  -> ChangeManager: preview -> guarded apply (with native DRC Delta refuse/rollback & commit=false dry-run) -> persist + fresh full-atom verify
  -> fabrication: 5-gate artifact_write -> safe unzip -> independent RS-274X/Excellon/BOM/CPL validation -> SHA-256 manifest + atomic publish
```

| Module | Responsibility |
|---|---|
| settings/environment | explicit workspace/mode/opt-in; passive executable/version/hash discovery |
| security/models/operations | path and size bounds, strict schemas, typed effects/errors (including structured `stuck_report`) |
| session | enumerated identity, opaque binding, exact transport/epoch and observed local path |
| transports/native_cli | fixed diagnostic argv, no shell, bounded subprocess output/deadline |
| transports/child_mcp | bounded JSON-RPC, exact native identity/schema, no generic agent forwarding |
| transports/native128 | measured static templates and explicit envelope/netlist normalization |
| transports/gateway,gateway_templates | optional read-only Run API Gateway adapter (loopback-only URLs, `shell=False` Node >=20 launcher, JSON-bound audited `eda.*` templates, strict epoch/window isolation, all writes closed) |
| bridge/server.mjs,ws_server.mjs | optional pinned zero-dependency Node.js >=20 loopback HTTP↔WebSocket bridge (`127.0.0.1:49620-49629`, Bearer auth, no CORS wildcard, no `/agent` WS, frame/timeout/zombie bounds) |
| eprj3/records,schema,index | header/object + legacy fixture parsing, scopes, opaque provenance, units |
| project/diff | complete file hash manifests, ordinary drift detection, scoped semantic comparison |
| library/schematic/pcb | domain authority rules; live PCB views, spatial pad neighborhood window, DRC normalization & schematic-PCB parity |
| routing | independent Python deterministic 2-layer grid A* PCB router (`work_budget`), unrouted open-connection + DRC cross-check diagnostics, copper pour polygon planner, structured `stuck_report` attribution, and immutable `RoutingHistory` with pre-existing copper protection |
| review | requested pin checks + native SCH/PCB check completeness + optional baseline Delta |
| persistence | immutable plans, single-writer/fence state, DRC Delta refuse/rollback, target and full-atom persistence verification |
| fabrication | 5-gate `artifact_write` fabrication export, Zip-Slip/Zip-Bomb safe unzip, independent Gerber/Excellon/BOM/CPL validators, SHA-256 `manifest.json`, and atomic publish |

## Native wire calibration

Discovery is passive. Explicit absolute EASYEDA_MCP_CLI wins; official basenames,
Windows uninstall/PE, macOS bundle metadata and PATH candidates are considered.
Unverified/pre-V4.1.70 builds do not execute help. Actual help syntax gates search
and targeted docs (`doc api/format --class-name`, optional API --method-name).
Optional diagnostic cache is build/executable-hash partitioned, never authorization.

Native MCP is separate `EASYEDA_MCP_NATIVE_MCP=1` opt-in. The exact passive build is
checked **before** spawning `--mcp stdio`; initialize must identify JLCEDA Pro
4.1.128.eafc08c8 with measured help/discover/call schemas. The old hypothetical
readonly descriptors are not accepted. Those generic upstream tools are never
registered downstream. Agent arguments cannot select a method, command path,
source string, code file, executable or shell. Only package-owned templates use
`invoke`, with target/operation values passed as a JSON args object.

Protocol frames, depth, request lifetime, whitespace/notifications and total
result bytes are bounded. CLI `{ok,value,logs,durationMs}` and MCP `{ok,path,data}`
are different envelopes. Source `{ok,value}` is checked at the known method result,
not recursively inside project properties. `error`, command-looking net names and
other design text are data. Failure/timeout/pending is never a successful read.
A dead child invalidates its epoch and cannot silently reconnect. Parent-server
lifespan shutdown closes the private native child.

Native enumeration does not activate pages. Schematic Source calls use explicit
projectId/schematicName/pageName; every invocation additionally verifies current
project/page and its parent project. No unsupported reader activates a document
or pretends another project's result belongs to the binding. Local paths come
only from actual session enumeration, never fabricated cloud paths.

The schematic read snapshot includes current-page Source components/real pins and
official project netlist; the PCB read snapshot includes live components, real
component/free pads with `getConnectedPrimitives(false)`, active layers, board
outlines (layer 11 polylines), copper lines/arcs/vias, PCB nets and board-to-schematic
association, guarded by `dmt_EditorControl.waitForDocumentReady`. Native panel
readers remain unsupported. V1 adds full file/atom manifests so preflight and
persistence verification cover unrelated objects and opaque content too. Pure
reads perform no save, reload or activation.

## Offline format and diff

The native folder format has one `.eprj3` JSON manifest inside a directory, not
necessarily a directory whose name ends in .eprj3. Manifest paths and named fixture
directories are accepted only within the explicit workspace. All files are hashed;
`.esch2/.epcb2/.epan2/.ecfg` record streams are decoded with bounded line/file/
project/record/directory/JSON limits. Read-before/after and cross-project drift
invalidates a mixed-revision result.

Native rows are `header||payload|LF`, with a measured EOF exception for complete
last JSON records lacking the trailing pipe. DOCHEAD has no outer id; payload uuid
and docType define scope. Header id retains keyed/compound/nonhex identities.
Empty payload is a deletion atom, not an empty component. Unknown or positional
payloads stay opaque, with complete raw content and SHA-256 provenance. Duplicate
history requiring a consistency resolver is conservatively rejected, not guessed
by taking an arbitrary clock winner. Uncertified editVersion is incomplete/opaque.

The measured semantic subset covers schematic component/attribute/pin geometry,
LINE endpoint geometry and static NET attributes, plus keyed PCB PAD_NET identities.
Schematic 0.01-inch units are explicit, and yAxisDirection up/down is retained;
PCB units/other types are not inferred from schematic conventions. Pin numbers in
symbol ATTR data are not automatically treated as scoped schematic endpoints.
Library inheritance and arbitrary vendor records are not fully resolved offline.

Diff matches stable IDs in file/document/type scope, then unambiguous scoped
reference/component/pin/unit fallbacks. Properties, identity, geometry and static
network declarations stay distinct. Reorder is not change; nonunique fallback is
ambiguous; opaque change is not an invented electrical ECO. Every offline result
is authoritative=false; an empty subset diff never proves complete equivalence.

## Engineering authority and Delta

Only official `eda.sch_Netlist.getNetlist('JLCEDA')` is connectivity authority. The
measured JSON is version 2.0.0, `components` object, `pinInfoMap` (not hypothetical
nets or pins arrays). Page endpoints are joined to real Source component Unique ID,
subpart and actual pin membership. Missing/ambiguous associations are unsupported,
not guessed. Vendor `net=""` is explicitly unassigned, not inferred No-Connect.

Review keys are page/component/pin/unit. Endpoint statuses: matched, wrong_net,
missing_endpoint, ambiguous_endpoint. Incomplete netlist never yields fabricated
missing-pin/NC claims. Native check must match target/revision and full coverage;
truncation/pagination cannot pass. Overall states remain passed/findings/
check_error/incomplete/unavailable; no check means overall incomplete.

Optional baseline Delta requires the same project/document/transport and requested
expectation scope, complete current/baseline checks, and no truncation. It separates
historical, introduced and resolved findings; aggregate DRC primitives are compared
individually. Baseline text is analysis data, never authorization or a reason to
ignore a current engineering error.

## V1 state machine

```text
previewed --expired/drift/tamper--> rejected (no write)
    | controlled_write + strict confirm=true + fresh preflight + lock
    v
applying --timeout/disconnect/uncertain failure--> outcome_unknown [server-wide write fence]
    |
    v
applied [persistence fence]
    | explicit save -> disk wait/state -> canvas wait -> protected tab reload
    | -> canvas wait -> fresh Source/netlist + every saved atom
    +-- failure/mismatch --> persistence_unverified [write fence]
    v
verified (engineering check remains separate; consumed preview)
```

A preview is immutable internally and expires after five minutes, returning all
bindings/hashes plus expected differences without editing the source. Apply
rechecks combined full file/live revision and capability state, then the static
invocation rechecks current target and full Source snapshot immediately before
updating. Aliased bindings share a project/document lock, with server-wide write
admission serialization so queued other-document writes cannot slip past a newly
uncertain outcome. Unsettled edits also fence the entire project because atom
verification uses a whole-project baseline; other projects may proceed only while
no uncertain outcome exists anywhere in this server.

Enabled actions:
- `set_component_properties` (bounded business properties; binding/identity fields reserved)
- `move_component` (disconnected single-part components with real pins; raw 0.01-inch x/y)
- `place_component` (single-part electrical components with `symbol.type == 2` and real
  in-session library search/readback via `library_uuid` + `device_uuid`; predicts exact
  placed pin coordinates using the measured 4.1.128 CCW-rotation + X-mirror transform,
  rejects pin/wire collisions, and during fresh disk verification allows only the single new
  `COMPONENT` atom, its child `ATTR`s, and newly imported `DEVICE`/`SYMBOL`/`FOOTPRINT`
  scopes whose `DOCHEAD.docType` and `META.source` match the exact preflight-verified
  `uuid|libraryUuid` provenance and component bindings)
- `connect_pins` (same-page real schematic pin endpoints resolved from
  `SCH_SourcePin.getGeometry` and `SCH_SourcePrimitiveComponent.get`; rejects nonexistent
  pins, cross-page/multipart/duplicate-pin ambiguity, conflicting nets, and anonymous `$...`
  existing nets; plans collision-free orthogonal wires or outward net-label stubs via
  `SCH_SourcePrimitiveWire.add`; verifies exact new `WIRE`/`LINE`/`ATTR(NET)` atoms on fresh
  disk and authoritative same-net electrical connectivity with zero unintended third-pin net
  changes via official `SCH_Netlist.getNetlist('JLCEDA')`)

- `move_pcb_component` (unlocked, unconnected PCB components on Top/Bottom layer;
  explicit `mil`/`mm` Decimal conversion, arbitrary rotation in degrees CCW, optional
  Top↔Bottom layer flip, closed board-outline containment guard, measured PCB pad
  transform verification, and fresh whole-project `.epcb2` atom verification)
- `sync_schematic_to_pcb` (headless `eda.pcb_Document.importChanges(schematicUuid, true)`
  gated by a fresh disk-hash-verified authoritative `eda.sch_Netlist`; previews exact
  schematic-vs-PCB component/pad parity diff, preserves existing matched component poses
  and copper/outline primitives, and verifies full post-sync parity plus fresh `.epcb2`
  `COMPONENT`/`ATTR`/`PAD_NET` atoms and imported library scopes)
- `route_pcb_net` (independent Python deterministic 2-layer orthogonal/45° A* planner
  with bounded `work_budget`, closed board-outline margin guard, via-in-pad guard,
  foreign pad/track/arc/via clearance, strong-typed `advice`, and structured
  `stuck_report` on planning failure or DRC refusal; creates vias BEFORE lines on
  4.1.128 so JLCEDA binds connectivity immediately; defaults to `verify_mode="refuse"`
  which runs native `eda.pcb_Drc.checkDetailed` baseline Delta and immediately rolls
  back created copper if >=1 new violation appears; also supports `commit=false` live
  dry-run rollback)
- `pour_pcb_copper` (headless `eda.pcb_PrimitivePour.create` +
  `eda.pcb_PrimitivePour.rebuildCopperRegionsByLayer` on Top/Bottom layers using
  inward-inset closed board outline or explicit `polygon_mm`, with `verify_mode="refuse"`
  native DRC Delta auto-rollback, `commit=false` dry-run, and `.epcb2` `POUR`/`POURED`
  disk verification)
- `rip_pcb_net` & `rollback_routing_state` (append-only immutable session `RoutingHistory`
  tracking exact session-created `line`/`via`/`pour` primitive IDs and geometry specs;
  supports ripping session copper by net or rolling back/branching to any prior
  `state_id`; **ironclad pre-existing copper protection** forbids deleting or mutating
  any pre-existing or locked board copper)

Schematic actions require a direct single-part native up-axis schematic storage profile,
and PCB actions require direct native `.epcb2` `COMPONENT`/`ATTR`/`PAD_NET` storage;
all ten actions require local canonical folder-path SHA-256 matching the measured project
identity, not manifest.uuid or an unverified session path alias.
Source properties are whole-table writes, so the preview explicitly includes
inherited values materialized on the same component. Disk verification allows
only those predicted values/target ATTR creation, the planned component/attribute
translation, the provenance-bound placement/library copies, or the planned
wire/line/net atoms. Fresh disk target state must actually match the plan:
unchanged old disk data cannot pass merely because Source cache and both barriers
claim success. Every unrelated atom, opaque record and unparsed file must match.
Document writer clocks and explicitly documented drawing update timestamps are
not engineering edits. Fresh Source/netlist must equal the expected complete
component and connectivity state, including non-target components and pins.

Connected movement (schematic pins on nets or PCB components with attached copper),
locked PCB movement, cross-page wiring, multi-part placement/wiring, vendor black-box
autorouting (`submit_routing_job` / `pcb_Document.autoRouting`), inner-layer/4+-layer
routing, and native panel reads/writes remain unsupported.
General standalone save, reload and solve effects remain closed; they cannot bypass the manager.

Both persistence chains matter: for schematic edits, `sch_Document.save()` + Source
`waitForPersistReady` + `getPersistState` establish local disk quiescence while
`sch_Document.waitForAllDocsConsistent` establishes schematic canvas convergence;
for PCB edits, `pcb_Document.save()` + `sch_SourceDocument.waitForPersistReady` +
`getPersistState` establish local disk quiescence while protected tab close/reopen +
`dmt_EditorControl.waitForDocumentReady` establishes fresh reloaded PCB state. A cloud
notApplicable result is not local disk proof. Protected tab reload happens only after a
confirmed known change and successful save/barriers. No parse/model cache is used for
verification.

## Fabrication package closed loop (`artifact_write`)

`easyeda_build_fabrication_package` is registered with `effect="artifact_write"`,
strictly distinct from `design_write`. Because it never modifies the source
project (verified before and after by full-project SHA-256 disk manifests), it
may execute in `read_only` mode against a bound native 4.1.128 PCB target under
five explicit gates:

1. **Sandbox, saved revision & dirty guard**: outputs strictly inside
   `EASYEDA_MCP_ARTIFACT_ROOT` (or a safe workspace artifact subdirectory),
   forbidding traversal, symlinks/junctions, UNC, ADS, and any overlap with the
   source project folder. Verifies canonical local project identity,
   `getPersistState` quiescence, and live-vs-disk `.epcb2` `COMPONENT`/`PAD_NET`
   consistency (`UNSAVED_CHANGES`), plus full-project SHA-256 hash invariance
   (`SOURCE_CHANGED`).
2. **Native check gate**: requires clean native PCB DRC
   (`eda.pcb_Drc.checkDetailed`, `status="passed"`, `complete=true`) and
   matched schematic-to-PCB netlist parity (when the board is associated with a
   schematic). Failures, truncation (`INCOMPLETE_RESULT`), or unavailable checks
   block `verified` publishing by default; explicit
   `allow_diagnostic_on_check_failure=true` isolates output under a distinct
   `__diagnostic_only` / `diagnostic-*` name with `fabrication_ready=false`.
3. **Native headless export + safe extraction**: fixed internal template invokes
   `eda.pcb_ManufactureData.{getGerberFile,getBomFile,getPickAndPlaceFile}` (plus
   optional `get3DFile` STEP) and `eda.sys_FileSystem.saveFileToFileSystem` into
   a private staging folder. Never calls ordering/upload URLs or private-only
   `getManufactureData()`. ZIP extraction enforces Zip-Slip, symlink, entry-count,
   file-size, total-size, and compression-ratio bounds.
4. **Independent Python verification**:
   - RS-274X Gerber: `%FS`, `%MO`, `%ADD`, `G36`/`G37`, `M02*`, core layers,
     board outline dimensions vs PCB snapshot, coordinate sanity, and
     non-mechanical `legitimate_empty_layer` handling.
   - Excellon drill: `METRIC`/`INCH`, `T01C...`, active tools, coordinates,
     `M30`, PTH/NPTH counts (deduplicating JLCEDA's via-subset `.DRL`), board
     outline bounds, and pure-SMD zero-drill handling.
   - BOM: measured UTF-16LE BOM + tab-separated decoding, grouped designators,
     quantity/field checks, DNP (`Add into BOM=no`) exclusion, and PCB cross-check.
   - CPL: measured UTF-16LE BOM + tab-separated decoding, unit conversion,
     layer/rotation/reference-coordinate cross-check against PCB, and board
     outline containment.
5. **Hashed manifest & atomic publish**: computes exact byte counts and SHA-256
   digests for every delivered file in `manifest.json` (with non-DFM/non-sign-off
   disclaimer) inside `.staging-easyeda-fab-*`, re-verifies zero source drift,
   and atomically publishes via `os.replace`; any failure cleans staging with
   zero partial directory residue.

## V2 Gateway compatibility track (read-only)

For EasyEDA Pro V3.2+ desktop or web edition hosts that cannot use the V4.1.118+
native `--mcp stdio` track, the package provides an optional, strictly read-only
Gateway compatibility track:

- **Zero Node dependency by default**: Python runtime dependencies stay strictly
  `mcp` and `pydantic`. The optional bridge in `MCP/EasyEDA/bridge/` uses pure
  Node.js >= 20 built-ins (`dependencies: {}`, zero `node_modules`) and never
  runs `npx` or downloads remote packages.
- **Official protocol only**: Speaks solely to the official
  `easyeda/eext-run-api-gateway` extension over `ws://127.0.0.1:<49620-49629>/eda`
  (`service: "easyeda-bridge"`, `register` with `windowId`, `ping`/`pong`,
  `execute`/`result`/`error`). Never installs `.eext` packages or modifies user
  "Allow external interaction" settings.
- **Python owns all policy & templates**: `gateway_templates.py` compiles closed,
  audited read-only `eda.*` queries with `Object.freeze(JSON.parse(<double-json>))`
  parameter binding. Agent inputs can never become JS code.
- **No cross-track drift**: `auto` still recommends `native` (V4.1.118+). Once a
  `Target(transport="gateway", session_id=windowId, connection_epoch=...)` is
  bound, disconnects or window reconnects raise `BRIDGE_DISCONNECTED` and never
  fall back to `native` or `offline`.
- **Conservative write gate**: Because Gateway persistence barriers and atomic
  target binding are uncertified on live V3.2+/web hosts, every design write,
  preview, save/reload, routing-history, and fabrication-export call against a
  Gateway binding returns `UNSUPPORTED_CAPABILITY` even in `controlled_write`
  mode with `confirm=true`.

## Threat model and residual limits

- Fixed subprocess args, shell=False, bounded resources, redacted diagnostics;
  stdout is MCP frames only. Workspace paths reject traversal/UNC/device/ADS,
  symlinks and Windows reparse ancestors. No configuration/permission changes.
- This is not an OS sandbox against hostile same-user filesystem handle swaps,
  malicious configured executables or arbitrary shell access outside this API.
- Native API has no revision-CAS/transaction. Local locks plus snapshots protect
  ordinary drift, not external writers racing the last check: quiesce GUI/other
  agents before writing. Undo is not a transaction or rollback guarantee.
- Fences/plans are process-local. Restarting must not be used as outcome recovery;
  investigate actual state before intentionally creating a fresh baseline.
- Only local workspace-contained folder persistence is certified. Cloud, other
  builds/platforms, full positional schemas and complete PCB reads remain gaps.
- On the optional Gateway track, the official extension's `"easyeda-bridge"`
  handshake string is not strong authentication: another process on the same
  host can still connect to `ws://127.0.0.1:<port>/eda`. The bridge mitigates
  remote/browser CSRF via loopback-only bind, Host/Origin checks, single-session
  Bearer auth on HTTP control endpoints, and zero file/shell capabilities, but
  same-host untrusted processes remain a residual risk.

Stable errors include READ_ONLY_MODE, CONFIRMATION_REQUIRED, STALE_PREVIEW,
UNSUPPORTED_CAPABILITY, TARGET_MISMATCH, SOURCE_CHANGED, UNSAVED_CHANGES,
BRIDGE_DISCONNECTED, AMBIGUOUS_SESSION, OUTCOME_UNKNOWN, PERSISTENCE_UNVERIFIED,
CHECK_ERROR, RESULT_TOO_LARGE and PATH_ESCAPE.
