# Tool inventory — 0.1.0 / controlled subset

23 tools and two resources. Default mode is read_only; registration never proves
host capability. Exact measured Windows native profile: 4.1.128.eafc08c8.

| Tool | Contract |
|---|---|
| `easyeda_detect_environment` | Passive candidate build/hash, no executable launch |
| `easyeda_get_capabilities` | Mode, supported scopes, unsupported actions, descriptor operations; no automatic live launch |
| `easyeda_list_sessions` | Explicit offline/native/gateway transport; native child needs `EASYEDA_MCP_NATIVE_MCP=1`; gateway connects to loopback bridge (`49620–49629` or `EASYEDA_MCP_GATEWAY_URL`) or spawns pinned built-in Node Bridge with explicit `EASYEDA_MCP_TRANSPORT=gateway` + `EASYEDA_MCP_GATEWAY_SPAWN=1`; never opens a project |
| `easyeda_list_documents` | Enumerated session, document/project identities; never activates a page |
| `easyeda_bind_target` | Exact session/document/project; opaque binding, observed local path and epoch |
| `easyeda_search_docs` | Bounded validated query; official --search, pagination |
| `easyeda_get_api_doc` | Targeted class/type and optional API method; actual class-name/method-name flags |
| `easyeda_inspect_project` | Offline manifest/index, scoped native schematic snapshot, or live PCB project/layer/outline/copper/parity summary |
| `easyeda_inspect_document` | Offline entities/opaque provenance, current-page schematic Source components, or live PCB components/pads/layers/outline/copper/parity; bounded pages |
| `easyeda_inspect_pins` | Exact component; native schematic Source geometry, native PCB component pads + connected copper, or incomplete offline static declarations |
| `easyeda_inspect_pcb_pad_neighborhood` | Bounded local spatial window around one PCB pad (`radius_mm` default `2.0`, max `20.0`), returning distance-sorted neighbor pads (paginated) and nearby tracks/vias/board-outline summaries |
| `easyeda_inspect_pcb_open_connections` | Pure read-only unrouted PCB ratline/open-connection diagnostics (`net`, `from_pad`, `to_pad`, `manhattan_mm`, `corridor_foreign_nets`, `requires_via_hint`), combining native `eda.pcb_Document.getRatlines`, geometric MST connectivity, and optional `eda.pcb_Drc.checkDetailed` `No Connection` cross-check |
| `easyeda_get_pcb_routing_history` | Read-only view of the append-only immutable session routing history (`current_state_id`, `states[]`), active session-tracked copper by net, and protected pre-existing copper counts |
| `easyeda_search_library` | Native bounded search, records actual device/library references; no place/install |
| `easyeda_inspect_library_device` | Previously searched device in same session; actual device, symbol geometry, and `placement_eligibility` for single-part schematic placement |
| `easyeda_query_schematic_nets` | Only official eda.sch_Netlist; page/Unique ID/subpart/pin association, no inferred networks |
| `easyeda_check_design` | Detailed same-target/revision native schematic DRC (`sch_Drc.check`) or native PCB DRC (`pcb_Drc.checkDetailed`); offline unavailable |
| `easyeda_compare_designs` | Workspace-contained saved projects, bounded semantic/static-network/opaque comparison; authoritative=false |
| `easyeda_review_design` | Schematic scoped expectations + DRC + Delta, or native PCB DRC + cross-document schematic-to-PCB netlist parity + optional expectations + Delta |
| `easyeda_preview_change` | binding + strict ChangeOperation; no write; returns preview/digest/revision/hash/epoch/expiry and full expected differences |
| `easyeda_apply_change` | binding + preview_id + target_digest + base_revision + **strict boolean confirm=true**, controlled_write only |
| `easyeda_save_and_verify` | Same request/confirmation; known applied preview only; explicit save/disk+canvas waits/reload/fresh whole-project atoms |
| `easyeda_build_fabrication_package` | `effect=artifact_write` (allowed in `read_only`, zero source mutation); exports native PCB Gerber/Excellon drill/BOM/CPL (+ optional STEP) into sandboxed `EASYEDA_MCP_ARTIFACT_ROOT`, runs native PCB DRC + schematic-PCB parity gates, independently validates all exported artifacts, and atomically publishes a per-file SHA-256 `manifest.json` (`verified` vs strictly isolated `diagnostic_only`) |

