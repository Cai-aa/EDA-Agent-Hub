# Offline project inspection and semantic comparison

Accept only workspace-local native folder projects: a .eprj3 JSON manifest inside
its directory, or historical .eprj3 fixture directories. No archive extraction, encrypted
container decoding, Standard JSON conversion or source writeback. Enumerate the
project/session and bind the exact DOCHEAD document before inspection.

Use inspect_project for manifest/revision/coverage. Inspect_document and
inspect_pins paginate. Unknown records retain raw payload and provenance; native
positional fields are opaque until certified. Real 4.1.128 header||object records,
DOCHEAD uuid/docType, tombstones, schematic LINE geometry and keyed PCB PAD_NET
are measured; this is not full vendor-format coverage. The older fixture-1 arrays
are a separate self-owned test dialect. Unknown writer builds, inherited library
values and uncertified coordinate scales reduce completeness.

Compare two directories with easyeda_compare_designs. Match by scoped stable ID,
then unambiguous reference or component/pin/unit identity. Inspect ambiguous
matches instead of pairing by proximity. Property/geometry/static-network/opaque
changes have distinct meanings. Record order and endpoint membership order are
not physical ECOs. A changed revision with no recognized semantic changes can
still mean byte reorder or unsupported data; check completeness before concluding.

SOURCE_CHANGED means discard the report and obtain a stable saved input, not
continue with cached partial data. RESULT_TOO_LARGE means narrow the project or
query; never silently sample a project and call it fully checked. All outputs
are authoritative=false; no inferred NC, real connectivity or native DRC pass.
