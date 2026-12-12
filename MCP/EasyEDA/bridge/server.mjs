/**
 * Pinned, zero-dependency local loopback HTTP<->WebSocket bridge for the
 * official EasyEDA Run API Gateway extension (`easyeda/eext-run-api-gateway`).
 *
 * Strictly a bounded forwarding layer:
 * - Binds ONLY to 127.0.0.1 in port range 49620-49629.
 * - No filesystem read/write, no shell execution, no cross-network relay.
 * - HTTP control plane requires single-session Bearer token, loopback peer,
 *   exact Host header, and rejects browser Origin headers (no CORS wildcard).
 * - WebSocket `/eda` implements the official `service: "easyeda-bridge"`
 *   handshake, `register` (`windowId`), `ping`/`pong`, and `execute`/`result`/`error`.
 *
 * Security note: The extension's `"easyeda-bridge"` handshake string is NOT
 * strong authentication. Another hostile process on the same loopback host
 * could still connect to `/eda` before or alongside EasyEDA. All policy,
 * read-only template compilation, target binding, and safety gates live in
 * the Python MCP server.
 */

import { createServer } from 'node:http';
import { randomBytes, randomUUID, timingSafeEqual } from 'node:crypto';
import {
  attachLoopbackWebSocketServer,
  isAllowedHostHeader,
  isLoopbackAddress,
  WS_OPEN,
} from './ws_server.mjs';

const SERVICE_ID = 'easyeda-bridge';
const LISTEN_HOST = '127.0.0.1';
const PORT_START = 49620;
const PORT_END = 49629;

const DEFAULT_MAX_FRAME_BYTES = 512 * 1024;
const DEFAULT_MAX_HTTP_BODY_BYTES = 256 * 1024;
const DEFAULT_MAX_TIMEOUT_MS = 60_000;
const DEFAULT_REQUEST_TIMEOUT_MS = 15_000;
const DEFAULT_ZOMBIE_TIMEOUT_MS = 60_000;
const DEFAULT_REGISTER_TIMEOUT_MS = 5_000;
const MAX_WINDOWS = 32;
const MAX_PENDING_REQUESTS = 128;

function parsePositiveInt(raw, fallback, min, max, label) {
  if (raw === undefined || raw === null || raw === '') {
    return fallback;
  }
  const value = Number(raw);
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new Error(`Invalid ${label}: expected integer in [${min}, ${max}]`);
  }
  return value;
}

function constantTimeTokenMatch(provided, expected) {
  if (typeof provided !== 'string' || typeof expected !== 'string') {
    return false;
  }
  const a = Buffer.from(provided, 'utf8');
  const b = Buffer.from(expected, 'utf8');
  if (a.length !== b.length) {
    return false;
  }
  return timingSafeEqual(a, b);
}

function sendJson(res, statusCode, payload) {
  const body = JSON.stringify(payload);
  res.writeHead(statusCode, {
    'Content-Type': 'application/json; charset=utf-8',
    'Cache-Control': 'no-store',
    'X-Content-Type-Options': 'nosniff',
    'Content-Length': Buffer.byteLength(body),
  });
  res.end(body);
}

function readBoundedJsonBody(req, maxBytes) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    let total = 0;
    let settled = false;

    const fail = (statusCode, code, message) => {
      if (settled) {
        return;
      }
      settled = true;
      const err = new Error(message);
      err.statusCode = statusCode;
      err.errorCode = code;
      reject(err);
    };

    req.on('data', (chunk) => {
      if (settled) {
        return;
      }
      total += chunk.length;
      if (total > maxBytes) {
        fail(413, 'PAYLOAD_TOO_LARGE', `Request body exceeds ${maxBytes} bytes`);
        req.destroy();
        return;
      }
      chunks.push(chunk);
    });

    req.on('end', () => {
      if (settled) {
        return;
      }
      settled = true;
      try {
        const text = Buffer.concat(chunks, total).toString('utf8');
        const parsed = JSON.parse(text);
        if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
          const err = new Error('JSON body must be an object');
          err.statusCode = 400;
          err.errorCode = 'INVALID_ARGUMENT';
          reject(err);
          return;
        }
        resolve(parsed);
      } catch {
        const err = new Error('Malformed JSON request body');
        err.statusCode = 400;
        err.errorCode = 'INVALID_ARGUMENT';
        reject(err);
      }
    });

    req.on('error', () => {
      fail(400, 'INVALID_ARGUMENT', 'Failed to read request body');
    });
  });
}

