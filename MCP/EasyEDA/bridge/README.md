# EasyEDA MCP Optional Loopback Node Bridge

Pinned, zero-dependency (`dependencies: {}`) Node.js >= 20 local loopback
HTTP↔WebSocket bridge for the official EasyEDA Run API Gateway extension
(`easyeda/eext-run-api-gateway`).

## Design & Security Boundaries

- **Optional**: Default Python installation of `easyeda-agent-mcp` has zero
  Node.js dependencies. This bridge is only used when explicitly enabling the
  `gateway` compatibility track.
- **No silent `npx` downloads**: Zero runtime npm dependencies, zero
  `node_modules` required.
- **Loopback only**: Hardcoded bind to `127.0.0.1` in port range `49620–49629`
  (never `0.0.0.0`, never preempts or kills other processes).
- **Single-session Bearer auth**: HTTP control plane (`/health`, `/windows`,
  `/execute`) requires `Authorization: Bearer <token>`, loopback remote address,
  exact `Host` header, and rejects any browser `Origin` header (no wildcard
  CORS).
- **Official `/eda` WebSocket protocol**: Implements the verified
  `service: "easyeda-bridge"` handshake, `register` (`windowId`), `ping`/`pong`
  heartbeat, zombie-connection cleanup, frame/message size bounds, and
  `(requestId, windowId, socket)` response correlation.
- **No privileged bridge features**: Exposes no file I/O, no shell execution,
  no `/agent` WebSocket, and no network relay. All read-only `eda.*` templates,
  target binding, and safety gates remain in the Python MCP server.

## Residual Risk Notice

The official Run API Gateway extension's `"easyeda-bridge"` handshake string is
not strong cryptographic authentication. Another process running under the same
local host can still connect to `ws://127.0.0.1:<port>/eda`. Never expose this
bridge beyond loopback, and do not enable third-party extensions you have not
audited.

## Manual Standalone Usage

```bash
# Require Node.js >= 20.0.0
node --version

# Start with an explicit single-session token (16-256 printable ASCII chars)
EASYEDA_MCP_GATEWAY_TOKEN="replace-with-random-session-token" node server.mjs

# Or generate a one-time token printed to stderr
node server.mjs --generate-token
```

Or let `easyeda-agent-mcp` spawn and tear down this pinned bridge automatically
when configured with `EASYEDA_MCP_TRANSPORT=gateway` and
`EASYEDA_MCP_GATEWAY_SPAWN=1`.
