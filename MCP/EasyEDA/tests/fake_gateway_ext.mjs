/**
 * Self-owned test-only simulator of the official `easyeda/eext-run-api-gateway`
 * extension WebSocket client.
 *
 * Connects to ws://127.0.0.1:<port>/eda, verifies the `easyeda-bridge`
 * handshake, registers a `windowId`, responds to `ping`/`pong`, and executes
 * incoming `execute` payloads via real `new AsyncFunction('eda', msg.code)`
 * against an in-memory mock `eda` API (schematic + PCB, V4 Source or V3.2 mode).
 *
 * Never modifies any user EDA installation or config.
 */

import { createHash, randomBytes } from 'node:crypto';
import { createConnection } from 'node:net';

const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;

function createMaskedFrame(opcode, payloadBuffer) {
  const payload = Buffer.isBuffer(payloadBuffer) ? payloadBuffer : Buffer.from(payloadBuffer);
  const length = payload.length;
  const mask = randomBytes(4);
  let header;
  if (length < 126) {
    header = Buffer.allocUnsafe(2);
    header[0] = 0x80 | (opcode & 0x0f);
    header[1] = 0x80 | length;
  } else if (length <= 0xffff) {
    header = Buffer.allocUnsafe(4);
    header[0] = 0x80 | (opcode & 0x0f);
    header[1] = 0x80 | 126;
    header.writeUInt16BE(length, 2);
  } else {
    header = Buffer.allocUnsafe(10);
    header[0] = 0x80 | (opcode & 0x0f);
    header[1] = 0x80 | 127;
    header.writeBigUInt64BE(BigInt(length), 2);
  }
  const masked = Buffer.allocUnsafe(length);
  for (let i = 0; i < length; i++) {
    masked[i] = payload[i] ^ mask[i & 3];
  }
  return Buffer.concat([header, mask, masked]);
}

