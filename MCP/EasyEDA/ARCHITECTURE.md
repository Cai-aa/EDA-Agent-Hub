# EasyEDA integration architecture

## Product decisions (override earlier research recommendations)

1. M0.1–M0.5 is a **read-only** MVP: native diagnostics/authoritative-netlist
   review and offline `.eprj3` parsing/semantic diff. No design writes, save,
   reload, page activation, solve, installation or permission changes.
2. Future native controlled writes require fully probed **V4.1.118+**. V4.1.70+
   is a candidate read-only baseline, not blanket API certification; Gateway
   environments unlock capabilities individually after verification.
3. Core remains Python. **Optional pinned-version Node Bridge** and official
   Gateway integration are V2, together with external routing/full manufacturing
   packages. No Node package or network discovery dependency in MVP.
4. V1 uses **MCP `confirm=true` to edit the current project directly**. No external
   independent approval service or disposable-copy-only restriction is required.
   It must still bind `preview_id`, target document and baseline revision and
   complete **save → Barrier → reload → fresh readback**. A preview is not itself
   approval. `confirm=true` never enables writes in this MVP.

## Boundaries

```text
MCP stdio client
  -> MCPServer typed tools/resources
  -> closed operation/effect policy + explicit session/document binding
  -> NativeCLI help/search/doc             (syntax-gated, bounded)
  -> ChildMCPTransport fixed readonly map   (opt-in, fail-closed descriptors)
  -> OfflineTransport -> streaming records -> index -> diff
  -> source/revision/coverage + scoped review -> bounded result
```

Independent src-layout setuptools package, no imports from KiCad or ADS and no
shared Hub framework. Existing packages and dependencies are not changed.

| Module | Responsibility |
|---|---|
| `settings` | explicit workspace, fixed readonly mode, transport and limits |
| `environment` | official-name candidate discovery, passive versions, executable hash |
| `security` | path sandbox, bounds, documentation input validation, redaction |
| `models` | strict target/capabilities/evidence/endpoint contracts and stable errors |
| `operations` | typed effect registry; every non-read/non-bind action rejected |
| `session` | enumerated sessions/documents, opaque binding IDs, transport/epoch identity |
| `project` | bounded complete file manifest and SHA-256 revision |
| `transports/native_cli` | passive-version gate, fixed help/search/doc argv and process bounds |
| `transports/child_mcp` | bounded internal JSON-RPC, exact read-only descriptor profile |
| `transports/offline` | saved-file evidence only; no native library/netlist/check substitution |
| `eprj3/records,schema,index` | line reader, conservative semantic subset, segmented index |
| `library,schematic,pcb` | domain reads; sch_Netlist authority rule |
| `diff,review` | semantics and evidence-based review, not geometric connectivity guessing |
| `persistence` | **disabled V1 contracts** and separated completion states |

## Native introspection and compatibility

Discovery never starts any application. Explicit executable configuration wins;
Windows uninstall InstallLocation and PE product version, macOS `.app` metadata,
PATH and known install paths are read passively. Basenames are constrained to
`lceda-pro`/`easyeda-pro`; generic `easyeda`, Windows command scripts and foreign
suffixes are not run. Filename/registry provenance is not a signature guarantee;
configured local executables are trusted dependencies, not hostile plugins.

To meet the no-GUI probe boundary, native `--help` is refused for missing or
pre-V4.1.70 passive versions. This was added after an initial legacy `--help`
timeout; see `docs/compatibility.md` for the complete evidence/limitation.
Help must verify search syntax; nested help must verify targeted doc commands.
No full documentation corpus is returned: public tools page text, probe retains
small excerpts/hashes. Optional explicit cache writes are partitioned by
product/build/executable hash and never used as authorization.

The official `--mcp` child is **separate opt-in**, not a probe side effect. Its
stdio JSON-RPC frame length, nesting, request deadline and notification count
are bounded before processing. Descriptors must match the exact fixed tool name,
parameter key set, closed object schema and readonly/non-destructive annotations.
No generic JS, eval, execute-API, command or client-selectable tool forwarding.
The current map is a **self-owned internal adapter profile**, fake-tested only;
there is no claim that a real official V4 server advertises those names/signatures.
If the host only exposes arbitrary-JS execution, this MVP deliberately refuses it.
A future verified build-specific adapter must document exact upstream evidence.

Reads require exact bound target echo, nonempty revision and complete evidence.
Nested `success=false`, errors, malformed JSON and asynchronous pending results
are not success. Unknown async polling/Barrier methods are never guessed.
Disconnect invalidates epoch; no automatic retry/reconnect/cross-transport fallback.
Tool discovery alone does not set live netlist/Source/Barrier capability to available.

## Offline parser, revisions and diff

