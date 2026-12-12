# V1 controlled current-project edits

Default read_only denies every apply/save even with confirm=true. The operator
must explicitly configure controlled_write and native MCP opt-in. Capability
baseline is fully probed V4.1.118+; only the measured 4.1.128 profile is accepted.
A local folder project must be inside the configured workspace.

1. Bind the exact active schematic page and read real component IDs/pins (and for
   `place_component`, first call `easyeda_search_library` and
   `easyeda_inspect_library_device` in the same session to obtain verified
   `library_uuid`/`device_uuid` and `placement_eligibility.eligible == true`).
2. Preview one certified schematic or PCB operation:
   - Schematic (`document_kind="SCH_PAGE"`):
     - `set_component_properties` (bounded business properties only; reserved fields immutable)
     - `move_component` (unconnected single-part component only, x/y in 0.01-inch units)
     - `place_component` (single-part electrical component from in-session library
       readback, x/y in 0.01-inch units, rotation 0/90/180/270, optional mirror/designator/properties)
     - `connect_pins` (same-page real pin endpoints by `component_id` + `pin` + optional
       `unit`/`page`; never guess pin coordinates; optional `net`, `strategy` in
       `auto|wire|net_label`, and orthogonal `waypoints` for `wire`)
   - PCB (`document_kind="PCB"`):
     - `move_pcb_component` (unlocked, unconnected PCB component; `x`/`y` in `mil` or `mm`,
       optional `rotation` degrees CCW, optional `layer` `1`/`2`/`"top"`/`"bottom"`;
       refuses locked components, connected copper, and points outside closed board outline)
     - `sync_schematic_to_pcb` (headless `pcb_Document.importChanges(schematicUuid, true)`;
       requires a fresh disk-hash-verified `easyeda_query_schematic_nets` read first)
     - `route_pcb_net` (deterministic bounded-budget 2-layer A* router with optional
       `from_pad`/`to_pad`, strong-typed `advice`, `verify_mode="refuse"` DRC Delta
       auto-rollback, `commit=false` dry-run, and structured `stuck_report`)
     - `pour_pcb_copper` (headless `pcb_PrimitivePour.create` + `rebuildCopperRegionsByLayer`
       on Top/Bottom layer inside inset board outline or `polygon_mm`, with DRC Delta
       refuse/rollback and `commit=false` dry-run)
     - `rip_pcb_net` & `rollback_routing_state` (rip session-created copper by net or
       roll back to any immutable `state_id` in `RoutingHistory`; strictly refuses
       deleting or modifying pre-existing/locked copper)
   Preserve returned preview_id, target_digest, base_revision, operations_hash,
   epoch, expiry and expected differences (including inherited-property
   materialization, expected placed pins/library import categories, or planned
   wire routes and target net). Preview never writes and is not approval.
   Direct native up-axis single-part storage and the measured canonical folder
   identity must match; opaque target storage or multipart propagation is refused.
3. Apply with the same binding/preview/digest/revision and strict boolean
   confirm=true. It directly edits the current project; no separate approval
   system and no copy-only restriction applies. Expired/consumed/tampered plans,
   changed target/page/revision/epoch or another pending write are rejected.
4. Apply success is not saved success. Submit save_and_verify with the same
   fields and confirmation. Require explicit save, official disk and canvas waits,
   protected tab reload, uncached Source/netlist and whole-project atom checks
   (including provenance-bound library copies for `place_component`, and official
   `SCH_Netlist` same-net verification for `connect_pins`).
5. Report execution, verification, persistence and engineering checks separately.
   Request a current review/Delta if engineering checks are needed; save verification
   itself does not certify DRC or manufacture.

Connected movement (schematic or PCB with attached copper), locked PCB movement,
cross-page wiring, multi-part placement/wiring, merging conflicting existing nets,
connecting to anonymous `$...` auto-nets, vendor black-box autorouting
(`submit_routing_job`), and inner-layer/4+-layer routing remain
UNSUPPORTED_CAPABILITY. Never use raw JS/GUI/shell or another transport as fallback.

Timeout/disconnection means OUTCOME_UNKNOWN, no automatic retry and a document
server-wide write fence, including queued other-document requests and save/reload.
Failed barriers/readback mean PERSISTENCE_UNVERIFIED, not a partial
success claim. Fences are process-local: restarting is not recovery. Investigate
actual project state before intentionally establishing a fresh baseline. Quiesce
GUI/other writers: native APIs have no revision-CAS transaction, and undo is not
rollback. Do not continue after a stale/unavailable project merely by guessing IDs.