function loadConfig(argv, env) {
  const hostOverride = env.EASYEDA_MCP_GATEWAY_HOST;
  if (hostOverride !== undefined && hostOverride !== '' && hostOverride !== LISTEN_HOST) {
    throw new Error(`Refusing non-loopback host "${hostOverride}"; bridge binds strictly to ${LISTEN_HOST}`);
  }

  const explicitPort =
    env.EASYEDA_MCP_GATEWAY_PORT !== undefined && env.EASYEDA_MCP_GATEWAY_PORT !== ''
      ? parsePositiveInt(env.EASYEDA_MCP_GATEWAY_PORT, null, PORT_START, PORT_END, 'EASYEDA_MCP_GATEWAY_PORT')
      : null;

  const maxFrameBytes = parsePositiveInt(
    env.EASYEDA_MCP_GATEWAY_MAX_FRAME_BYTES,
    DEFAULT_MAX_FRAME_BYTES,
    1024,
    2 * 1024 * 1024,
    'EASYEDA_MCP_GATEWAY_MAX_FRAME_BYTES',
  );
  const maxHttpBodyBytes = parsePositiveInt(
    env.EASYEDA_MCP_GATEWAY_MAX_BODY_BYTES,
    DEFAULT_MAX_HTTP_BODY_BYTES,
    1024,
    1024 * 1024,
    'EASYEDA_MCP_GATEWAY_MAX_BODY_BYTES',
  );
  const zombieTimeoutMs = parsePositiveInt(
    env.EASYEDA_MCP_GATEWAY_ZOMBIE_MS,
    DEFAULT_ZOMBIE_TIMEOUT_MS,
    1000,
    300_000,
    'EASYEDA_MCP_GATEWAY_ZOMBIE_MS',
  );
  const registerTimeoutMs = parsePositiveInt(
    env.EASYEDA_MCP_GATEWAY_REGISTER_TIMEOUT_MS,
    DEFAULT_REGISTER_TIMEOUT_MS,
    250,
    30_000,
    'EASYEDA_MCP_GATEWAY_REGISTER_TIMEOUT_MS',
  );

  const generateToken = argv.includes('--generate-token');
  const exitOnStdinEof = argv.includes('--exit-on-stdin-eof');

  let token = env.EASYEDA_MCP_GATEWAY_TOKEN;
  let generated = false;
  if (!token) {
    if (generateToken) {
      token = randomBytes(32).toString('hex');
      generated = true;
    } else {
      throw new Error(
        'EASYEDA_MCP_GATEWAY_TOKEN (>=16 chars) is required; pass --generate-token for manual CLI startup',
      );
    }
  }
  if (typeof token !== 'string' || token.length < 16 || token.length > 256 || !/^[\x21-\x7e]+$/.test(token)) {
    throw new Error('EASYEDA_MCP_GATEWAY_TOKEN must be 16-256 printable non-whitespace ASCII characters');
  }

  return {
    host: LISTEN_HOST,
    explicitPort,
    token,
    generated,
    exitOnStdinEof,
    maxFrameBytes,
    maxHttpBodyBytes,
    zombieTimeoutMs,
    registerTimeoutMs,
  };
}

