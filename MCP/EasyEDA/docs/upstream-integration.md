# Provenance and independent implementation boundary

## Sources consulted

| Source | Use | Boundary / version evidence |
|---|---|---|
| Repository `MCP/KiCad/` | setuptools/src-layout, typed MCPServer tools, revision and review vocabulary | read existing local pyproject/server/review patterns; no dependency or code changes |
| Repository `MCP/ADS/` | MCP resources, stdio smoke-client and mock contract testing pattern | read local server/stdio_smoke/tests; no ADS bridge protocol reuse |
| Provided EasyEDA architecture research report | architecture/module split and staged capability requirements | read complete report; the four final user decisions supersede its old recommendation for external approval/copy-only writes |
| Official local JLCEDA desktop metadata/CLI/MCP | installation/build/hash, targeted API/format contracts, real wire and persistence calibration | Windows 4.1.128.eafc08c8 live-tested; historical 3.2.186 help timeout retained in compatibility.md |
| Official targeted API/format docs and disposable native exports | Source/pin/netlist/check/wait signatures, real header/object format, sanitized test specimen | no full documentation corpus or vendor runtime implementation imported; built-in standard-library data fragments remain in the native fixture and are explicitly identified in its PROVENANCE.md |
| `zhoushoujianwork/easyeda-agent` installed discovery Skill | understand separation from existing Go CLI/daemon ecosystem | metadata states 1.5.2/MIT; not independently audited; no source, Skill text, connector, example, fixture or submodule imported |
| `hyl64/jlcmcp`, official Run API Gateway | architectural context for optional V2 bridge only | no version selected, license/protocol **unverified**; no code/package downloaded or copied |

The runtime, tests, historical fixture-1 schema and workflow prose were independently
written for this repository. **No third-party vendor runtime, GPL/AGPL or unknown-
license implementation was copied, vendored, transpiled or linked into the runtime.**
The new native-format fixture is different: it is a minimized/sanitized disposable
test design exported by the official editor, including small system-library
symbol/footprint/device data fragments. These are data, not independently authored
vendor assets or a fully licensed library distribution; review redistribution rights
before wider publication. Fixture provenance states this limitation explicitly.
Do not redistribute customer projects. Targeted installed-app inspection was used
to diagnose manifest layout/bootstrap behavior, not to import implementation code.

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
