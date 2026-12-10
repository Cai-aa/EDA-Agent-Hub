# Provenance and independent implementation boundary

## Sources consulted

| Source | Use | Boundary / version evidence |
|---|---|---|
| Repository `MCP/KiCad/` | setuptools/src-layout, typed MCPServer tools, revision and review vocabulary | read existing local pyproject/server/review patterns; no dependency or code changes |
| Repository `MCP/ADS/` | MCP resources, stdio smoke-client and mock contract testing pattern | read local server/stdio_smoke/tests; no ADS bridge protocol reuse |
| Provided EasyEDA architecture research report | architecture/module split and staged capability requirements | read complete report; the four final user decisions supersede its old recommendation for external approval/copy-only writes |
| Official local JLCEDA desktop metadata | installation/build/hash diagnostics | Windows JLCEDA 3.2.186; not a live V4 protocol test; compatibility.md records the initial legacy help timeout |
| Official `eda.sch_Netlist` concept | exclusive authoritative connectivity source | no fetched proprietary API bodies, guessed implementation or copied vendor library |
| `zhoushoujianwork/easyeda-agent` installed discovery Skill | understand separation from existing Go CLI/daemon ecosystem | metadata states 1.5.2/MIT; not independently audited; no source, Skill text, connector, example, fixture or submodule imported |
| `hyl64/jlcmcp`, official Run API Gateway | architectural context for optional V2 bridge only | no version selected, license/protocol **unverified**; no code/package downloaded or copied |

This package, its tests, fixtures and workflow reference prose were independently
written for this repository. **Zero GPL/AGPL/unknown-license upstream code was
copied, vendored, transpiled or linked into the new runtime.** Reading a project
name or architecture idea is not authorization to reuse its implementation.
Self-owned fixture schema is explicitly not presented as an official vendor
specification. Do not redistribute actual customer projects as fixtures.

The project does not bundle or depend on the unrelated third-party `easyeda`
command, does not restore the removed `MCP/easyeda-agent` submodule and does not
publish the user's installed Skill. KiCad/ADS stay independent products rather
than becoming a new shared framework.

Runtime dependencies are declared `mcp>=2.0,<3`, `pydantic>=2.0,<3`; setuptools
build dependency is >=70, Python >=3.11. `uv.lock` records the actual resolved
versions and upstream package hashes for reproducibility; dependency licenses
remain their respective upstream licenses. This note does not invent a root
repository license or substitute for a distribution license audit.

## Before V2 Node integration

Select and pin an exact bridge release/commit, record license and artifact hash,
audit transitive dependencies, and measure the official Gateway's roles,
handshake/port/token/origin behavior using explicitly authorized demo sessions.
If licensing is unknown or copyleft obligations are unresolved, integrate by
independent protocol implementation or do not ship it. Never silently use
`npx latest`, install a private extension, or claim a handshake string alone is
secure authentication. Python retains target/policy/domain/review ownership.