function createBridge(config) {
  const bridgeEpoch = randomUUID();
  let boundPort = null;

  /** @type {Map<string, {windowId: string, connectionEpoch: string, ws: any, connectedAt: number, lastSeenAt: number, hostInfo: object}>} */
  const windows = new Map();

  /** @type {Map<string, {windowId: string, ws: any, resolve: Function, reject: Function, timer: NodeJS.Timeout}>} */
  const pending = new Map();

  function rejectPendingForSocket(ws, code, message) {
    for (const [id, entry] of pending) {
      if (entry.ws === ws) {
        clearTimeout(entry.timer);
        pending.delete(id);
        const err = new Error(message);
        err.errorCode = code;
        err.statusCode = 503;
        entry.reject(err);
      }
    }
  }

  function executeOnWindow(windowId, code, timeoutMs, expectedEpoch) {
    return new Promise((resolve, reject) => {
      if (pending.size >= MAX_PENDING_REQUESTS) {
        const err = new Error('Too many pending gateway requests');
        err.statusCode = 429;
        err.errorCode = 'CHECK_ERROR';
        reject(err);
        return;
      }

      const target = windows.get(windowId);
      if (!target || target.ws.readyState !== WS_OPEN) {
        const err = new Error(`EDA window "${windowId}" is not connected`);
        err.statusCode = 503;
        err.errorCode = 'BRIDGE_DISCONNECTED';
        reject(err);
        return;
      }

      if (expectedEpoch && target.connectionEpoch !== expectedEpoch) {
        const err = new Error(`EDA window "${windowId}" connection epoch changed; rebind target`);
        err.statusCode = 409;
        err.errorCode = 'BRIDGE_DISCONNECTED';
        reject(err);
        return;
      }

      const requestId = randomUUID();
      const timer = setTimeout(() => {
        pending.delete(requestId);
        const err = new Error(`Gateway execution timed out after ${timeoutMs}ms`);
        err.statusCode = 504;
        err.errorCode = 'TIMEOUT';
        reject(err);
      }, timeoutMs);

      pending.set(requestId, {
        windowId,
        ws: target.ws,
        connectionEpoch: target.connectionEpoch,
        resolve,
        reject,
        timer,
      });

      try {
        target.ws.sendText(
          JSON.stringify({
            type: 'execute',
            id: requestId,
            code,
            windowId,
            timestamp: Date.now(),
          }),
        );
      } catch (sendErr) {
        clearTimeout(timer);
        pending.delete(requestId);
        const err = new Error(`Failed to send execute frame: ${sendErr.message}`);
        err.statusCode = 503;
        err.errorCode = 'BRIDGE_DISCONNECTED';
        reject(err);
      }
    });
  }

  const httpServer = createServer(async (req, res) => {
    if (!isLoopbackAddress(req.socket.remoteAddress)) {
      sendJson(res, 403, { ok: false, error: { code: 'FORBIDDEN', message: 'Loopback peer required' } });
      return;
    }

    if (boundPort && !isAllowedHostHeader(req.headers.host, boundPort)) {
      sendJson(res, 403, { ok: false, error: { code: 'FORBIDDEN', message: 'Invalid Host header' } });
      return;
    }

    // Reject browser cross-origin requests on HTTP control plane (no CORS wildcard).
    if (req.headers.origin !== undefined) {
      sendJson(res, 403, { ok: false, error: { code: 'FORBIDDEN', message: 'Browser Origin header is forbidden on control plane' } });
      return;
    }

    const auth = req.headers.authorization;
    if (typeof auth !== 'string' || !auth.startsWith('Bearer ') || !constantTimeTokenMatch(auth.slice(7), config.token)) {
      sendJson(res, 401, { ok: false, error: { code: 'UNAUTHORIZED', message: 'Valid single-session Bearer token required' } });
      return;
    }

    const urlPath = (req.url || '').split('?')[0];

    if (req.method === 'GET' && urlPath === '/health') {
      sendJson(res, 200, {
        ok: true,
        service: SERVICE_ID,
        status: 'ok',
        bridge_epoch: bridgeEpoch,
        port: boundPort,
        auth_required: true,
        edaConnected: windows.size > 0,
        edaWindowCount: windows.size,
        pendingRequests: pending.size,
        timestamp: Date.now(),
      });
      return;
    }

    if (req.method === 'GET' && urlPath === '/windows') {
      const list = [];
      for (const entry of windows.values()) {
        list.push({
          windowId: entry.windowId,
          connectionEpoch: entry.connectionEpoch,
          connected: entry.ws.readyState === WS_OPEN,
          connectedAt: entry.connectedAt,
          lastSeenAt: entry.lastSeenAt,
          hostInfo: entry.hostInfo,
        });
      }
      sendJson(res, 200, {
        ok: true,
        service: SERVICE_ID,
        bridge_epoch: bridgeEpoch,
        windows: list,
        count: list.length,
        timestamp: Date.now(),
      });
      return;
    }

    if (req.method === 'POST' && urlPath === '/execute') {
      let body;
      try {
        body = await readBoundedJsonBody(req, config.maxHttpBodyBytes);
      } catch (err) {
        sendJson(res, err.statusCode || 400, {
          ok: false,
          error: { code: err.errorCode || 'INVALID_ARGUMENT', message: err.message },
        });
        return;
      }

      const { windowId, connectionEpoch, code, timeoutMs } = body;
      if (typeof windowId !== 'string' || windowId.length === 0 || windowId.length > 128) {
        sendJson(res, 400, {
          ok: false,
          error: { code: 'INVALID_ARGUMENT', message: 'Explicit non-empty "windowId" is required' },
        });
        return;
      }
      if (typeof code !== 'string' || code.length === 0) {
        sendJson(res, 400, {
          ok: false,
          error: { code: 'INVALID_ARGUMENT', message: 'Non-empty "code" string is required' },
        });
        return;
      }
      if (connectionEpoch !== undefined && (typeof connectionEpoch !== 'string' || connectionEpoch.length === 0 || connectionEpoch.length > 128)) {
        sendJson(res, 400, {
          ok: false,
          error: { code: 'INVALID_ARGUMENT', message: 'Invalid "connectionEpoch"' },
        });
        return;
      }
      let effectiveTimeout = DEFAULT_REQUEST_TIMEOUT_MS;
      if (timeoutMs !== undefined) {
        if (typeof timeoutMs !== 'number' || !Number.isFinite(timeoutMs) || timeoutMs < 100 || timeoutMs > DEFAULT_MAX_TIMEOUT_MS) {
          sendJson(res, 400, {
            ok: false,
            error: { code: 'INVALID_ARGUMENT', message: `timeoutMs must be in [100, ${DEFAULT_MAX_TIMEOUT_MS}]` },
          });
          return;
        }
        effectiveTimeout = Math.floor(timeoutMs);
      }

      try {
        const outcome = await executeOnWindow(windowId, code, effectiveTimeout, connectionEpoch);
        sendJson(res, 200, {
          ok: true,
          windowId,
          connectionEpoch: outcome.connectionEpoch,
          result: outcome.result,
        });
      } catch (err) {
        sendJson(res, err.statusCode || 502, {
          ok: false,
          windowId,
          error: { code: err.errorCode || 'EDA_EXECUTION_ERROR', message: err.message },
        });
      }
      return;
    }

    sendJson(res, 404, { ok: false, error: { code: 'NOT_FOUND', message: 'Unknown bridge endpoint' } });
  });

  attachLoopbackWebSocketServer(httpServer, {
    expectedPath: '/eda',
    getPort: () => boundPort,
    maxFrameBytes: config.maxFrameBytes,
    maxMessageBytes: config.maxFrameBytes,
    maxConnections: MAX_WINDOWS,
    onConnection(ws) {
      let registeredWindowId = null;
      const connectedAt = Date.now();

      const regTimer = setTimeout(() => {
        if (!registeredWindowId) {
          ws.close(1008, 'registration timeout');
        }
      }, config.registerTimeoutMs);

      // Official eext-run-api-gateway expects server-initiated handshake.
      try {
        ws.sendText(
          JSON.stringify({
            type: 'handshake',
            service: SERVICE_ID,
            clientType: 'eda',
            protocolVersion: '1',
            timestamp: Date.now(),
          }),
        );
      } catch {
        clearTimeout(regTimer);
        ws.terminate(1011, 'handshake write failed');
        return;
      }

      ws.on('pong', () => {
        if (registeredWindowId) {
          const entry = windows.get(registeredWindowId);
          if (entry && entry.ws === ws) {
            entry.lastSeenAt = Date.now();
          }
        }
      });

      ws.on('message', (text) => {
        let msg;
        try {
          msg = JSON.parse(text);
        } catch {
          ws.close(1003, 'invalid JSON frame');
          return;
        }
        if (!msg || typeof msg !== 'object' || Array.isArray(msg)) {
          ws.close(1003, 'message must be a JSON object');
          return;
        }

        const now = Date.now();

        if (!registeredWindowId) {
          if (
            msg.type !== 'register' ||
            typeof msg.windowId !== 'string' ||
            msg.windowId.length === 0 ||
            msg.windowId.length > 128 ||
            !/^[\x21-\x7e]+$/.test(msg.windowId)
          ) {
            ws.close(1008, 'expected valid register message with windowId');
            return;
          }
          clearTimeout(regTimer);
          const wid = msg.windowId;
          const previous = windows.get(wid);
          if (previous && previous.ws !== ws) {
            rejectPendingForSocket(previous.ws, 'BRIDGE_DISCONNECTED', `Window "${wid}" superseded by reconnected socket`);
            previous.ws.close(1000, 'superseded by new connection');
          }
          registeredWindowId = wid;
          windows.set(wid, {
            windowId: wid,
            connectionEpoch: randomUUID(),
            ws,
            connectedAt,
            lastSeenAt: now,
            hostInfo: {
              origin: ws.origin,
              userAgent: ws.userAgent ? String(ws.userAgent).slice(0, 200) : null,
            },
          });
          return;
        }

        const entry = windows.get(registeredWindowId);
        if (!entry || entry.ws !== ws) {
          ws.close(1000, 'stale window socket');
          return;
        }
        entry.lastSeenAt = now;

        if (msg.type === 'ping') {
          try {
            ws.sendText(JSON.stringify({ type: 'pong', id: msg.id, timestamp: Date.now() }));
          } catch {
            ws.terminate(1006, 'pong send failed');
          }
          return;
        }

        if (msg.type === 'pong') {
          return;
        }

        if (msg.type === 'result' || msg.type === 'error') {
          if (typeof msg.id !== 'string' || !msg.id) {
            return;
          }
          const reqEntry = pending.get(msg.id);
          // Strictly bind reply to the exact (requestId, windowId, socket) that issued it.
          if (!reqEntry || reqEntry.ws !== ws || reqEntry.windowId !== registeredWindowId) {
            return;
          }
          clearTimeout(reqEntry.timer);
          pending.delete(msg.id);
          if (msg.type === 'result') {
            reqEntry.resolve({
              result: msg.result !== undefined ? msg.result : null,
              connectionEpoch: reqEntry.connectionEpoch,
            });
          } else {
            const err = new Error(typeof msg.error === 'string' && msg.error ? msg.error : 'EDA execution failed');
            err.statusCode = 502;
            err.errorCode = 'EDA_EXECUTION_ERROR';
            reqEntry.reject(err);
          }
        }
      });

      ws.on('close', () => {
        clearTimeout(regTimer);
        rejectPendingForSocket(ws, 'BRIDGE_DISCONNECTED', `EDA window "${registeredWindowId || 'unregistered'}" disconnected`);
        if (!registeredWindowId) {
          return;
        }
        const current = windows.get(registeredWindowId);
        // Only evict if this socket is still the active owner for windowId.
        if (current && current.ws === ws) {
          windows.delete(registeredWindowId);
        }
      });
    },
  });

  // Periodic zombie sweeper to remove silent/frozen EDA sockets cleanly.
  const sweepIntervalMs = Math.max(500, Math.min(10_000, Math.floor(config.zombieTimeoutMs / 3)));
  const sweeper = setInterval(() => {
    const now = Date.now();
    for (const [wid, entry] of windows) {
      if (now - entry.lastSeenAt > config.zombieTimeoutMs) {
        rejectPendingForSocket(entry.ws, 'BRIDGE_DISCONNECTED', `EDA window "${wid}" timed out (zombie connection)`);
        windows.delete(wid);
        entry.ws.close(1001, 'heartbeat silence timeout');
      }
    }
  }, sweepIntervalMs);
  sweeper.unref();

  function closeAll() {
    clearInterval(sweeper);
    for (const [, entry] of pending) {
      clearTimeout(entry.timer);
      const err = new Error('Bridge shutting down');
      err.statusCode = 503;
      err.errorCode = 'BRIDGE_DISCONNECTED';
      entry.reject(err);
    }
    pending.clear();
    for (const entry of windows.values()) {
      entry.ws.close(1001, 'bridge shutdown');
    }
    windows.clear();
    httpServer.close();
  }

  function tryListenPort(port) {
    return new Promise((resolve, reject) => {
      const onError = (err) => {
        httpServer.off('listening', onListening);
        reject(err);
      };
      const onListening = () => {
        httpServer.off('error', onError);
        boundPort = port;
        resolve(port);
      };
      httpServer.once('error', onError);
      httpServer.once('listening', onListening);
      httpServer.listen(port, config.host);
    });
  }

  async function listen() {
    const ports = config.explicitPort !== null
      ? [config.explicitPort]
      : Array.from({ length: PORT_END - PORT_START + 1 }, (_, i) => PORT_START + i);

    let lastErr = null;
    for (const port of ports) {
      try {
        await tryListenPort(port);
        return port;
      } catch (err) {
        lastErr = err;
        if (err && err.code === 'EADDRINUSE' && config.explicitPort === null) {
          continue;
        }
        throw err;
      }
    }
    throw new Error(`No available loopback port in ${PORT_START}-${PORT_END}: ${lastErr?.message || 'in use'}`);
  }

  return { listen, closeAll, bridgeEpoch };
}

async function main() {
  const config = loadConfig(process.argv.slice(2), process.env);
  const bridge = createBridge(config);

  const shutdown = () => {
    bridge.closeAll();
    setTimeout(() => process.exit(0), 50).unref();
  };

  process.on('SIGINT', shutdown);
  process.on('SIGTERM', shutdown);

  if (config.exitOnStdinEof) {
    process.stdin.resume();
    process.stdin.on('end', shutdown);
    process.stdin.on('close', shutdown);
  }

  const port = await bridge.listen();

  if (config.generated) {
    process.stderr.write(JSON.stringify({ event: 'generated_token', token: config.token }) + '\n');
  }
  // Never emit the secret Bearer token on stdout.
  process.stdout.write(
    JSON.stringify({
      event: 'ready',
      service: SERVICE_ID,
      host: config.host,
      port,
      bridge_epoch: bridge.bridgeEpoch,
      auth_required: true,
      pid: process.pid,
    }) + '\n',
  );
}

main().catch((err) => {
  process.stderr.write(JSON.stringify({ event: 'error', message: err.message }) + '\n');
  process.exit(1);
});
