# Saved project format: measured subset and conservative limits

## Native folder layout

A real folder project contains exactly one `.eprj3` **JSON manifest file**. Its
containing directory need not end in .eprj3. `project_path` accepts that manifest
path, its directory, and historical named fixture directories. Everything remains
inside EASYEDA_MCP_WORKSPACE; archives, encrypted containers and Standard JSON
are unsupported. Discovery without a project argument stays one-level/bounded;
pass an explicit manifest/project path for a normally named native folder.

Measured files include `sch/<schematic>/<page>.esch2`, schematic `.ecfg`,
`pcb/<name>.epcb2`, `panel/<name>.epan2`. All files, including unparsed assets and
the JSON manifest, are included in sorted size/path/content SHA-256 revisions.

## Real native record grammar

4.1.128 writes a stream of document segments:

```text
{"type":"DOCHEAD","ticket":6}||{"docType":"SCH_PAGE","uuid":"page","client":"client","editVersion":"4.1.128"}|
{"type":"COMPONENT","ticket":7,"id":"component"}||{"partId":"part","x":100,"y":100,"rotation":0,"isMirror":false,"attrs":{},"yAxisDirection":"up"}|
{"type":"ATTR","ticket":8,"id":"deleted-attribute"}|||
```

`||` separates two JSON values; `|` + LF terminates a record. Parsing the first JSON
value before the delimiter avoids breaking payload strings containing pipes.
Native saved `.epan2/.epcb2/.ecfg` were also observed with the last **complete JSON
record lacking its final pipe/newline**. This EOF case is accepted; partial JSON or
an unterminated middle record is not.

- DOCHEAD has **no outer id**. Its payload uuid gives scope; docType is a separate
  domain identity. Do not confuse document version (often timestamp/source version)
  with editVersion (writer build).
- Outer id is preserved, not constrained to random hex: singleton names, compound
  IDs and JSON-array-string keyed IDs occur. Doc UUIDs may contain `_$`, `~`, `@`.
- Empty payload is a **deletion atom**, not an empty component or malformed JSON.
  It retains raw provenance and is excluded from live semantic entities.
- Header metadata/tickets remain in raw records. Duplicate scoped IDs/history
  requiring a full consistency resolver are rejected rather than arbitrarily
  selecting a clock winner. This parser is not a CRDT merge engine.
- Duplicate JSON keys, nonfinite/excessive coordinates, duplicate document IDs,
  record-before-DOCHEAD and malformed/truncated JSON fail closed.

## Measured semantics (editVersion 4.1.128)

- COMPONENT/ATTR/PIN object data retain properties and actual header IDs.
  Component partId is subpart identity. ATTR Designator is a static reference;
  ATTR parentId is **not always a component** (it may identify PIN, PART, WIRE...).
  Symbol-pin ATTR data is not automatically promoted to schematic endpoints.
- Native schematic coordinates are **0.01 inch** (0.254 mm per unit), documented
  by TSchBase. COMPONENT/PIN/ATTR and measured LINE endpoint geometry normalize to
  mm strings. yAxisDirection `up` is retained as y_up; absent/other marker is the
  documented native down convention. No silent Y flip or origin relocation.
- LINE startX/startY/endX/endY become a two-point geometric polyline. A LINE being
  visually adjacent to a pin is never interpreted as actual electrical connection.
- ATTR key `NET` supplies only a static declared network.
- PCB PAD_NET uses the documented **outer id string**
  `["PAD_NET",componentId,padNumber,localPadId]`; those identities do not also live
  in the payload. `padNet` is a static declared net. Malformed/unrecognized keyed
  layouts remain opaque. Local pad ID is not treated as a standalone global ID.
- Nullable attribute positions/rotation are normal native data, not invalid
  numbers. Component attrs may contain per-key JSON strings or null inheritance;
  they are preserved without pretending to resolve all library inheritance.

Unknown types (including many PCB rules/layers/shapes), unknown writer builds and
uncertified positional payloads are retained **opaque** with complete raw content,
file/line/scope/type and SHA-256. PCB geometry units are not inferred from the
schematic domain. Full vendor/library/positional schemas are **not certified**;
real fixture snapshots intentionally remain incomplete.

The sanitized `native-4.1.128.eprj3` fixture came from disposable native sessions:
three schematic resistors, real Source pin endpoints connected as MCP_TEST,
a PCB footprint and panel. Title-block/user/blob data were removed; selected
metadata was replaced. It is a minimal format/integration specimen, not a customer
project or a full redistributable vendor library. See fixture PROVENANCE.md.

## Historical self-owned fixture dialect

The old fixture-1 arrays remain supported for regression testing:

```json
["DOCHEAD", {"id":"page-a", "format_version":"fixture-1"}]
["COMPONENT", {"id":"c1", "reference":"R1", "unit_id":"1", "x":1, "y":2, "unit":"mm", "origin":"document", "axis":"y_up"}]
```

They are **not the actual 4.1.128 wire format**. `[TYPE,object]` has an intentionally
small semantic schema; `[TYPE,"id",...]` and native `header||[...]` positional
layouts remain opaque. No vendor positional slot meanings were inferred from a
self-owned fixture. Without a verified ID, legacy segments use ordinal scopes.

## Diff and revisions

Stable IDs match within relative-file/document/type scope; unambiguous scoped
reference/component/pin/unit fallbacks come next. Nonunique fallbacks are ambiguous,
not proximity matches. Property/identity/geometry/static-network/opaque differences
remain separate. Entity and endpoint membership reorder is not an ECO. Header
clock changes alone do not change recognized engineering entities; opaque changes
may conservatively include writer metadata noise. Empty subset diff is not proof
of complete electrical equivalence.

Read-before/after manifests and cross-project checks reject ordinary input drift
with SOURCE_CHANGED. No mixed-revision engineering result or parse cache is used.
Defaults: 256,000 bytes/line, 16 MB/file, 64 MB/project, 100,000 records, 500 files/
bounded directories and depth 32. Result overflow is RESULT_TOO_LARGE, never silent
sampling. Offline APIs never write source; outputs are source=offline_records,
authoritative=false, not native connectivity or DRC/NC certification.

These filesystem checks are not an OS-level defense against a same-user attacker
swapping directory handles; stronger isolation is needed for that threat.
