# Fabrication package workflow (`easyeda_build_fabrication_package`)

`easyeda_build_fabrication_package` produces a locally verified manufacturing
handoff from a bound native **JLCEDA Pro 4.1.128.eafc08c8** PCB document.
Its effect is `artifact_write` (distinct from `design_write`): it may run in
`read_only` mode, writes **only** inside the sandboxed `EASYEDA_MCP_ARTIFACT_ROOT`
(or a safe workspace artifact subdirectory, never overlapping the source project),
and verifies full-project SHA-256 disk hash invariance before and after export.

## Prerequisites & 5-gate sequence

1. **Bind & capture schematic netlist (if schematic-linked)**:
   - On the schematic page, run `easyeda_query_schematic_nets(binding_id)` so the
     server holds a fresh disk-hash-verified authoritative `eda.sch_Netlist`.
   - Switch to and bind the PCB document (`document_kind == "PCB"`).
2. **Saved-revision & unsaved-dirty check**:
   - The project must be a local folder project with clean `getPersistState`
     (`isFolder=true`, `pendingDocs=[]`, `pendingManifest=false`) and live PCB
     components/pad nets matching saved `.epcb2` on disk (`UNSAVED_CHANGES`
     blocks export).
3. **Native check gate**:
   - `eda.pcb_Drc.checkDetailed({includeGroups: true})` must return
     `status="passed"` with `complete=true` (any violation, failed rule, or
     `INCOMPLETE_RESULT` blocks `verified` publishing).
   - Schematic-to-PCB netlist parity must be `status="matched"` whenever the
     board is associated with a schematic.
   - To inspect exported files despite a check failure, pass strict boolean
     `allow_diagnostic_on_check_failure=true`. Output is strictly isolated under
     `<package_name>__diagnostic_only` / `diagnostic-*` with
     `package_status="diagnostic_only"` and `fabrication_ready=false`.
4. **Headless export, safe unzip & independent Python validation**:
   - Exports Gerber + Excellon drill zip (`getGerberFile`, `mm`, `4:5`), BOM
     (`getBomFile`, measured UTF-16LE BOM + tab-separated), Pick-and-Place CPL
     (`getPickAndPlaceFile`, `mm`, UTF-16LE BOM + tab-separated), and optional
     3D STEP (`include_step=true`, `get3DFile`) into a private `.staging-*` dir.
   - Enforces Zip-Slip, symlink, entry-count, decompressed-size, and compression
     ratio guards before unpacking.
   - Independently validates RS-274X Gerber syntax (`%FS`, `%MO`, `%ADD`, `G36`/`G37`,
     `M02*`, core layers, board outline vs PCB snapshot, `legitimate_empty_layer`),
     Excellon drill files (`METRIC`/`INCH`, `T01C...`, `M30`, PTH/NPTH counts with
     via-subset dedup, pure-SMD zero-drill handling), BOM (grouped designators,
     DNP `Add into BOM=no` exclusion, PCB cross-check), and CPL (layer, rotation,
     reference coordinate, and board-outline containment).
5. **Hashed `manifest.json` & atomic publish**:
   - Computes exact byte sizes and SHA-256 hashes for every delivered file in
     `manifest.json`, re-verifies zero source project disk drift (`SOURCE_CHANGED`),
     and atomically moves staging to the final directory via `os.replace`. Any
     failure removes staging so no partial directory remains.

## Explicit boundaries & non-claims

- **Never calls ordering or upload APIs** (`place*Order`, `get*OrderUrl`) and
  never calls private-deployment-only `getManufactureData()`.
- **Local validation is not manufacturer sign-off**: it does NOT replace factory
  DFM review, impedance/stackup verification, supply-chain procurement, or human
  engineering sign-off.
- Automated PCB copper routing/pour, native panel reads/writes, and Gateway/Node
  remain unsupported (`UNSUPPORTED_CAPABILITY`).
