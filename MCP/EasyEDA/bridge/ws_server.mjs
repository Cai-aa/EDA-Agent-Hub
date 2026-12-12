/**
 * Minimal, zero-dependency RFC 6455 WebSocket server for local loopback use.
 *
 * Security invariants:
 * - Only accepts loopback peers (127.0.0.1 / ::ffff:127.0.0.1 / ::1).
 * - Only upgrades the exact configured path (default "/eda").
 * - Requires masked client frames (RFC 6455 Section 5.1) and RSV=0.
 * - Rejects binary frames (1003) and invalid UTF-8 (1007); protocol is JSON text only.
 * - Enforces hard frame and assembled-message byte bounds BEFORE buffering (1009).
 */

import { createHash } from 'node:crypto';
import { EventEmitter } from 'node:events';

const WS_GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11';
const UTF8_DECODER = new TextDecoder('utf-8', { fatal: true });

export const WS_OPEN = 1;
export const WS_CLOSING = 2;
export const WS_CLOSED = 3;

export function isLoopbackAddress(address) {
  if (!address || typeof address !== 'string') {
    return false;
  }
  return address === '127.0.0.1' || address === '::ffff:127.0.0.1' || address === '::1';
}

export function isAllowedHostHeader(hostHeader, expectedPort) {
  if (!hostHeader || typeof hostHeader !== 'string') {
    return false;
  }
  const normalized = hostHeader.trim().toLowerCase();
  return normalized === `127.0.0.1:${expectedPort}` || normalized === `localhost:${expectedPort}`;
}

export function isAllowedEdaOrigin(originHeader) {
  if (originHeader === undefined || originHeader === null || originHeader === '' || originHeader === 'null') {
    return true;
  }
  if (typeof originHeader !== 'string' || originHeader.length > 256) {
    return false;
  }
  const lower = originHeader.trim().toLowerCase();
  if (lower.startsWith('file://') || lower.startsWith('app://')) {
    return true;
  }
  let parsed;
  try {
    parsed = new URL(lower);
  } catch {
    return false;
  }
  if (parsed.protocol === 'https:') {
    const host = parsed.hostname;
    if (
      host === 'pro.lceda.cn' ||
      host === 'lceda.cn' ||
      host.endsWith('.lceda.cn') ||
      host === 'pro.easyeda.com' ||
      host === 'easyeda.com' ||
      host.endsWith('.easyeda.com')
    ) {
      return true;
    }
  }
  if (parsed.protocol === 'http:' && (parsed.hostname === '127.0.0.1' || parsed.hostname === 'localhost')) {
    return true;
  }
  return false;
}

function encodeFrame(opcode, payloadBuffer) {
  const payload = Buffer.isBuffer(payloadBuffer) ? payloadBuffer : Buffer.from(payloadBuffer);
  const length = payload.length;
  let header;
  if (length < 126) {
    header = Buffer.allocUnsafe(2);
    header[0] = 0x80 | (opcode & 0x0f);
    header[1] = length;
  } else if (length <= 0xffff) {
    header = Buffer.allocUnsafe(4);
    header[0] = 0x80 | (opcode & 0x0f);
    header[1] = 126;
    header.writeUInt16BE(length, 2);
  } else {
    header = Buffer.allocUnsafe(10);
    header[0] = 0x80 | (opcode & 0x0f);
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(length), 2);
  }
  return Buffer.concat([header, payload]);
}

function rejectUpgrade(socket, statusCode, statusText, body) {
  const payload = body || statusText;
  const response =
    `HTTP/1.1 ${statusCode} ${statusText}\r\n` +
    'Connection: close\r\n' +
    'Content-Type: text/plain; charset=utf-8\r\n' +
    `Content-Length: ${Buffer.byteLength(payload)}\r\n` +
    '\r\n' +
    payload;
  try {
    socket.end(response);
  } catch {
    socket.destroy();
  }
}

export class LoopbackWebSocket extends EventEmitter {
  constructor(socket, { maxFrameBytes, maxMessageBytes, origin, userAgent }) {
    super();
    this.socket = socket;
    this.maxFrameBytes = maxFrameBytes;
    this.maxMessageBytes = maxMessageBytes;
    this.origin = origin || null;
    this.userAgent = userAgent || null;
    this.readyState = WS_OPEN;
    this._buffer = Buffer.alloc(0);
    this._fragments = [];
    this._fragmentBytes = 0;
    this._inFragmentedText = false;
    this._closedEmitted = false;

    socket.on('data', (chunk) => this._onData(chunk));
    socket.on('error', (err) => {
      this.emit('error', err);
      this._finishClose(1006, 'socket error');
    });
    socket.on('close', () => {
      this._finishClose(1006, 'closed');
    });
    socket.on('end', () => {
      this._finishClose(1000, 'eof');
    });
  }