function buildMockEda(mode, state) {
  const projectId = state.projectId || 'gw-project-1';
  const schPageId = state.schPageId || 'gw-page-1';
  const pcbDocId = state.pcbDocId || 'gw-pcb-1';
  const activeKind = state.activeKind || 'SCH_PAGE'; // 'SCH_PAGE' or 'PCB'

  const netlistObj = {
    version: '2.0.0',
    projectId,
    components: {
      'uid-r1': {
        props: { Designator: 'R1' },
        pinInfoMap: {
          '1': { number: '1', net: 'VCC' },
          '2': { number: '2', net: 'SIG_A' },
        },
      },
      'uid-r2': {
        props: { Designator: 'R2' },
        pinInfoMap: {
          '1': { number: '1', net: 'SIG_A' },
          '2': { number: '2', net: 'GND' },
        },
      },
    },
  };
  const netlistJson = JSON.stringify(netlistObj);

  const schComponents = [
    {
      primitiveId: 'c1',
      designator: 'R1',
      name: 'RES_10K',
      uniqueId: 'uid-r1',
      subPartName: '',
      x: 100,
      y: 200,
      rotation: 0,
      mirror: false,
      properties: { Designator: 'R1', Value: '10k', 'Unique ID': 'uid-r1' },
      pins: [
        { primitiveId: 'c1-p1', pinNumber: '1', pinName: '1', x: 90, y: 200 },
        { primitiveId: 'c1-p2', pinNumber: '2', pinName: '2', x: 110, y: 200 },
      ],
    },
    {
      primitiveId: 'c2',
      designator: 'R2',
      name: 'RES_10K',
      uniqueId: 'uid-r2',
      subPartName: '',
      x: 300,
      y: 200,
      rotation: 0,
      mirror: false,
      properties: { Designator: 'R2', Value: '10k', 'Unique ID': 'uid-r2' },
      pins: [
        { primitiveId: 'c2-p1', pinNumber: '1', pinName: '1', x: 290, y: 200 },
        { primitiveId: 'c2-p2', pinNumber: '2', pinName: '2', x: 310, y: 200 },
      ],
    },
  ];

  const makePad = (spec) => ({
    getState_PrimitiveId: () => spec.id,
    getState_PadNumber: () => spec.num,
    getState_Net: () => spec.net,
    getState_Layer: () => spec.layer,
    getState_X: () => spec.x,
    getState_Y: () => spec.y,
    getState_Rotation: () => 0,
    getState_Pad: () => ['RECT', 40, 40],
    getState_Hole: () => null,
    getState_PadType: () => 'SMD',
    getState_PrimitiveLock: () => false,
    getConnectedPrimitives: async () => [],
  });

  const pcbCompData = [
    {
      id: 'pc1',
      des: 'R1',
      name: 'RES_10K',
      uid: 'uid-r1',
      layer: 1,
      x: 400,
      y: 400,
      pins: [
        makePad({ id: 'pad-r1-1', num: '1', net: 'VCC', layer: 1, x: 380, y: 400 }),
        makePad({ id: 'pad-r1-2', num: '2', net: 'SIG_A', layer: 1, x: 420, y: 400 }),
      ],
    },
    {
      id: 'pc2',
      des: 'R2',
      name: 'RES_10K',
      uid: 'uid-r2',
      layer: 1,
      x: 800,
      y: 400,
      pins: [
        makePad({ id: 'pad-r2-1', num: '1', net: 'SIG_A', layer: 1, x: 780, y: 400 }),
        makePad({ id: 'pad-r2-2', num: '2', net: 'GND', layer: 1, x: 820, y: 400 }),
      ],
    },
  ];

  const eda = {
    dmt_Project: {
      getCurrentProjectInfo: async () => ({
        uuid: projectId,
        name: 'GatewayDemoProject',
        data: [
          { itemType: 'Board', pcb: { uuid: pcbDocId, name: 'PCB1' } },
        ],
      }),
    },
    dmt_Schematic: {
      getAllSchematicsInfo: async () => [
        {
          uuid: 'sch-1',
          name: 'Schematic1',
          page: [{ uuid: schPageId, name: 'P1' }],
        },
      ],
    },
    dmt_Pcb: {
      getAllPcbsInfo: async () => [{ uuid: pcbDocId, name: 'PCB1', parentBoardName: 'Board1' }],
    },
    dmt_Board: {
      getAllBoardsInfo: async () => [
        {
          uuid: 'board-1',
          name: 'Board1',
          pcb: { uuid: pcbDocId, name: 'PCB1' },
          schematic: { uuid: 'sch-1', name: 'Schematic1' },
        },
      ],
    },
    dmt_SelectControl: {
      getCurrentDocumentInfo: async () =>
        activeKind === 'PCB'
          ? { uuid: pcbDocId, parentProjectUuid: projectId, documentType: 3, tabId: 'tab-pcb-1' }
          : { uuid: schPageId, parentProjectUuid: projectId, documentType: 1, tabId: 'tab-sch-1' },
    },
    dmt_EditorControl: {
      waitForDocumentReady: async () => true,
    },
    sch_Netlist: {
      getNetlist: async () => netlistJson,
    },
    sch_Drc: {
      check: async () =>
        state.schDrcBooleanOnly
          ? true
          : [
              {
                rule: 'CHECKFLOATPIN',
                message: 'Floating pin R2.2',
                primitives: ['c2-p2'],
              },
            ],
    },
    lib_Device: {
      search: async (query, _a, _b, _c, limit) => {
        state.lastSearchQuery = query;
        return [
          {
            uuid: 'dev-c25744',
            libraryUuid: 'lib-sys',
            name: '0603_10K',
            supplierId: 'C25744',
            echoQuery: query,
            limit,
          },
        ];
      },
      get: async (deviceId, libraryId) => ({
        uuid: deviceId,
        libraryUuid: libraryId,
        name: '0603_10K',
        subPartNames: [''],
        association: { symbol: { uuid: 'sym-1', libraryUuid: libraryId, type: 2 } },
      }),
    },
    lib_Symbol: {
      getGeometry: async () => ({
        pins: [
          { pinNumber: '1', pinName: '1', x: -10, y: 0 },
          { pinNumber: '2', pinName: '2', x: 10, y: 0 },
        ],
      }),
    },
    pcb_Document: {
      getCanvasOrigin: async () => ({ x: 0, y: 0 }),
      getRatlines: async () => ({
        items: [
          {
            primitiveId: 'rat-1',
            net: 'SIG_A',
            startId: 'pad-r1-2',
            endId: 'pad-r2-1',
            start: { x: 420, y: 400 },
            end: { x: 780, y: 400 },
            length: 360,
            locked: false,
          },
        ],
        total: 1,
        hasMore: false,
      }),
    },
    pcb_Layer: {
      getAllLayers: async () => [
        { id: 1, name: 'TopLayer', type: 'SIGNAL', layerStatus: 1, locked: false },
        { id: 2, name: 'BottomLayer', type: 'SIGNAL', layerStatus: 1, locked: false },
        { id: 11, name: 'BoardOutLine', type: 'OUTLINE', layerStatus: 1, locked: false },
      ],
    },
    pcb_PrimitiveComponent: {
      getAll: async () =>
        pcbCompData.map((c) => ({
          getState_PrimitiveId: () => c.id,
          getState_Designator: () => c.des,
          getState_Name: () => c.name,
          getState_UniqueId: () => c.uid,
          getState_Footprint: () => ({ uuid: 'fp-1', libraryUuid: 'lib-sys', name: 'R0603' }),
          getState_Layer: () => c.layer,
          getState_X: () => c.x,
          getState_Y: () => c.y,
          getState_Rotation: () => 0,
          getState_PrimitiveLock: () => false,
          getState_AddIntoBom: () => true,
        })),
      getAllPinsByPrimitiveId: async (cid) => {
        const found = pcbCompData.find((c) => c.id === cid);
        return found ? found.pins : [];
      },
    },
    pcb_PrimitivePad: {
      getAll: async () => pcbCompData.flatMap((c) => c.pins),
    },
    pcb_PrimitiveLine: { getAll: async () => [] },
    pcb_PrimitiveArc: { getAll: async () => [] },
    pcb_PrimitiveVia: { getAll: async () => [] },
    pcb_PrimitivePolyline: {
      getAll: async () => [
        {
          getState_PrimitiveId: () => 'outline-1',
          getState_Layer: () => 11,
          getState_LineWidth: () => 10,
          getState_Polygon: () => ({
            getSource: () => [0, 0, 'L', 2000, 0, 2000, 1600, 0, 1600, 0, 0],
            discretize: () => {
              throw new Error('Not implemented');
            },
          }),
        },
      ],
    },
    pcb_Net: {
      getAllNets: async () => [
        { net: 'VCC', length: 0 },
        { net: 'SIG_A', length: 0 },
        { net: 'GND', length: 0 },
      ],
      getNetlist: async () => netlistJson,
    },
    pcb_PrimitivePour: { getAll: async () => [] },
    pcb_PrimitivePoured: { getAll: async () => [] },
    pcb_Drc: {
      checkDetailed: async () => ({
        state: 'failed',
        totalCount: 1,
        failedItems: 0,
        violations: [
          {
            ruleName: 'No Connection',
            errorType: 'No Connection',
            message: 'Unrouted net SIG_A between R1.2 and R2.1',
            net: 'SIG_A',
            position: { x: 600, y: 400 },
          },
        ],
        groups: [
          {
            name: 'No Connection',
            count: 1,
          },
        ],
      }),
    },
  };

  if (mode === 'v4') {
    eda.sch_Document = {
      waitForAllDocsConsistent: async () => ({ ok: true }),
    };
    eda.sch_PrimitiveComponent = {
      getAllPrimitiveId: async () => schComponents.map((c) => c.primitiveId),
    };
    eda.sch_SourcePrimitiveComponent = {
      get: async ({ primitiveId }) => {
        const comp = schComponents.find((c) => c.primitiveId === primitiveId);
        return comp ? { ok: true, value: comp } : { ok: false, error: 'not found' };
      },
    };
    eda.sch_SourcePin = {
      getGeometry: async ({ primitiveId }) => {
        const comp = schComponents.find((c) => c.primitiveId === primitiveId);
        return comp ? { ok: true, value: comp.pins } : { ok: false, error: 'not found' };
      },
    };
  } else {
    // V3.2 compatibility mode without sch_SourcePrimitiveComponent / sch_SourcePin
    eda.sch_PrimitiveComponent = {
      getAll: async () =>
        schComponents.map((c) => ({
          getState_PrimitiveId: () => c.primitiveId,
          getState_Designator: () => c.designator,
          getState_Name: () => c.name,
          getState_UniqueId: () => c.uniqueId,
          getState_SubPartName: () => c.subPartName,
          getState_X: () => c.x,
          getState_Y: () => c.y,
          getState_Rotation: () => c.rotation,
          getState_Mirror: () => c.mirror,
          getState_OtherProperty: () => ({ Value: c.properties.Value }),
        })),
      getAllPinsByPrimitiveId: async (cid) => {
        const comp = schComponents.find((c) => c.primitiveId === cid);
        return (comp ? comp.pins : []).map((p) => ({
          getState_PrimitiveId: () => p.primitiveId,
          getState_PinNumber: () => p.pinNumber,
          getState_PinName: () => p.pinName,
          getState_X: () => p.x,
          getState_Y: () => p.y,
        }));
      },
    };
  }

  return eda;
}

