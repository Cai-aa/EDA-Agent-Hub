# PCB observation, DRC Delta, layout move & schematic-PCB sync

## 1. Native read-only PCB inspection (4.1.128 certified)

Bind the exact PCB document (`document_kind="PCB"`) without activating tabs implicitly.
Pure reads run `dmt_EditorControl.waitForDocumentReady` and leave project disk hashes
unchanged:

- `easyeda_inspect_project`: layer counts, board outline bbox/polygon summary,
  component/pad/track/via/net counts, and schematic-to-PCB parity status.
- `easyeda_inspect_document`: paginated components (`primitiveId`, `designator`,
  `uniqueId`, `footprint`, `x`/`y` in native `mil` + exact `Decimal` `mm`, `rotation`,
  `layer`, `locked`, `connected_copper_count`), paginated pads, active layers,
  layer-11 board outline summary, copper summary, and `schematic_parity`.
- `easyeda_inspect_pins(binding_id, component_id)`: real component pads via
  `pcb_PrimitiveComponent.getAllPinsByPrimitiveId` (accepts `primitiveId` or unique
  `designator`), including `getConnectedPrimitives(false)`.
- `easyeda_inspect_pcb_pad_neighborhood`: high-signal bounded local spatial window
  around one pad (specify `component_id` + `pad_number`, or `pad_primitive_id`;
  `radius_mm` default `2.0`, max `20.0`). Returns distance-sorted paginated neighbor
  pads (same/different net & layer), nearby tracks/vias summaries, and board outline
  edge distance — avoiding full-board context dumps.
- `easyeda_check_design` & `easyeda_review_design`: native `eda.pcb_Drc.checkDetailed({includeGroups:true})`
  plus Baseline Delta (normalizing volatile `globalIndex`) and cross-document
  schematic-to-PCB parity. Truncated/incomplete/`INCOMPLETE_RESULT` checks never pass.

## 2. Cross-document schematic-to-PCB parity

`eda.sch_Netlist.getNetlist('JLCEDA')` only runs when a schematic page is active.
To evaluate per-pin schematic-to-PCB parity without silently switching tabs:

1. Call `easyeda_query_schematic_nets` while bound to the schematic page (this
   captures the authoritative netlist bound to the current `.esch2`/`.ecfg` disk SHA-256).
2. Switch to the PCB document and call `easyeda_inspect_document` /
   `easyeda_review_design` (or pass explicit `schematic_netlist`). If schematic files
   changed on disk since capture, parity is honestly reported unavailable/stale rather
   than inferred from offline files.

## 3. Controlled PCB writes (`controlled_write` + `confirm=true`)

Both actions follow `easyeda_preview_change` → `easyeda_apply_change(confirm=true)` →
`easyeda_save_and_verify` (`pcb_Document.save()` → `sch_SourceDocument.waitForPersistReady`
+ `getPersistState` → protected PCB tab reload → uncached PCB + whole-project `.epcb2`
atom verification):

- **`move_pcb_component`**: moves/rotates/flips (`layer`: `1`/`"top"` or `2`/`"bottom"`)
  an **unlocked, unconnected** PCB component. Supports `unit: "mil" | "mm"` (exact
  `Decimal("0.0254")`). Enforces locked-component refusal, connected-copper refusal,
  and closed board-outline containment.
- **`sync_schematic_to_pcb`**: runs headless popup-free
  `eda.pcb_Document.importChanges(schematicUuid, true)` gated by a fresh authoritative
  schematic netlist. Previews exact missing/extra components and pad net diffs,
  preserves existing matched component poses & copper/outlines, and verifies 100%
  post-sync parity plus fresh `.epcb2` `COMPONENT`/`ATTR`/`PAD_NET` and library scopes.

## 4. Offline & closed scope

Offline `.epcb2` reads remain `authoritative=false` (keyed `PAD_NET` parsed, unknowns
opaque). Moving locked or copper-connected PCB footprints, drawing/modifying copper
tracks/vias/pours, autorouting, and manufacturing exports remain `UNSUPPORTED_CAPABILITY`.
Never use GUI clicking, raw JS, or shell fallbacks.