  sendText(text) {
    if (this.readyState !== WS_OPEN) {
      throw new Error('WebSocket is not open');
    }
    const payload = Buffer.from(String(text), 'utf8');
    if (payload.length > this.maxMessageBytes) {
      throw new Error('Outbound WebSocket message exceeds limit');
    }
    this.socket.write(encodeFrame(0x1, payload));
  }

  sendPing(payload = Buffer.alloc(0)) {
    if (this.readyState !== WS_OPEN) {
      return;
    }
    const buf = Buffer.isBuffer(payload) ? payload : Buffer.from(String(payload), 'utf8');
    if (buf.length > 125) {
      return;
    }
    this.socket.write(encodeFrame(0x9, buf));
  }

  sendPong(payload = Buffer.alloc(0)) {
    if (this.readyState !== WS_OPEN) {
      return;
    }
    const buf = Buffer.isBuffer(payload) ? payload : Buffer.from(String(payload), 'utf8');
    if (buf.length > 125) {
      return;
    }
    this.socket.write(encodeFrame(0xa, buf));
  }

  close(code = 1000, reason = '') {
    if (this.readyState === WS_CLOSED) {
      return;
    }
    const wasOpen = this.readyState === WS_OPEN;
    this.readyState = WS_CLOSING;
    if (wasOpen && !this.socket.destroyed) {
      const reasonBuf = Buffer.from(String(reason).slice(0, 100), 'utf8');
      const payload = Buffer.allocUnsafe(2 + reasonBuf.length);
      payload.writeUInt16BE(code, 0);
      reasonBuf.copy(payload, 2);
      try {
        this.socket.end(encodeFrame(0x8, payload));
      } catch {
        this.socket.destroy();
      }
    } else if (!this.socket.destroyed) {
      this.socket.destroy();
    }
    this._finishClose(code, reason);
  }

  terminate(code = 1006, reason = 'terminated') {
    this.readyState = WS_CLOSED;
    if (!this.socket.destroyed) {
      this.socket.destroy();
    }
    this._finishClose(code, reason);
  }

  _finishClose(code, reason) {
    this.readyState = WS_CLOSED;
    if (this._closedEmitted) {
      return;
    }
    this._closedEmitted = true;
    this._buffer = Buffer.alloc(0);
    this._fragments = [];
    this._fragmentBytes = 0;
    this.emit('close', code, reason);
  }

  _onData(chunk) {
    if (this.readyState !== WS_OPEN) {
      return;
    }
    const maxBuffer = this.maxFrameBytes + 32;
    if (this._buffer.length + chunk.length > maxBuffer) {
      // Check whether the frame header itself already declared an oversized payload
      // before rejecting; even if not, reject to bound memory strictly.
      this.close(1009, 'frame exceeds size limit');
      return;
    }
    this._buffer = this._buffer.length === 0 ? chunk : Buffer.concat([this._buffer, chunk]);

    while (this.readyState === WS_OPEN && this._buffer.length >= 2) {
      const b0 = this._buffer[0];
      const b1 = this._buffer[1];
      const fin = (b0 & 0x80) !== 0;
      const rsv = b0 & 0x70;
      const opcode = b0 & 0x0f;
      const masked = (b1 & 0x80) !== 0;
      let length = b1 & 0x7f;
      let offset = 2;

      if (rsv !== 0) {
        this.close(1002, 'non-zero RSV bits are not supported');
        return;
      }
      if (!masked) {
        this.close(1002, 'client frames must be masked');
        return;
      }

      if (length === 126) {
        if (this._buffer.length < offset + 2) {
          return;
        }
        length = this._buffer.readUInt16BE(offset);
        offset += 2;
      } else if (length === 127) {
        if (this._buffer.length < offset + 8) {
          return;
        }
        const bigLen = this._buffer.readBigUInt64BE(offset);
        if (bigLen > BigInt(this.maxFrameBytes)) {
          this.close(1009, 'frame exceeds size limit');
          return;
        }
        length = Number(bigLen);
        offset += 8;
      }

      if (length > this.maxFrameBytes) {
        this.close(1009, 'frame exceeds size limit');
        return;
      }

      const isControl = (opcode & 0x08) !== 0;
      if (isControl && (!fin || length > 125)) {
        this.close(1002, 'invalid control frame');
        return;
      }

      const frameTotal = offset + 4 + length;
      if (this._buffer.length < frameTotal) {
        return;
      }

      const maskKey = this._buffer.subarray(offset, offset + 4);
      const maskedPayload = this._buffer.subarray(offset + 4, frameTotal);
      this._buffer = this._buffer.subarray(frameTotal);

      const payload = Buffer.allocUnsafe(length);
      for (let i = 0; i < length; i++) {
        payload[i] = maskedPayload[i] ^ maskKey[i & 3];
      }

      if (opcode === 0x8) {
        // Close
        let closeCode = 1000;
        let closeReason = '';
        if (payload.length >= 2) {
          closeCode = payload.readUInt16BE(0);
          try {
            closeReason = UTF8_DECODER.decode(payload.subarray(2));
          } catch {
            closeCode = 1007;
            closeReason = 'invalid utf-8 in close reason';
          }
        }
        this.close(closeCode, closeReason);
        return;
      }

      if (opcode === 0x9) {
        // Ping
        this.sendPong(payload);
        this.emit('ping', payload);
        continue;
      }

      if (opcode === 0xa) {
        // Pong
        this.emit('pong', payload);
        continue;
      }

      if (opcode === 0x2) {
        this.close(1003, 'binary frames are unsupported');
        return;
      }

      if (opcode === 0x1) {
        if (this._inFragmentedText) {
          this.close(1002, 'unexpected new text frame while fragmented message is in progress');
          return;
        }
        if (fin) {
          this._deliverText(payload);
        } else {
          if (payload.length > this.maxMessageBytes) {
            this.close(1009, 'message exceeds size limit');
            return;
          }
          this._inFragmentedText = true;
          this._fragments = [payload];
          this._fragmentBytes = payload.length;
        }
        continue;
      }

      if (opcode === 0x0) {
        if (!this._inFragmentedText) {
          this.close(1002, 'unexpected continuation frame');
          return;
        }
        this._fragmentBytes += payload.length;
        if (this._fragmentBytes > this.maxMessageBytes) {
          this.close(1009, 'fragmented message exceeds size limit');
          return;
        }
        this._fragments.push(payload);
        if (fin) {
          const combined = Buffer.concat(this._fragments, this._fragmentBytes);
          this._fragments = [];
          this._fragmentBytes = 0;
          this._inFragmentedText = false;
          this._deliverText(combined);
        }
        continue;
      }

      this.close(1002, `unsupported opcode ${opcode}`);
      return;
    }
  }

