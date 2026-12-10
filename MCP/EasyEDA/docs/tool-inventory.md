# Tool inventory — 0.1.0 / V1 controlled subset

19 tools and two resources. Default mode is read_only; registration never proves
host capability. Exact measured Windows native profile: 4.1.128.eafc08c8.

| Tool | Contract |
|---|---|
| `easyeda_detect_environment` | Passive candidate build/hash, no executable launch |
| `easyeda_get_capabilities` | Mode, supported scopes, unsupported actions, descriptor operations; no automatic live launch |
| `easyeda_list_sessions` | Explicit offline/native transport; native child needs separate opt-in; never opens a project |
| `easyeda_list_documents` | Enumerated session, document/project identities; never activates a page |
| `easyeda_bind_target` | Exact session/document/project; opaque binding, observed local path and epoch |
| `easyeda_search_docs` | Bounded validated query; official --search, pagination |
| `easyeda_get_api_doc` | Targeted class/type and optional API method; actual class-name/method-name flags |
| `easyeda_inspect_project` | Offline manifest/index or scoped native schematic snapshot |
| `easyeda_inspect_document` | Offline entities/opaque provenance or current-page Source components and netlist snapshot; bounded pages |
| `easyeda_inspect_pins` | Exact component; native real Source geometry or incomplete offline static declarations |
| `easyeda_search_library` | Native bounded search, records actual device/library references; no place/install |
| `easyeda_inspect_library_device` | Previously searched device in same session; actual device and symbol geometry, pin-to-pad placement certification still unverified |
| `easyeda_query_schematic_nets` | Only official eda.sch_Netlist; page/Unique ID/subpart/pin association, no inferred networks |
| `easyeda_check_design` | Detailed same-target/revision native DRC; offline unavailable |
| `easyeda_compare_designs` | Workspace-contained saved projects, bounded semantic/static-network/opaque comparison; authoritative=false |
| `easyeda_review_design` | Scoped page/component/pin/unit/net expectations; optional complete same-scope `baseline` for historical/introduced/resolved Delta |
| `easyeda_preview_change` | binding + strict ChangeOperation; no write; returns preview/digest/revision/hash/epoch/expiry and full expected differences |
| `easyeda_apply_change` | binding + preview_id + target_digest + base_revision + **strict boolean confirm=true**, controlled_write only |
| `easyeda_save_and_verify` | Same request/confirmation; known applied preview only; explicit save/disk+canvas waits/reload/fresh whole-project atoms |

## ChangeOperation

Enabled schematic actions:

```json
{"action":"set_component_properties","component_id":"<real id>","properties":{"Value":"12k"}}
```

```json
{"action":"move_component","component_id":"<real disconnected id>","x":310,"y":110}
```

Coordinates are native **0.01 inch**. Move requires real nonempty pin membership
and does not reroute connected pins. V1 requires direct native up-axis single-part
component/attribute storage and a certified local folder-path/project identity;
opaque target storage or multipart/group propagation is unsupported.
Properties are merged into the current effective business table, preserving
reserved library/identity fields. The Source API writes the whole table and may
materialize inherited nulls/create target ATTR atoms: the preview discloses these.

`place_component` and `connect_pins` are recognized gated action names but return
UNSUPPORTED_CAPABILITY; full library pin-pad and allocation/wiring atom plans are
not certified. No independent generic save/reload/solver/export tool is exposed.
Unknown operation fields are forbidden, not forwarded to JavaScript.

## Native wire boundary

Actual vendor MCP advertises lceda-pro.help/discover/call, not our domain names.
The parent privately translates fixed operation templates; none of those generic
upstream commands, `code`, `code_file`, arbitrary method/path or argv is an agent
parameter. Runtime build, descriptor shapes and target are checked. Native PCB
and panel engineering reads remain unsupported rather than using schematic APIs.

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
