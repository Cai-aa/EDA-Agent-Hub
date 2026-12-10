# Implementation and validation handoff

## Delivered

- Independent `eda-agent-hub-easyeda` 0.1.0 src-layout Python >=3.11 package,
  console entrypoint, MCPServer decorator registration, 16 tools and 2 resources.
- Environment/settings/target/evidence/security/effect-policy contracts; passive
  discovery and version gate; bounded fixed native CLI/child-MCP adapters;
  session/document binding and domain readonly readers.
- Bounded `.eprj3` streaming reader/index, DOCHEAD segmentation, opaque retention,
  complete file SHA-256 manifests and input drift checks, semantic diff and
  scoped authoritative-netlist review engine.
- Disabled V1 persistence/confirmation contracts matching the four final user
  decisions, original progressive Skill and seven task references, bilingual
  README, architecture, compatibility/tool/provenance/format documentation,
  manual client example and root product entry.
- Self-owned fixtures and tests; locked dependency resolution; sdist manifest
  includes fixtures/scripts/docs/Skill, without runtime/cache artifacts.

## Commands and observed evidence

All Python tests/installations used **`MCP/EasyEDA/.venv`**, not KiCad/ADS environments.

```text
uv venv MCP/EasyEDA/.venv --python 3.11
uv pip install --python MCP/EasyEDA/.venv/Scripts/python.exe -e "MCP/EasyEDA[dev]"
MCP/EasyEDA/.venv/Scripts/python -m pytest MCP/EasyEDA/tests -q
  97 passed (no EDA required)
MCP/EasyEDA/.venv/Scripts/python MCP/EasyEDA/stdio_smoke.py
  stdio_ok=true tools=16 resources=2 offline_read_only=true source_unchanged=true
MCP/EasyEDA/.venv/Scripts/python MCP/EasyEDA/probe_environment.py --output MCP/EasyEDA/docs/probe-local.json
  JLCEDA Pro 3.2.186 found; UNSUPPORTED_CAPABILITY, no process launched by final probe
uv build --project MCP/EasyEDA --out-dir MCP/EasyEDA/dist
  sdist + py3-none-any wheel successfully built (ignored outputs)
  sdist fixture/conftest/fake-server/stdio/docs/Skill contents asserted
python -m compileall -q MCP/EasyEDA/src
  successful
git diff --check
  clean
git diff --name-only -- MCP/KiCad MCP/ADS
  empty (no code/dependency changes)
```

Tested runtime: CPython 3.11.12; MCP SDK 2.3.0; Pydantic 2.14.4; pytest 9.2.0.
The smoke's one expected invalid-argument rejection is logged on **stderr** by
the SDK; it is deliberately tested, not a smoke failure or stdout contamination.
The uv-created virtual environment does not include pip by default; installation
uses `uv pip` as above, not the system Python or a required pip module.

Coverage includes traversal/UNC/ADS/link and Windows junction rejection,
all mutating effects denied even with confirm=true, strict endpoint/top-level
MCP fields, session ambiguity and epoch invalidation, native timeout/oversize/
malformed/nested-failure/pending handling, real fake-upstream JSON-RPC handshake,
legacy/unknown-version no-launch behavior, documentation path/argv rejection,
valid/opaque/positional/truncated/corrupt/duplicate/deep/large eprj3 records,
source/content/manifest drift, coordinate conversion and exponential-expansion
bounds, reorder-equivalent/static network/property/geometry/entity diffs,
ambiguous fallback identity, repeated names across page/unit, review statuses,
check source/target/revision matching and unchanged source hashes.

## Important incomplete acceptance / remaining work

**Do not claim a fully live-verified native integration or full proprietary
format semantics from this deliverable.**

1. Local desktop is **V3.2.186**, not V4.1.70+/V4.1.118+. Actual official V4 MCP
   tool names, descriptors, result normalization, Source tasks, netlist/check API
   roundtrips and two-project target isolation still need native-host evidence.
   The current child profile is an internal expected contract, tested only with
   a self-owned fake upstream. Unknown official profiles are rejected, not
   transparently translated or executed as arbitrary JS.
2. Object-payload semantic parsing is verified against self-owned `fixture-1`
   records, not a vendor schema certification. Actual vendor positional records
   are retained opaque with incomplete coverage; verified format-specific field
   mappings remain to be added before claiming full real-project semantic diff.
3. An initial development `--help` attempt on the old desktop timed out and was
   terminated. No project/configuration command was issued and a later process
   check found no running client, but strict absence of GUI/config side effects
   from that initial attempt cannot be certified. The final passive-version gate
   prevents repeating this on old/unknown builds. Full evidence is preserved in
   compatibility.md rather than presenting a fabricated successful probe.
4. macOS/Linux detection paths and native operation profiles are not host-tested.
   Gateway roles/handshake/read behavior are **unverified V2**, with no Node
   runtime, extension installation or permission changes introduced.
5. V1 editing/save/Barrier/reload/fresh-readback and V2 routing/manufacturing
   remain intentionally closed. `confirm=true` current-project editing is a
   future contract, not enabled code.

## File inventory

Only root `README.md` and the new `MCP/EasyEDA/` subtree are changed.

- Packaging/config: `pyproject.toml`, `uv.lock`, `MANIFEST.in`, `.gitignore`,
  `.env.example`, `examples/codex_config.example.toml`.
- Product docs: `README.md`, `README.zh-CN.md`, `ARCHITECTURE.md`.
- Scripts: `probe_environment.py`, `stdio_smoke.py`.
- Core: `src/easyeda_agent_mcp/{__init__,__main__,server,settings,environment,
  models,security,operations,session,project,library,schematic,pcb,persistence,
  diff,review}.py`.
- Transports: `src/easyeda_agent_mcp/transports/{__init__,base,native_cli,
  child_mcp,offline}.py`.
- Parser: `src/easyeda_agent_mcp/eprj3/{__init__,records,schema,index}.py`.
- Documentation: `docs/{compatibility,tool-inventory,offline-format,
  upstream-integration,validation}.md`, `docs/probe-local.json`.
- Skill: `skills/easyeda-project-workflow/SKILL.md` and
  `references/{connect,review,edit,schematic,pcb,fabrication,offline}.md`.
- Tests: `tests/{conftest,fake_native,test_security,test_mcp_contract,
  test_native_transport,test_probe_safety,test_eprj3,test_diff,test_review}.py`
  and `tests/fixtures/minimal.eprj3/{main.esch2,board.epcb2,panel.epan2}`.

Local branch is `feat/easyeda-mcp-mvp`. No push, PR or GitHub remote operation was
performed. Virtual environments, bytecode, egg-info, test/build caches and build
artifacts are ignored and excluded from commits.