  _deliverText(buffer) {
    let text;
    try {
      text = UTF8_DECODER.decode(buffer);
    } catch {
      this.close(1007, 'invalid utf-8 payload');
      return;
    }
    this.emit('message', text);
  }
}

export function attachLoopbackWebSocketServer(
  httpServer,
  {
    expectedPath = '/eda',
    getPort,
    maxFrameBytes = 512 * 1024,
    maxMessageBytes = 512 * 1024,
    maxConnections = 32,
    onConnection,
  },
) {
  let activeConnections = 0;

  httpServer.on('upgrade', (req, socket, head) => {
    if (!isLoopbackAddress(req.socket.remoteAddress)) {
      rejectUpgrade(socket, 403, 'Forbidden', 'Loopback connections only');
      return;
    }

    const boundPort = typeof getPort === 'function' ? getPort() : null;
    if (boundPort && !isAllowedHostHeader(req.headers.host, boundPort)) {
      rejectUpgrade(socket, 403, 'Forbidden', 'Invalid Host header');
      return;
    }

    const urlPath = (req.url || '').split('?')[0];
    if (req.method !== 'GET' || urlPath !== expectedPath) {
      rejectUpgrade(socket, 404, 'Not Found', 'Unknown WebSocket endpoint');
      return;
    }

    if (!isAllowedEdaOrigin(req.headers.origin)) {
      rejectUpgrade(socket, 403, 'Forbidden', 'Disallowed WebSocket Origin');
      return;
    }

    const upgrade = String(req.headers.upgrade || '').toLowerCase();
    const connection = String(req.headers.connection || '').toLowerCase();
    const version = String(req.headers['sec-websocket-version'] || '').trim();
    const key = String(req.headers['sec-websocket-key'] || '').trim();

    if (
      upgrade !== 'websocket' ||
      !connection.split(',').some((part) => part.trim() === 'upgrade') ||
      version !== '13' ||
      !/^[A-Za-z0-9+/]{22}==$/.test(key)
    ) {
      rejectUpgrade(socket, 400, 'Bad Request', 'Invalid WebSocket handshake');
      return;
    }

    if (activeConnections >= maxConnections) {
      rejectUpgrade(socket, 503, 'Service Unavailable', 'Too many WebSocket connections');
      return;
    }

    const accept = createHash('sha1').update(key + WS_GUID).digest('base64');
    socket.write(
      'HTTP/1.1 101 Switching Protocols\r\n' +
        'Upgrade: websocket\r\n' +
        'Connection: Upgrade\r\n' +
        `Sec-WebSocket-Accept: ${accept}\r\n` +
        '\r\n',
    );
    socket.setNoDelay(true);

    activeConnections += 1;
    const ws = new LoopbackWebSocket(socket, {
      maxFrameBytes,
      maxMessageBytes,
      origin: req.headers.origin,
      userAgent: req.headers['user-agent'],
    });
    ws.on('close', () => {
      activeConnections = Math.max(0, activeConnections - 1);
    });

    if (typeof onConnection === 'function') {
      onConnection(ws, req);
    }
    if (head && head.length > 0) {
      ws._onData(head);
    }
  });
}