export function connectFakeExtension({
  port,
  windowId,
  mode = 'v4',
  activeKind = 'SCH_PAGE',
  projectId = 'gw-project-1',
  schPageId = 'gw-page-1',
  pcbDocId = 'gw-pcb-1',
  origin = 'https://pro.lceda.cn',
  delayMs = 0,
}) {
  return new Promise((resolve, reject) => {
    const key = randomBytes(16).toString('base64');
    const expectedAccept = createHash('sha1')
      .update(key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11')
      .digest('base64');

    const socket = createConnection({ host: '127.0.0.1', port });
    const state = { projectId, schPageId, pcbDocId, activeKind };
    const eda = buildMockEda(mode, state);

    let upgraded = false;
    let buf = Buffer.alloc(0);
    let settled = false;

    const sendJson = (obj) => {
      if (!socket.destroyed) {
        socket.write(createMaskedFrame(0x1, Buffer.from(JSON.stringify(obj), 'utf8')));
      }
    };

    const handleFrame = async (text) => {
      const msg = JSON.parse(text);
      if (msg.type === 'handshake') {
        if (msg.service !== 'easyeda-bridge') {
          socket.destroy();
          if (!settled) {
            settled = true;
            reject(new Error(`Unexpected handshake service: ${msg.service}`));
          }
          return;
        }
        sendJson({ type: 'register', windowId, timestamp: Date.now() });
        if (!settled) {
          settled = true;
          resolve({
            socket,
            sendJson,
            close: () => {
              try {
                socket.write(createMaskedFrame(0x8, Buffer.alloc(0)));
              } catch {}
              socket.end();
            },
          });
        }
        return;
      }
      if (msg.type === 'ping') {
        sendJson({ type: 'pong', id: msg.id, timestamp: Date.now() });
        return;
      }
      if (msg.type === 'execute' && msg.code) {
        if (delayMs > 0) {
          await new Promise((r) => setTimeout(r, delayMs));
        }
        try {
          const fn = new AsyncFunction('eda', msg.code);
          const result = await fn(eda);
          sendJson({
            type: 'result',
            id: msg.id,
            result: result !== undefined ? result : null,
            timestamp: Date.now(),
          });
        } catch (err) {
          sendJson({
            type: 'error',
            id: msg.id,
            error: err instanceof Error ? err.message : String(err),
            timestamp: Date.now(),
          });
        }
      }
    };

    socket.on('connect', () => {
      const lines = [
        'GET /eda HTTP/1.1',
        `Host: 127.0.0.1:${port}`,
        'Upgrade: websocket',
        'Connection: Upgrade',
        `Sec-WebSocket-Key: ${key}`,
        'Sec-WebSocket-Version: 13',
      ];
      if (origin) {
        lines.push(`Origin: ${origin}`);
      }
      socket.write(lines.join('\r\n') + '\r\n\r\n');
    });

    socket.on('data', (chunk) => {
      buf = Buffer.concat([buf, chunk]);
      if (!upgraded) {
        const idx = buf.indexOf('\r\n\r\n');
        if (idx === -1) return;
        const headerText = buf.subarray(0, idx).toString('utf8');
        buf = buf.subarray(idx + 4);
        if (!headerText.startsWith('HTTP/1.1 101') || !headerText.includes(expectedAccept)) {
          socket.destroy();
          if (!settled) {
            settled = true;
            reject(new Error(`Upgrade rejected: ${headerText.split('\r\n')[0]}`));
          }
          return;
        }
        upgraded = true;
      }
      while (buf.length >= 2) {
        const b0 = buf[0];
        const b1 = buf[1];
        const opcode = b0 & 0x0f;
        let len = b1 & 0x7f;
        let off = 2;
        if (len === 126) {
          if (buf.length < 4) return;
          len = buf.readUInt16BE(2);
          off = 4;
        } else if (len === 127) {
          if (buf.length < 10) return;
          len = Number(buf.readBigUInt64BE(2));
          off = 10;
        }
        if (buf.length < off + len) return;
        const payload = buf.subarray(off, off + len);
        buf = buf.subarray(off + len);
        if (opcode === 0x1) {
          void handleFrame(payload.toString('utf8'));
        } else if (opcode === 0x9) {
          socket.write(createMaskedFrame(0xa, payload));
        } else if (opcode === 0x8) {
          socket.end();
          return;
        }
      }
    });

    socket.on('error', (err) => {
      if (!settled) {
        settled = true;
        reject(err);
      }
    });
  });
}

// CLI mode: `node fake_gateway_ext.mjs <port> <windowId> <activeKind> <mode> [projectId]`
if (process.argv[1] && process.argv[1].endsWith('fake_gateway_ext.mjs') && process.argv.length >= 4) {
  const port = Number(process.argv[2]);
  const windowId = process.argv[3];
  const activeKind = process.argv[4] || 'SCH_PAGE';
  const mode = process.argv[5] || 'v4';
  const projectId = process.argv[6] || 'gw-project-1';
  connectFakeExtension({ port, windowId, activeKind, mode, projectId })
    .then((conn) => {
      process.stdout.write(JSON.stringify({ event: 'connected', windowId, port, activeKind, mode }) + '\n');
      process.stdin.resume();
      process.stdin.on('end', () => {
        conn.close();
        process.exit(0);
      });
    })
    .catch((err) => {
      process.stderr.write(JSON.stringify({ event: 'error', message: err.message }) + '\n');
      process.exit(1);
    });
}
