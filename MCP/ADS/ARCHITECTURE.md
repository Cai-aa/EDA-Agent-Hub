# Architecture

## Components

```text
Codex
  -> stdio MCP Python SDK 2.x server (project Python)
       -> ADS bundled Python worker -> EDA Toolbox -> hpeesofsim
       -> ADS FEM bundled Python worker -> xxPro/EMPro -> configured EM analysis
            -> CircuitResults -> Touchstone and optional ADS Dataset
       -> authenticated localhost protocol -> ADS Python Addon -> ADS/Qt main thread
            -> Design Environment database edits
            -> guarded menu, toolbar, dialog, Layout, and EM actions
            -> Data Display RPC and page capture
       -> workspace-bounded job and result files
```

The MCP process never imports `keysight.ads.de` directly. External Design Environment imports can initialize ADS automation state and do not expose application UI APIs. Headless work therefore uses short-lived ADS Python workers, while live application operations execute inside the Addon.

## Trust boundaries

1. **Codex to MCP:** MCP schemas expose only structured operations.
2. **MCP to filesystem:** `security.within` confines all user paths to `ADS_MCP_WORKSPACE` after resolution.
3. **MCP to worker:** circuit actions come from a fixed allowlist; the EM worker accepts only an explicit workspace-bounded view, an existing analysis selector, and `momentum` or `fem`. Request and result envelopes are JSON files under the workspace.
4. **MCP to ADS:** newline-delimited JSON travels over loopback with request IDs, size limits, timeouts, and a shared random token.
5. **Socket thread to ADS:** handler threads enqueue requests. A Qt timer created by the Addon drains the queue on the ADS main thread.

The runtime bridge configuration lives in `.runtime\bridge_config.json` and is excluded from Git. Live workspace writes are disabled if the token or workspace root is missing. Destructive workspace replacement and UI mutations require explicit confirmation values. UI action discovery never executes an action.

## Job states

`RUNNING -> COMPLETED | FAILED | CANCELLING -> CANCELLED`

Circuit and EM jobs use separate workspace-bounded roots. Each job directory retains `request.json`, `result.json`, worker logs, and generated artifacts. An EM job becomes `COMPLETED` only when `CircuitResults` is readable and a Touchstone file was exported. A successful process is still only execution evidence; agents must evaluate the requested variables and engineering goals before reporting design success.

## Capability boundary

The bridge exposes typed design edits and fixed DDS operations, not arbitrary Python or AEL. The UI EM tool launches Momentum, RFPro, or FEM from an already configured active view and reports only that the matching action was triggered. The asynchronous EM path runs a named workspace view in an isolated xxPro/EMPro process, tracks status/logs/cancellation, and exports bounded result artifacts. Neither path changes the existing EM setup or treats solver completion as specification acceptance.
