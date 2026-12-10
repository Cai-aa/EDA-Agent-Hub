# Tool inventory — 0.1.0

All 16 tools are read-only or change **only in-memory server routing**. Tool
registration is not a claim that a native build supplies its underlying API.
Native availability is fail-closed and locally unverified; see compatibility.

| Layer | Tool | Inputs / evidence |
|---|---|---|
| L0 | `easyeda_detect_environment` | no args; passive installations, build/hash, no process launch |
| L0 | `easyeda_get_capabilities` | registered vs supported/descriptor operations, mode and unavailable/unverified flags |
| L0 | `easyeda_list_sessions` | optional local `project`, explicit `transport`; one-level workspace inventory or opt-in native child |
| L0 | `easyeda_list_documents` | enumerated `session_id`; document identities/revision, no page activation |
| L0 | `easyeda_bind_target` | exact session/document/project IDs; rejects ambiguity; returns opaque `binding_id` |
| L0 | `easyeda_search_docs` | bounded validated query, offset/limit; verified official `--search` syntax only |
| L0 | `easyeda_get_api_doc` | symbol, api/format, offset/limit; nested help verifies fixed doc syntax |
| L1 | `easyeda_inspect_project` | binding; manifest + revision + source/coverage |
| L1 | `easyeda_inspect_document` | binding + offset/limit; entities and opaque raw records with provenance |
| L1 | `easyeda_inspect_pins` | binding + component ID + offset/limit; static declarations are incomplete/non-authoritative |
| L1 | `easyeda_search_library` | binding + bounded query/limit; native only, no install/place |
| L1 | `easyeda_inspect_library_device` | binding + device ID; native symbol/footprint/pin map only |
| L1 | `easyeda_query_schematic_nets` | binding; ONLY `eda.sch_Netlist` authoritative source; offline rejected |
| L1 | `easyeda_check_design` | binding; native evidence or unavailable, never offline DRC pass |
| L2 | `easyeda_compare_designs` | two local `.eprj3` paths + limit; property/geometry/static-network diff, authoritative=false |
| L2 | `easyeda_review_design` | binding + strict page/component/pin/unit/net expectations; scoped findings and overall evidence status |

Resources:

- `easyeda://capabilities`: readonly policy, evidence limits and capability-tool link.
- `easyeda://agent-instructions`: authority rules and progressive reference index.

## Native adapter profile

`transports/child_mcp.py::PROFILE` has a closed mapping for session/document/project,
pin/library/netlist/check reads. It is an **internal expected descriptor contract**,
not certified official V4 tool names. Unknown names/schemas/annotations are
unsupported. Parent tools never accept an upstream tool name, JS, raw `eda.*`,
command argv or arbitrary parameters. Native target reads require exact target echo,
revision and complete coverage. Fake upstream tests validate this mechanism only.

## Error / status conventions

Policy/input/transport errors are bounded objects:

```json
{"ok": false, "error": {"code": "UNSUPPORTED_CAPABILITY", "message": "..."}}
```

Top-level unknown MCP arguments are rejected as tool errors before SDK coercion;
strict endpoint/target models forbid extra fields. No raw child stderr or sensitive
payload is interpolated into error messages. `SOURCE_CHANGED` discards a drifting
read; `RESULT_TOO_LARGE` asks callers to narrow input or use available pagination.

Engineering statuses are not transport booleans: `passed`, `findings`,
`check_error`, `incomplete`, `unavailable`. Review endpoint statuses are `matched`,
`wrong_net`, `missing_endpoint`, `ambiguous_endpoint`; incomplete/unavailable
netlists do not produce guessed missing endpoints. Diff can be `ambiguous` and
always keeps `authoritative=false`.

No edit/apply/save/reload/solve/export tool is registered. The internal effect
registry additionally denies every such operation with `READ_ONLY_MODE`, even
with future V1 `confirm=true` input. Unknown operations are unsupported, not a
fallback to shell or raw JS.
