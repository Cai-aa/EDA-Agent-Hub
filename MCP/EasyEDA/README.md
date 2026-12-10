# EasyEDA Pro / JLCEDA Pro MCP — read-only MVP

Independent Python stdio MCP package, parallel to KiCad and ADS. **No Node runtime,
third-party `easyeda` CLI, extension installation or automatic client registration.**

[中文](README.zh-CN.md) · [Architecture](ARCHITECTURE.md) ·
[Compatibility / real local probe](docs/compatibility.md) · [Tools](docs/tool-inventory.md)

## Evidence, not promises

- 16 fixed tools and two resources: diagnostics, target binding, bounded official
  documentation access, typed native read adapter, offline inspection/diff/review.
- Workspace-local `.eprj3` **directories**: streaming `.esch2`, `.epcb2`, `.epan2`
  JSON line records, `DOCHEAD` segmentation, opaque preservation, SHA-256 revisions.
- Semantic object-payload subset is tested with **self-owned fixtures**, not
  advertised as full vendor-format support. Positional/unknown records remain
  opaque and reduce coverage. [Exact parser coverage](docs/offline-format.md).
- Local desktop is **JLCEDA 3.2.186**, below the native CLI baseline. Native live
  reads, official netlist and checks remain **unverified**, not passed. Unknown
  upstream MCP schemas fail closed; adapter names are not claimed to be official
  vendor wire names. A real V4 profile still needs certification.
- Only official **`eda.sch_Netlist`** is authoritative connectivity. Offline
  labels/lines never prove a pin is connected or that ERC/DRC passed.

## Install (Python >=3.11)

From `MCP/EasyEDA`:

```powershell
uv venv --python 3.11
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
# Or: python -m venv .venv; .venv/Scripts/python -m pip install -e ".[dev]"
$env:EASYEDA_MCP_WORKSPACE = "C:/path/to/explicitly/allowed/workspace"
$env:EASYEDA_MCP_MODE = "read_only"
.venv/Scripts/easyeda-agent-mcp
```

On macOS/Linux use `.venv/bin/python` and `.venv/bin/easyeda-agent-mcp`; export the
same environment variables. `uv.lock` records the tested dependency resolution;
`uv sync --extra dev --frozen` is the locked installation option. No KiCad/ADS
package is imported or required.

Merge [examples/codex_config.example.toml](examples/codex_config.example.toml)
manually into your MCP client config. `.env.example` is documentation, not
silently loaded. The workspace must already exist; no home-directory default.

## First offline session

1. Set the workspace to a folder containing saved `.eprj3` directories (or to one
   such directory). Archives and EasyEDA Standard JSON are not supported.
2. Call `easyeda_detect_environment` and `easyeda_get_capabilities`.
3. `easyeda_list_sessions(project="board.eprj3", transport="offline")`, then
   `easyeda_list_documents(session_id=...)`.
4. `easyeda_bind_target(session_id=..., document_id=...)` returns `binding_id`.
   Bind is server routing only: it does not select/activate a page in the editor.
5. Use inspect tools with that binding. Use `easyeda_compare_designs(before=...,
   after=...)` for static changes. Results include source, revision and coverage.
6. `easyeda_review_design` requires page/component/pin/unit/net expectations.
   Without native `sch_Netlist`, review and native checks return **unavailable**,
   never an inferred pass. Empty or incomplete input is not evidence of NC.

Two documents/sessions are never guessed. Explicit bindings remain on their
transport/connection epoch; no silent native/Gateway/offline fallback.

## Native diagnostics

```powershell
.venv/Scripts/python probe_environment.py
```

Discovery checks explicit absolute `EASYEDA_MCP_CLI`, then uninstall metadata,
PATH and platform install locations. Only official executable basenames
`lceda-pro` / `easyeda-pro` are considered. Passive build metadata must establish
**V4.1.70+ before `--help` is executed**: legacy Electron launchers may not have a
non-GUI CLI. Unknown versions fail closed. Search/doc commands are gated by actual
help syntax, bounded and paged. Detection never executes an EDA application.

The probe does not launch native MCP or Gateway. `EASYEDA_MCP_NATIVE_MCP=1` is a
separate explicit opt-in to spawn the advertised official `--mcp` child; it is
**off by default**. Set `transport="native"` explicitly when enumerating sessions.
Only the fixed read-only descriptor profile is accepted. Raw execute-JS/run-api
upstream tools are not proxied; mismatching versions return
`UNSUPPORTED_CAPABILITY`. See the compatibility document for the local legacy
`--help` timeout encountered during development and the corrective passive gate.

## Safety and roadmap decisions

- MVP always `read_only`: design writes, previews for editing, save, reload and
  solve are policy-denied/not registered, **including `confirm=true`**.
- V1: **MCP `confirm=true` may directly edit the current project**, not only a
  disposable copy, without an independent approval service. It still requires
  `preview_id`, exact target binding, baseline revision checks and
  **save → Barrier → reload → fresh readback**. This is a future contract, not an
  enabled feature. Future native write baseline: fully probed **V4.1.118+**.
- V4.1.70+ remains capability-gated read-only; Gateway unlocks per verified
  capability. Python core + optional **pinned Node Bridge** is reserved for V2,
  alongside external routing and full manufacturing packages. No Node dependency
  is introduced now.
- Fixed subprocess arguments, `shell=False`/exec without shell, deadlines and
  output limits. Paths reject traversal, links/reparse points, UNC and alternate
  streams. Hash manifests detect source drift. This is not a sandbox against an
  attacker already controlling the same user's filesystem/processes.

## Verify without an EDA installation

```powershell
.venv/Scripts/python -m pytest -q
.venv/Scripts/python stdio_smoke.py
.venv/Scripts/python probe_environment.py
```

The smoke uses a real MCP client for initialize/tool/resource discovery, both
resource reads, fixture inspection, unavailable review/checks, strict schema
rejection and unchanged input hashes. Tests use temporary fixture copies and a
self-owned fake native server; they do not constitute live EDA certification.

[Original progressive workflow Skill](skills/easyeda-project-workflow/SKILL.md)
can be installed/read manually. No user Skill is automatically copied or bundled.
