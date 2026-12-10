# Offline record coverage and limits

## Input and evidence

A `.eprj3` directory, confined to `EASYEDA_MCP_WORKSPACE`, containing line-oriented
UTF-8 `.esch2`, `.epcb2`, `.epan2` documents. One JSON array per nonblank line; the
first item is the record type. A final valid JSON line need not end in newline;
truncated JSON is rejected. DOCHEAD is required before other records and starts
a new scope. Empty/non-record JSON, duplicate JSON keys, nonfinite numbers and
duplicate scoped entity/document IDs are rejected with CHECK_ERROR.

This is **not** an archive importer, complete proprietary schema reverse-engineer,
Standard JSON reader, encrypted project decoder or design writer. Every result
is `source=offline_records`, `authoritative=false`. Complete means coverage of the
recognized subset, never native connectivity or native DRC certification.

## Fixture-verified semantic subset

Self-owned test schema `fixture-1` (not a vendor format-version declaration):

```json
["DOCHEAD", {"id":"page-a", "format_version":"fixture-1"}]
["COMPONENT", {"id":"c1", "reference":"R1", "unit_id":"1", "properties":{"value":"10k"}}]
["PIN", {"id":"p1", "component":"c1", "pin":"1", "unit_id":"1", "net":"VCC"}]
```

Known record labels: DOCHEAD, COMPONENT, PIN, WIRE, NET, ATTR, PAD, TRACK, VIA,
BOARD, PANEL. For a `[TYPE, object]` payload, `id`/`uuid` gives stable identity;
page/reference/component/pin/unit_id are identity properties. x/y/width/height/
rotation/points/unit/origin/axis are geometry. net/net_name/endpoints are static
network declarations; remaining payload properties are preserved as properties.
This is intentionally conservative: actual vendor positional field meanings are
**not inferred from this self-owned example**.

- Unknown types retain full parsed raw content, file/line/scope/type and raw line
  SHA-256 as **opaque**, marking coverage incomplete.
- Known types with positional arrays (e.g. `["COMPONENT","id",...]`) are also
  **opaque**, not mis-decoded with guessed field offsets.
- An unverified/missing DOCHEAD format version marks the whole snapshot incomplete.
- Without an explicit header ID a segment receives an ordinal scope; reorder
  equivalence across such unknown segments is not guaranteed.
- Explicit mm/mil/in coordinates normalize via Decimal strings to mm; raw or
  missing scale is retained and marks geometry incomplete. Origin and axis are
  retained, never silently transformed. Rotation is numeric, not unit-converted.
- No pin-net inference from line intersections, anchors or coordinates; unknown
  connectivity stays unknown, not NC.

## Diff

Within `(relative file, DOCHEAD scope, record type)`, stable IDs match first.
Unmatched components may match by scoped reference+unit; pins/pads require
component+pin+unit. Nonunique fallback groups yield `ambiguous`. Stable-ID changes
alone do not create property edits after an unambiguous fallback match. Scope
identity includes page/document, preventing repeated R1/1 in another page/unit
from being silently paired.

Property/geometry/identity/static-network differences are separate. Endpoint
membership order is normalized, and reordering entities/unknown records in a
segment does not create false changes. Unknown raw content changes are reported
only as opaque changes. A semantically empty diff with incomplete coverage is
**not proof of complete electrical equivalence**.

## Revision and resource protection

All files (including unparsed assets) have size/path/content SHA-256 in a sorted
manifest. Source is checked before/after parsing and again across combined diff
reads. Added/deleted/modified files cause SOURCE_CHANGED. Record provenance hashes
are raw-byte hashes; semantic equality does not require equal source revision.

Defaults: 256,000 bytes/line; 16,000,000 bytes/file; 64,000,000 bytes/project;
100,000 records; 500 files and bounded directory enumeration; depth 32 for JSON
and project subdirectories. Larger documents are rejected, not silently sampled.
MCP results are capped at 512,000 bytes; document/pin results page at most 200
items. Source file content is never changed and no parse cache is written.

The manifest/path checks are not an OS-level defense against a malicious process
swapping file handles in the same user's account; that threat requires stronger
filesystem isolation. They detect ordinary source drift and Agent path escape.
