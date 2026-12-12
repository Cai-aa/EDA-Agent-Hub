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
| `easyeda/eext-run-api-gateway` (official JLCEDA/EasyEDA extension) | Wire protocol specification verified via GitHub API for optional V2 Gateway compatibility track | Version **1.0.9**, commit `72f2f17ef594bd4af761aed476699c56e7eb2c17`, license **Apache-2.0**; inspected `src/index.ts` for exact port range (`49620–49629`), `/eda` WS handshake (`service: "easyeda-bridge"`), `register`/`windowId`, `ping`/`pong`, and `execute`/`result`/`error` envelope; **no code copied or vendored** |
| `easyeda/easyeda-api-skill` (official skill repo) | Protocol cross-check for `/health` & `/eda-windows` compatibility only | Version **1.1.104**, commit `ea284cae493470591cff6fa8b4887b3f14cc8d76`, GitHub top-level SPDX license field **`null`** (unspecified); **zero code copied or vendored**; our `MCP/EasyEDA/bridge/` is an independent clean-room zero-dependency implementation |
| `hyl64/jlcmcp` | Historical architectural context only | Not selected, not audited; zero code/package downloaded or copied |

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

## V2 Optional Node Bridge Dependency & License Audit

The optional Gateway bridge under `MCP/EasyEDA/bridge/` (`server.mjs`,
`ws_server.mjs`, `package.json`, `package-lock.json`) is an independent
clean-room implementation written for this repository:

- **Runtime npm dependencies**: **0** (`"dependencies": {}` in `package.json`
  and `package-lock.json` lockfileVersion 3). Uses exclusively Node.js >= 20
  standard library modules (`node:http`, `node:crypto`, `node:events`).
- **No third-party/copyleft code**: Zero GPL/AGPL/unknown-license code copied
  or linked. No `node_modules/` required at runtime; `node_modules/` is ignored
  in `.gitignore` and excluded from Python sdist/wheel via `MANIFEST.in`.
- **No silent remote execution**: Never invokes `npx latest` or downloads remote
  packages. Controlled subprocess spawning requires explicit
  `EASYEDA_MCP_TRANSPORT=gateway` + `EASYEDA_MCP_GATEWAY_SPAWN=1`, `shell=False`,
  Node >= 20 verification, and strictly the trusted built-in `bridge/server.mjs`.
- **Protocol & security honesty**: Implements only the verified official
  `eext-run-api-gateway` (Apache-2.0) wire protocol; does not install `.eext`
  extensions, does not alter user EDA permissions, explicitly warns that the
  `"easyeda-bridge"` handshake string is not strong authentication, and keeps
  all Gateway design writes, save/reload, and fabrication exports closed
  (`UNSUPPORTED_CAPABILITY`) while real V3.2+/web hosts remain `unverified`.
