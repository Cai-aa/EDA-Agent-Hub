# Compatibility evidence (M0.2)

## Local observation: Windows, 2026-12-10 UTC

The read-only registry/file probe found **JLCEDA Pro 3.2.186**, not a native-CLI
V4.1 client:

- Executable: `G:\Program Files\lceda-pro\lceda-pro.exe`
- Product/file version (passive PE metadata): `3.2.186`
- SHA-256: `136036811ae7743f5afe2cab9e31027de9844fb213b6ce9b64a26d7d43f90225`
- Discovery: Windows uninstall `InstallLocation`; no generic third-party `easyeda`
  command was executed. Filename/registry provenance is not publisher attestation.
- Native CLI/MCP, Source, persistence/canvas Barriers, reload and live netlist:
  **unsupported baseline / unverified capabilities**, not live-verified.
- Gateway: **unverified, V2 deferred**. No Node package, port scanning, handshake,
  extension installation, external-interaction setting or GUI automation was used.

An initial development probe attempted only `--help` on this legacy executable;
it exceeded its 15-second deadline and the child was terminated. No engineering,
save, reload or configuration command was issued. Because older Electron builds
cannot safely be assumed to implement a non-GUI `--help`, this exposed a probe
safety issue: **the final implementation refuses to execute help/search/doc when
passive metadata does not establish V4.1.70+**. A subsequent passive process check
found no running `lceda-pro` process; this is not proof of an editor/configuration
side-effect audit of that initial attempt. Do not present the initial attempt as
a successful strict no-launch probe or as evidence of native compatibility.

The final probe is retained in [probe-local.json](probe-local.json). It launches
no application process for this V3 installation and reports the exact unsupported
baseline reason. No user project was opened, modified or used for testing.

## Matrix

| Host/build | Detection | Help/search/doc | Native reads/netlist/check | Writes | Gateway |
|---|---|---|---|---|---|
| Local Windows JLCEDA 3.2.186 | observed registry + PE + hash | not executed by final probe: below baseline | unverified / unavailable | unsupported MVP | unverified V2 |
| JLCEDA/EasyEDA V4.1.70+ | discovery implemented | gated, syntax checked, not locally verified | fixed descriptor profile, **not vendor-certified** | unsupported MVP | unverified V2 |
| V4.1.118+ | not locally tested | unverified | unverified | future V1 baseline only after complete probes | unverified V2 |
| macOS/Linux clients | discovery unit contract only, no host test | unverified; unknown passive build fails closed | unverified | unsupported MVP | unverified V2 |
| Self-owned `.eprj3` fixture subset | offline-verified | n/a | static declarations only, authoritative=false | unsupported | n/a |

## Probe and capability policy

1. `probe_environment.py` passively discovers official executable names and hashes
   them. Explicit absolute `EASYEDA_MCP_CLI` wins; generic `easyeda`, command files,
   shell shims, UNC and unknown platform executable suffixes are not accepted.
2. Only passive build metadata establishing V4.1.70+ allows `--help`. `--search`
   must advertise an argument syntax. Nested `doc --help`, `doc api/format
   --help` must confirm targeted symbol syntax before any doc retrieval.
3. Optional `EASYEDA_MCP_CACHE` writes diagnostics only when configured. Entries
   are partitioned by product/build/executable SHA-256, never reused to authorize
   actions. Doc bodies stay bounded; probe reports hashes and short excerpts.
4. Help/doc presence never proves a live API, asynchronous completion or Barrier.
   The probe **never launches `--mcp`**, GUI, Gateway or a project. Native child
   launch is a separate explicit opt-in, not part of environment detection.
5. Native child profile in `transports/child_mcp.py` is a **self-owned adapter
   contract** tested with a fake upstream, not a claim about undocumented official
   tool names/signatures. Unknown descriptors fail closed; raw JS/run-api/eval
   tools are never forwarded. A real V4 client is still needed to freeze and
   certify its exact readonly mappings. No live feature is inferred from version.
6. Native asynchronous `accepted/pending/running` is not completion. Without a
   verified task polling profile the operation fails with `CHECK_ERROR` rather
   than guessing a polling method or returning a passing review.

Re-run from an isolated package environment:

```powershell
.venv/Scripts/python probe_environment.py
# Optional explicit diagnostic report destination:
.venv/Scripts/python probe_environment.py --output docs/probe-local.json
```

The repository records current evidence, not a promise that all Pro versions
share the same CLI or protocol. No Gateway pairing/read call was attempted on the
legacy desktop because this MVP explicitly defers Gateway and must not change
permissions/configuration or start GUI sessions.
