# V1 controlled current-project edits

Default read_only denies every apply/save even with confirm=true. The operator
must explicitly configure controlled_write and native MCP opt-in. Capability
baseline is fully probed V4.1.118+; only the measured 4.1.128 profile is accepted.
A local folder project must be inside the configured workspace.

1. Bind the exact active schematic page and read real component IDs/pins.
2. Preview one set_component_properties operation (business properties only) or
   move_component (unconnected component only, x/y in 0.01-inch units). Preserve
   returned preview_id, target_digest, base_revision, operations_hash, epoch,
   expiry and expected differences, including inherited-property materialization.
   Preview never writes and is not approval.
   Direct native up-axis single-part storage and the measured canonical folder
   identity must match; opaque target storage or multipart propagation is refused.
3. Apply with the same binding/preview/digest/revision and strict boolean
   confirm=true. It directly edits the current project; no separate approval
   system and no copy-only restriction applies. Expired/consumed/tampered plans,
   changed target/page/revision/epoch or another pending write are rejected.
4. Apply success is not saved success. Submit save_and_verify with the same
   fields and confirmation. Require explicit save, official disk and canvas waits,
   protected tab reload, uncached Source/netlist and whole-project atom checks.
5. Report execution, verification, persistence and engineering checks separately.
   Request a current review/Delta if engineering checks are needed; save verification
   itself does not certify DRC or manufacture.

Placement and connect_pins remain UNSUPPORTED_CAPABILITY: full library pin-pad /
allocation / wiring atom planning is not certified. Connected movement does not
silently reroute wires. Never use raw JS/GUI/shell or another transport as fallback.

Timeout/disconnection means OUTCOME_UNKNOWN, no automatic retry and a document
server-wide write fence, including queued other-document requests and save/reload.
Failed barriers/readback mean PERSISTENCE_UNVERIFIED, not a partial
success claim. Fences are process-local: restarting is not recovery. Investigate
actual project state before intentionally establishing a fresh baseline. Quiesce
GUI/other writers: native APIs have no revision-CAS transaction, and undo is not
rollback. Do not continue after a stale/unavailable project merely by guessing IDs.