## ChangeOperation

Enabled schematic actions:

```json
{"action":"set_component_properties","component_id":"<real id>","properties":{"Value":"12k"}}
```

```json
{"action":"move_component","component_id":"<real disconnected id>","x":310,"y":110}
```

```json
{"action":"place_component","library_uuid":"<searched library uuid>","device_uuid":"<searched device uuid>","x":440,"y":220,"rotation":90,"mirror":false,"designator":"SW1","properties":{"Value":"LIVE_SW"}}
```

```json
{"action":"connect_pins","from_pin":{"component_id":"<c1>","pin":"2","page":"<page>"},"to_pin":{"component_id":"<c2>","pin":"1","page":"<page>"},"net":"NET_SW_LINK","strategy":"auto","waypoints":[[120,140],[180,140]]}
```

Enabled PCB actions (bound `document_kind="PCB"`):

```json
{"action":"move_pcb_component","component_id":"<unlocked unconnected PCB id>","x":25.4,"y":25.4,"unit":"mm","rotation":90,"layer":"bottom"}
```

```json
{"action":"sync_schematic_to_pcb"}
```

```json
{"action":"route_pcb_net","net":"MCP_TEST","advice":{"allowed_layers":["top","bottom"],"track_width_mm":0.254,"clearance_mm":0.2032,"work_budget":25000},"verify_mode":"refuse","commit":true}
```

```json
{"action":"pour_pcb_copper","net":"GND","layer":"bottom","inset_mm":0.5,"fill_method":"solid","preserve_silos":false,"verify_mode":"refuse","commit":true}
```

```json
{"action":"rip_pcb_net","net":"MCP_TEST","include_pours":true}
```

```json
{"action":"rollback_routing_state","state_id":"rt-0001"}
```

PCB coordinates use native **`mil`** (`1 mil = 0.0254 mm` exact `Decimal`; `"mm"`
input is converted via exact `Decimal` and both representations are reported).
`move_pcb_component` refuses locked components, refuses components with connected
copper tracks/arcs/vias, validates closed board-outline containment when present,
and verifies predicted pad coordinates/layers plus whole-project `.epcb2` atoms.
`sync_schematic_to_pcb` requires a fresh disk-hash-verified authoritative
`eda.sch_Netlist` read for the project, runs headless popup-free
`eda.pcb_Document.importChanges(schematicUuid, true)`, preserves matched component
poses and copper/outline primitives, and verifies full post-sync parity plus fresh
`.epcb2` `COMPONENT`/`ATTR`/`PAD_NET` and imported library scopes.
`route_pcb_net` plans a deterministic bounded-budget (`work_budget`) 2-layer
orthogonal/45° A* route honoring closed board-outline margin, via-in-pad guard,
foreign obstacles, and strong-typed `advice` (`preferred_layer`, `allowed_layers`,
`avoid_regions`, `via_cost`, `track_width_mm`, `clearance_mm`, `via_diameter_mm`,
`via_hole_mm`, `board_margin_mm`, `grid_step_mm`, `allow_45_degree`, `work_budget`).
Planning failures return `ROUTING_STUCK` with a structured `stuck_report`
(`reason_code`, `blocker_nets`, `blocker_objects`, `congested_region_mm`,
`constraints`, `suggested_next_steps`). Under default `verify_mode="refuse"`,
apply runs native `eda.pcb_Drc.checkDetailed` baseline Delta and immediately rolls
back created copper if any new violation appears (`DRC_REFUSED` + `stuck_report`).
`commit=false` executes a live dry-run DRC check and unconditionally rolls back.
`pour_pcb_copper` creates and headlessly rebuilds (`rebuildCopperRegionsByLayer`)
a Top/Bottom copper pour inside the inset board outline or explicit `polygon_mm`
with the same DRC Delta refuse/rollback and `commit=false` dry-run semantics.
`rip_pcb_net` and `rollback_routing_state` operate strictly on session-tracked
copper in the append-only immutable `RoutingHistory` (`rt-0000`..`rt-NNNN`) and
never delete or modify pre-existing or locked board copper.

