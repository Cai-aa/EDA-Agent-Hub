# Connect without side effects

1. The operator explicitly configures an existing EASYEDA_MCP_WORKSPACE. Do not
   default to the home directory, auto-register MCP or edit user configuration.
2. Detect environment passively. Official executable candidates are lceda-pro and
   easyeda-pro only, never third-party easyeda. A filename is not publisher proof.
3. A probe uses help -> search -> targeted doc only after passive build metadata
   establishes V4.1.70+. Old/unknown Electron builds must not be launched even for
   help. Local 4.1.128.eafc08c8 has a measured subset; older/other profiles stay
   unavailable, not automatically compatible; see compatibility.md.
4. Native MCP launch is a separate operator opt-in; it is not part of detection.
   Unknown descriptors are unsupported, not permission to call an eval/run-api
   tool. Gateway is V2, with no automatic extension/Node installation.
5. Enumerate sessions, then list documents, then explicitly bind. Give the exact
   session/document/project ID when more than one candidate exists. On reconnect
   or TARGET_MISMATCH stop the operation and establish a fresh intentional binding;
   never activate a page to repair it. A dead native child cannot silently reconnect.
   CLI open may return before project readiness; unavailable is not an empty design.
6. For saved files explicitly choose offline. Data source changes require a new
   route/binding; an offline result cannot continue a native engineering claim.

Do not diagnose missing APIs by starting GUI automation, port broadcasting,
installing extensions or changing external-interaction permissions.