Only workspace-contained `.eprj3` directories, not archives or encrypted/private
containers. All files are manifest-hashed, document records streamed with limits:
256 KB line, 16 MB file, 64 MB aggregate, 100,000 records, 500 files/directories and
32 levels of JSON/directory nesting (settings contracts permit smaller test bounds).
A file list/content drift across read, or across a two-project diff, raises
`SOURCE_CHANGED`; no mixed-revision engineering report is returned.

`DOCHEAD` starts each segment. Types/IDs and raw hashes retain file/line provenance.
The fixture-verified object payload subset is intentionally small: unknown types,
unknown DOCHEAD versions and vendor positional arrays remain incomplete/opaque
where uninterpreted. Unknown raw records are preserved, not silently dropped.
Duplicate JSON keys, document IDs and entity IDs within a page scope fail closed.
Coordinate conversion requires explicit mm/mil/in; raw/missing scales remain
unconverted and incomplete. Axis and origin are retained, never guessed.
See `docs/offline-format.md` for the exact schema and non-certification caveat.

Diff matches stable ID in file/document/type scope, then reference or scoped
component/pin/unit identities. Non-unique fallback candidates produce `ambiguous`,
not arbitrary pairing. Reference identity matches do not turn a regenerated ID
into an ECO. Properties, identity, geometry and static network declarations are
separate changes. Endpoint membership order is normalized; entity/opaque record
reordering is not semantic change. Unknown content changes are reported as
opaque, never as invented electrical differences. Results always
`authoritative=false`; unchanged parsed fields do not prove a complete design match
when coverage is incomplete.

## Targeting and engineering evidence

Binding is an in-memory server route and never activates editor pages. Omitted
session/document is allowed only for a unique enumerated candidate. Project
identity, selected document and connection epoch must agree. Explicit bindings
cannot migrate between native/Gateway/offline. Native cloud identities must be
explicitly enumerated/bound IDs; no fabricated local file path is assigned.

Only `eda.sch_Netlist` with authoritative source, revision, target and complete
coverage establishes actual pin networks. Review keys include page + component
identity + pin number + unit. Findings use `matched`, `wrong_net`,
`missing_endpoint`, `ambiguous_endpoint`. Incomplete input never creates missing
pin/NC claims. Duplicate authoritative endpoints stay ambiguous even if their
labels agree. A native check must have the same target/revision and complete
coverage before a passing conclusion can be used.

Overall review states: `passed`, `findings`, `check_error`, `incomplete`,
`unavailable`. A fully matched requested pin set without native checks is
incomplete, not overall passed. Findings/error/missing coverage stay distinct.
The disabled persistence contract separates execution, verification, persistence
and engineering check states so later write success cannot imply saved/checked.

## Safety and threat model

- No shell in subprocess execution. Fixed commands/templates only; strings are
  data, never code. No writable engineering transport method is exposed in MVP.
- Resolve paths inside explicit workspace; reject traversal, UNC/device paths,
  alternate streams, symbolic links and Windows reparse points (including internal
  links). Reject link-bearing workspace ancestors. Read/hash before and after.
- This is an Agent API boundary, not an OS sandbox against a malicious same-user
  directory-handle swap, hostile configured executable or arbitrary shell access.
- Stdout is MCP JSON-RPC only. Child stderr is discarded; process diagnostics do
  not include design payloads. Documentation output redacts common credentials.
  Explicit probe reports contain executable identity, not tokens or project data.
- Result overflow is `RESULT_TOO_LARGE`, not silent truncation with a full-pass
  claim. Document/pin reads paginate; probe/docs are individually bounded.
- Stable errors include `UNSUPPORTED_CAPABILITY`, `TARGET_MISMATCH`,
  `AMBIGUOUS_SESSION`, `SOURCE_CHANGED`, `READ_ONLY_MODE`, `RESULT_TOO_LARGE`,
  `CHECK_ERROR`, `PATH_ESCAPE`, `INVALID_ARGUMENT`, `WORKSPACE_REQUIRED`.

## V1 and V2 reservation

V1 `ApplyRequest(confirm=true, preview_id, target_digest, base_revision)` is a
future *current-project* write contract. It must reject dirty/stale/changed target,
expired preview, modified operation hash or changed connection/build before write.
Save completion needs a real capability-probed Barrier, protected reload and fresh
uncached readback. Timeouts require outcome investigation, not blind write retry;
undo is not a transaction. `persistence.py` declares contracts but **has no write
implementation**. MVP rejects the entire mutating effect category even if a client
supplies future fields.

V2 bridge ownership: Python keeps policy/domain/review; pinned audited Node only
adapts the official Run API Gateway. Loopback pairing, token/origin restrictions,
ports/roles/handshake and browser restrictions must be measured, not inferred from
ADS or a handshake string. No bridge version is selected until license/protocol
review. No Node executable is installed/downloaded by this package.