Coordinates are native **0.01 inch** (`yAxisDirection="up"`). Move requires real
nonempty pin membership and does not reroute connected pins. `place_component`
requires in-session library search/readback (`library_uuid` + `device_uuid`),
single-part electrical component eligibility (`symbol.type == 2`), orthogonal
rotation (`0/90/180/270`), collision-free predicted pins, and provenance-bound
verification of any newly imported `DEVICE`/`SYMBOL`/`FOOTPRINT` library copies.
`connect_pins` resolves real pin endpoints from `SCH_SourcePin.getGeometry` (never
accepting guessed pin coordinates), rejects nonexistent pins, cross-page/multi-part/
duplicate-pin ambiguity, conflicting existing nets, and anonymous `$...` nets,
supports `strategy` in `auto | wire | net_label` (plus optional orthogonal
`waypoints` for `wire`), verifies exact `WIRE`/`LINE`/`ATTR(NET)` atoms on disk,
and verifies authoritative same-net electrical connectivity via `eda.sch_Netlist`.

All four actions require direct native up-axis single-part storage and a certified
local folder-path/project identity; opaque target storage or multipart/group
propagation is unsupported. Properties are merged into the current effective
business table, preserving reserved library/identity fields. The Source API writes
the whole table and may materialize inherited nulls/create target ATTR atoms: the
preview discloses these.

No independent generic save/reload/solver/order-upload tool is exposed. Unknown
operation fields and irrelevant fields for the chosen action are forbidden, never
forwarded to JavaScript. `easyeda_build_fabrication_package` uses strict boolean
flags (`include_step`, `allow_diagnostic_on_check_failure`) and only writes into
the sandboxed artifact root after full-project SHA-256 and unsaved-change checks.

## Native and Gateway wire boundaries

Actual vendor MCP advertises lceda-pro.help/discover/call, not our domain names.
The parent privately translates fixed operation templates; none of those generic
upstream commands, `code`, `code_file`, arbitrary method/path or argv is an agent
parameter. Runtime build, descriptor shapes and target are checked. Native panel
engineering reads and vendor black-box autorouting (`submit_routing_job`) remain unsupported.

On the optional V2 Gateway track (`transport="gateway"`), the Python transport
compiles only closed, audited read-only `eda.*` templates (`gateway_templates.py`)
with double-JSON-encoded `Object.freeze(JSON.parse(...))` parameter binding and
forwards them exclusively over loopback (`127.0.0.1:49620–49629`) to the pinned
zero-dependency Node Bridge (`MCP/EasyEDA/bridge/server.mjs`) with single-session
Bearer auth. All Gateway design writes (`preview_change`, `apply_change`),
`save_and_verify`, `get_pcb_routing_history`, and `build_fabrication_package`
return `UNSUPPORTED_CAPABILITY` even in `controlled_write` mode with `confirm=true`.
Targets never drift or fall back across `native`, `gateway`, and `offline`.

Resources:

- `easyeda://capabilities`: configured mode and measured-scope limitations.
- `easyeda://agent-instructions`: authority/safety/progressive workflow index.

## Outcomes and stable errors

Errors are bounded objects, without raw child stderr or design payloads:

```json
{"ok":false,"error":{"code":"UNSUPPORTED_CAPABILITY","message":"..."}}
```

Unknown top-level fields are MCP tool errors before SDK coercion. `confirm="true"`
or `confirm=1` is not approval. Preview operation models also forbid unknown keys.
READ_ONLY_MODE, CONFIRMATION_REQUIRED, STALE_PREVIEW, TARGET_MISMATCH and
SOURCE_CHANGED are prewrite rejections. A write timeout/disconnect becomes
OUTCOME_UNKNOWN and blocks all subsequent server writes, including queued other
documents and save/reload; it is never retried. Unsettled known changes fence other
edits in the same project so full-project baselines cannot overlap. Barrier/reload/fresh
mismatch becomes PERSISTENCE_UNVERIFIED, not ok=true. Fences/plans are process-local
and restarting is not a recovery/approval mechanism.

Engineering states are passed/findings/check_error/incomplete/unavailable;
endpoint states matched/wrong_net/missing_endpoint/ambiguous_endpoint. Truncation,
pagination, missing checks or unusable Delta baseline never produce a pass.
Persistence output separately reports execution/verification/persistence and
engineering_check_status; successful persistence does not imply DRC passed.
