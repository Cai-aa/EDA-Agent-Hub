"""Audited, strictly read-only JS templates for the EasyEDA Run API Gateway track.

Security invariants:
- No arbitrary JavaScript or agent-supplied code is ever accepted.
- Every template is a closed, read-only package-owned query (`eda.*` only).
- All parameters are strictly serialized via `json.dumps(..., ensure_ascii=True,
  allow_nan=False)` and double-encoded into a single ASCII string literal parsed
  at runtime via `Object.freeze(JSON.parse(...))` so untrusted values (quotes,
  backticks, newlines, JS payloads) can ONLY ever be inert JSON data.
- Zero write, save, reload, or fabrication export templates exist here; Gateway
  compatibility track is strictly read-only until host-certified persistence
  barriers are verified on target V3.2+/web hosts.
"""
from __future__ import annotations

import json
from typing import Any

from ..models import EdaError

MAX_COMPILED_BYTES = 128_000


def compile_template(body: str, args: dict[str, Any]) -> str:
    """Safely bind JSON-serializable arguments into a fixed audited template."""
    if not isinstance(body, str) or not body.strip():
        raise EdaError("CHECK_ERROR", "Gateway template body must be non-empty")
    if not isinstance(args, dict):
        raise EdaError("INVALID_ARGUMENT", "Gateway template arguments must be an object")
    try:
        raw_json = json.dumps(args, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise EdaError("INVALID_ARGUMENT", "Gateway template arguments must be finite JSON values") from exc
    encoded_literal = json.dumps(raw_json, ensure_ascii=True)
    compiled = f"const a = Object.freeze(JSON.parse({encoded_literal}));\n{body}"
    if len(compiled.encode("utf-8")) > MAX_COMPILED_BYTES:
        raise EdaError("RESULT_TOO_LARGE", "Compiled gateway query exceeds size bound")
    return compiled


ENUMERATE = """
const project = await eda.dmt_Project.getCurrentProjectInfo();
if (!project?.uuid) throw new Error('TARGET_MISMATCH: no active project');
const schematics = await eda.dmt_Schematic.getAllSchematicsInfo();
const current = await eda.dmt_SelectControl.getCurrentDocumentInfo();
const pcbs = typeof eda.dmt_Pcb?.getAllPcbsInfo === 'function' ? await eda.dmt_Pcb.getAllPcbsInfo() : [];
const boards = typeof eda.dmt_Board?.getAllBoardsInfo === 'function' ? await eda.dmt_Board.getAllBoardsInfo() : [];
return {
  project,
  schematics: Array.isArray(schematics) ? schematics : [],
  pcbs: Array.isArray(pcbs) ? pcbs : [],
  boards: Array.isArray(boards) ? boards : [],
  current: current ?? null,
};
"""

SCH_PREAMBLE = """
const project = await eda.dmt_Project.getCurrentProjectInfo();
const current = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (
  project?.uuid !== a.project_id ||
  current?.uuid !== a.document_id ||
  current?.parentProjectUuid !== a.project_id ||
  current?.documentType !== 1
) {
  throw new Error('TARGET_MISMATCH: project/page changed');
}
const schematics = await eda.dmt_Schematic.getAllSchematicsInfo();
const schematic = Array.isArray(schematics)
  ? schematics.find((s) => Array.isArray(s.page) && s.page.some((p) => p.uuid === a.document_id))
  : null;
const page = schematic?.page?.find((p) => p.uuid === a.document_id);
if (!page) throw new Error('TARGET_MISMATCH: page not enumerated');
const identity = { projectId: a.project_id, schematicName: schematic.name, pageName: page.name };
"""

SCH_SNAPSHOT = SCH_PREAMBLE + """
let readinessMode = 'none';
if (typeof eda.sch_Document?.waitForAllDocsConsistent === 'function') {
  const consistent = await eda.sch_Document.waitForAllDocsConsistent({ timeoutMs: a.timeout_ms ?? 10000 });
  if (consistent?.ok !== true) throw new Error('CANVAS_UNAVAILABLE');
  readinessMode = 'sch_Document.waitForAllDocsConsistent';
} else if (typeof eda.dmt_EditorControl?.waitForDocumentReady === 'function' && current.tabId) {
  const ready = await eda.dmt_EditorControl.waitForDocumentReady(current.tabId, a.timeout_ms ?? 10000);
  if (ready !== true) throw new Error('CANVAS_UNAVAILABLE');
  readinessMode = 'dmt_EditorControl.waitForDocumentReady';
}
const components = [];
let componentApi = 'eda.sch_PrimitiveComponent.getAll';
if (
  typeof eda.sch_SourcePrimitiveComponent?.get === 'function' &&
  typeof eda.sch_PrimitiveComponent?.getAllPrimitiveId === 'function'
) {
  componentApi = 'eda.sch_SourcePrimitiveComponent.get';
  const ids = await eda.sch_PrimitiveComponent.getAllPrimitiveId();
  if (!Array.isArray(ids) || ids.length > 1000) throw new Error('RESULT_TOO_LARGE');
  for (const primitiveId of ids) {
    const result = await eda.sch_SourcePrimitiveComponent.get({ ...identity, primitiveId });
    if (result?.ok !== true) throw new Error('SOURCE_READ_FAILED');
    components.push(result.value);
  }
} else if (typeof eda.sch_PrimitiveComponent?.getAll === 'function') {
  const rawComps = await eda.sch_PrimitiveComponent.getAll();
  if (!Array.isArray(rawComps) || rawComps.length > 1000) throw new Error('RESULT_TOO_LARGE');
  for (const c of rawComps) {
    const cid = c.getState_PrimitiveId();
    const otherProps = typeof c.getState_OtherProperty === 'function' ? (c.getState_OtherProperty() ?? {}) : {};
    const props = {
      ...(typeof otherProps === 'object' && otherProps ? otherProps : {}),
      Designator: String(c.getState_Designator?.() ?? ''),
      Name: String(c.getState_Name?.() ?? ''),
      'Unique ID': String(c.getState_UniqueId?.() ?? ''),
    };
    const pinsRaw = typeof eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId === 'function'
      ? await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(cid)
      : [];
    const pins = (Array.isArray(pinsRaw) ? pinsRaw : []).map((p) => ({
      primitiveId: String(p.getState_PrimitiveId?.() ?? ''),
      pinNumber: String(p.getState_PinNumber?.() ?? ''),
      pinName: String(p.getState_PinName?.() ?? ''),
      x: p.getState_X?.(),
      y: p.getState_Y?.(),
    }));
    components.push({
      primitiveId: cid,
      designator: String(c.getState_Designator?.() ?? ''),
      name: String(c.getState_Name?.() ?? ''),
      uniqueId: String(c.getState_UniqueId?.() ?? ''),
      subPartName: String(c.getState_SubPartName?.() ?? ''),
      x: c.getState_X?.(),
      y: c.getState_Y?.(),
      rotation: c.getState_Rotation?.() ?? 0,
      mirror: Boolean(c.getState_Mirror?.() ?? false),
      properties: props,
      pins,
    });
  }
} else {
  throw new Error('UNSUPPORTED_CAPABILITY: schematic component reader unavailable');
}
components.sort((u, v) => String(u.primitiveId ?? '').localeCompare(String(v.primitiveId ?? '')));
if (typeof eda.sch_Netlist?.getNetlist !== 'function') {
  throw new Error('UNSUPPORTED_CAPABILITY: eda.sch_Netlist.getNetlist unavailable');
}
const netlist = await eda.sch_Netlist.getNetlist('JLCEDA');
const finalFocus = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (finalFocus?.uuid !== a.document_id || finalFocus?.parentProjectUuid !== a.project_id) {
  throw new Error('TARGET_MISMATCH');
}
return { current, identity, components, netlist, readinessMode, componentApi };
"""

SCH_PINS = SCH_PREAMBLE + """
if (typeof eda.sch_SourcePin?.getGeometry === 'function') {
  const raw = await eda.sch_SourcePin.getGeometry({ ...identity, primitiveId: a.component_id });
  return { api: 'eda.sch_SourcePin.getGeometry', sourceEnvelope: true, raw };
}
if (typeof eda.sch_PrimitiveComponent?.getAllPinsByPrimitiveId === 'function') {
  const pinsRaw = await eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId(a.component_id);
  if (!Array.isArray(pinsRaw)) throw new Error('SOURCE_READ_FAILED');
  const pins = pinsRaw.map((p) => ({
    primitiveId: String(p.getState_PrimitiveId?.() ?? ''),
    pinNumber: String(p.getState_PinNumber?.() ?? ''),
    pinName: String(p.getState_PinName?.() ?? ''),
    x: p.getState_X?.(),
    y: p.getState_Y?.(),
  }));
  return { api: 'eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId', sourceEnvelope: false, pins };
}
throw new Error('UNSUPPORTED_CAPABILITY: schematic pin reader unavailable');
"""

SCH_CHECK = SCH_PREAMBLE + """
if (typeof eda.sch_Drc?.check !== 'function') {
  throw new Error('UNSUPPORTED_CAPABILITY: eda.sch_Drc.check unavailable');
}
const raw = await eda.sch_Drc.check(true, false, true);
return { api: 'eda.sch_Drc.check', raw };
"""

LIBRARY_SEARCH = SCH_PREAMBLE + """
if (typeof eda.lib_Device?.search !== 'function') {
  throw new Error('UNSUPPORTED_CAPABILITY: eda.lib_Device.search unavailable');
}
return await eda.lib_Device.search(a.query, undefined, undefined, undefined, a.limit, 1);
"""

LIBRARY_DEVICE = SCH_PREAMBLE + """
if (typeof eda.lib_Device?.get !== 'function') {
  throw new Error('UNSUPPORTED_CAPABILITY: eda.lib_Device.get unavailable');
}
const device = await eda.lib_Device.get(a.device_id, a.library_id);
const symbol = device?.association?.symbol;
if (!symbol?.uuid || !symbol?.libraryUuid) throw new Error('LIBRARY_UNAVAILABLE');
let geometry = null;
if (typeof eda.lib_Symbol?.getGeometry === 'function') {
  geometry = await eda.lib_Symbol.getGeometry(symbol.uuid, symbol.libraryUuid, device.subPartNames?.[0]);
}
if (!geometry) throw new Error('LIBRARY_UNAVAILABLE');
return { device, geometry };
"""

PCB_PREAMBLE = """
const project = await eda.dmt_Project.getCurrentProjectInfo();
const current = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (
  project?.uuid !== a.project_id ||
  current?.uuid !== a.document_id ||
  current?.parentProjectUuid !== a.project_id ||
  current?.documentType !== 3
) {
  throw new Error('TARGET_MISMATCH: project/pcb changed');
}
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
const pcb = Array.isArray(pcbs) ? pcbs.find((p) => p.uuid === a.document_id) : null;
if (!pcb) throw new Error('TARGET_MISMATCH: pcb not enumerated');
const boards = typeof eda.dmt_Board?.getAllBoardsInfo === 'function' ? await eda.dmt_Board.getAllBoardsInfo() : [];
const board = Array.isArray(boards) ? boards.find((b) => b.pcb?.uuid === a.document_id) || null : null;
"""

PCB_SNAPSHOT = PCB_PREAMBLE + """
let readinessMode = 'none';
if (typeof eda.dmt_EditorControl?.waitForDocumentReady === 'function' && current.tabId) {
  const ready = await eda.dmt_EditorControl.waitForDocumentReady(current.tabId, a.timeout_ms ?? 10000);
  if (ready !== true) throw new Error('CANVAS_UNAVAILABLE');
  readinessMode = 'dmt_EditorControl.waitForDocumentReady';
}
const origin = typeof eda.pcb_Document?.getCanvasOrigin === 'function' ? await eda.pcb_Document.getCanvasOrigin() : null;
const layersRaw = await eda.pcb_Layer.getAllLayers();
const layers = (Array.isArray(layersRaw) ? layersRaw : [])
  .filter((l) => l.layerStatus !== 0)
  .map((l) => ({
    id: l.id,
    name: String(l.name ?? ''),
    type: String(l.type ?? ''),
    status: l.layerStatus,
    locked: Boolean(l.locked),
  }));
const compsRaw = await eda.pcb_PrimitiveComponent.getAll();
if (!Array.isArray(compsRaw) || compsRaw.length > 2000) throw new Error('RESULT_TOO_LARGE');
const compPadIds = new Set();
const components = [];
for (const c of compsRaw) {
  const cid = c.getState_PrimitiveId();
  const pinsRaw = await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(cid);
  const pins = [];
  for (const p of Array.isArray(pinsRaw) ? pinsRaw : []) {
    const pid = p.getState_PrimitiveId();
    compPadIds.add(pid);
    const connRaw = typeof p.getConnectedPrimitives === 'function' ? await p.getConnectedPrimitives(false) : [];
    const connected = (Array.isArray(connRaw) ? connRaw : []).map((x) => ({
      primitiveId: x.getState_PrimitiveId(),
      primitiveType: String(x.getState_PrimitiveType?.() ?? ''),
    }));
    connected.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
    pins.push({
      primitiveId: pid,
      parentComponentId: cid,
      padNumber: String(p.getState_PadNumber?.() ?? ''),
      net: String(p.getState_Net?.() ?? ''),
      layer: p.getState_Layer?.(),
      x: p.getState_X?.(),
      y: p.getState_Y?.(),
      rotation: p.getState_Rotation?.(),
      pad: p.getState_Pad?.(),
      hole: p.getState_Hole?.(),
      padType: p.getState_PadType?.(),
      locked: Boolean(p.getState_PrimitiveLock?.()),
      connectedPrimitives: connected,
    });
  }
  pins.sort((u, v) => u.padNumber.localeCompare(v.padNumber) || u.primitiveId.localeCompare(v.primitiveId));
  const fp = c.getState_Footprint?.();
  components.push({
    primitiveId: cid,
    designator: String(c.getState_Designator?.() ?? ''),
    name: String(c.getState_Name?.() ?? ''),
    uniqueId: String(c.getState_UniqueId?.() ?? ''),
    footprint: fp ? { uuid: fp.uuid, libraryUuid: fp.libraryUuid, name: String(fp.name ?? '') } : null,
    layer: c.getState_Layer?.(),
    x: c.getState_X?.(),
    y: c.getState_Y?.(),
    rotation: c.getState_Rotation?.(),
    locked: Boolean(c.getState_PrimitiveLock?.()),
    addIntoBom: Boolean(c.getState_AddIntoBom?.() ?? true),
    pins,
  });
}
components.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const allPadsRaw = await eda.pcb_PrimitivePad.getAll();
const freePads = [];
for (const p of Array.isArray(allPadsRaw) ? allPadsRaw : []) {
  const pid = p.getState_PrimitiveId();
  if (compPadIds.has(pid)) continue;
  freePads.push({
    primitiveId: pid,
    parentComponentId: null,
    padNumber: String(p.getState_PadNumber?.() ?? ''),
    net: String(p.getState_Net?.() ?? ''),
    layer: p.getState_Layer?.(),
    x: p.getState_X?.(),
    y: p.getState_Y?.(),
    rotation: p.getState_Rotation?.(),
    pad: p.getState_Pad?.(),
    hole: p.getState_Hole?.(),
    padType: p.getState_PadType?.(),
    locked: Boolean(p.getState_PrimitiveLock?.()),
  });
}
freePads.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const linesRaw = await eda.pcb_PrimitiveLine.getAll();
if (!Array.isArray(linesRaw) || linesRaw.length > 20000) throw new Error('RESULT_TOO_LARGE');
const lines = linesRaw.map((l) => ({
  primitiveId: l.getState_PrimitiveId(),
  net: String(l.getState_Net?.() ?? ''),
  layer: l.getState_Layer?.(),
  startX: l.getState_StartX?.(),
  startY: l.getState_StartY?.(),
  endX: l.getState_EndX?.(),
  endY: l.getState_EndY?.(),
  width: l.getState_LineWidth?.(),
  locked: Boolean(l.getState_PrimitiveLock?.()),
}));
lines.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const arcsRaw = typeof eda.pcb_PrimitiveArc?.getAll === 'function' ? await eda.pcb_PrimitiveArc.getAll() : [];
if (!Array.isArray(arcsRaw) || arcsRaw.length > 10000) throw new Error('RESULT_TOO_LARGE');
const arcs = arcsRaw.map((r) => ({
  primitiveId: r.getState_PrimitiveId(),
  net: String(r.getState_Net?.() ?? ''),
  layer: r.getState_Layer?.(),
  startX: r.getState_StartX?.(),
  startY: r.getState_StartY?.(),
  endX: r.getState_EndX?.(),
  endY: r.getState_EndY?.(),
  arcAngle: r.getState_ArcAngle?.(),
  width: r.getState_LineWidth?.(),
  locked: Boolean(r.getState_PrimitiveLock?.()),
}));
arcs.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const viasRaw = typeof eda.pcb_PrimitiveVia?.getAll === 'function' ? await eda.pcb_PrimitiveVia.getAll() : [];
if (!Array.isArray(viasRaw) || viasRaw.length > 10000) throw new Error('RESULT_TOO_LARGE');
const vias = viasRaw.map((v) => ({
  primitiveId: v.getState_PrimitiveId(),
  net: String(v.getState_Net?.() ?? ''),
  x: v.getState_X?.(),
  y: v.getState_Y?.(),
  diameter: v.getState_Diameter?.(),
  holeDiameter: v.getState_HoleDiameter?.(),
  viaType: v.getState_ViaType?.(),
  locked: Boolean(v.getState_PrimitiveLock?.()),
}));
vias.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const outlinesRaw = await eda.pcb_PrimitivePolyline.getAll(undefined, 11);
const outlines = (Array.isArray(outlinesRaw) ? outlinesRaw : []).map((pl) => {
  const poly = pl.getState_Polygon?.();
  let pts = null;
  try {
    pts = poly?.discretize?.() ?? null;
  } catch (_) {
    pts = null;
  }
  return {
    primitiveId: pl.getState_PrimitiveId(),
    layer: pl.getState_Layer?.(),
    width: pl.getState_LineWidth?.(),
    source: poly?.getSource?.() ?? null,
    points: pts,
  };
});
outlines.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const netsRaw = typeof eda.pcb_Net?.getAllNets === 'function' ? await eda.pcb_Net.getAllNets() : [];
const nets = (Array.isArray(netsRaw) ? netsRaw : []).map((n) => ({
  net: String(n.net ?? ''),
  length: n.length ?? null,
}));
nets.sort((u, v) => u.net.localeCompare(v.net));
const poursRaw = typeof eda.pcb_PrimitivePour?.getAll === 'function' ? await eda.pcb_PrimitivePour.getAll() : [];
if (!Array.isArray(poursRaw) || poursRaw.length > 2000) throw new Error('RESULT_TOO_LARGE');
const pours = poursRaw.map((p) => ({
  primitiveId: p.getState_PrimitiveId(),
  net: String(p.getState_Net?.() ?? ''),
  layer: p.getState_Layer?.(),
  pourName: String(p.getState_PourName?.() ?? ''),
  pourFillMethod: String(p.getState_PourFillMethod?.() ?? ''),
  pourPriority: p.getState_PourPriority?.(),
  preserveSilos: Boolean(p.getState_PreserveSilos?.()),
  lineWidth: p.getState_LineWidth?.(),
  locked: Boolean(p.getState_PrimitiveLock?.()),
  source: p.getState_ComplexPolygon?.()?.getSource?.() ?? null,
}));
pours.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const pouredRaw = typeof eda.pcb_PrimitivePoured?.getAll === 'function' ? await eda.pcb_PrimitivePoured.getAll() : [];
const poured = (Array.isArray(pouredRaw) ? pouredRaw : []).map((p) => ({
  primitiveId: p.getState_PrimitiveId(),
  pourPrimitiveId: String(p.getState_PourPrimitiveId?.() ?? ''),
  fillCount: (p.getState_PourFills?.() ?? []).length,
}));
poured.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
const ratItems = [];
let ratTrunc = false;
let ratTotal = 0;
if (typeof eda.pcb_Document?.getRatlines === 'function') {
  let cursor = undefined;
  for (let pg = 0; pg < 10; pg++) {
    const opts = cursor ? { limit: 200, cursor } : { limit: 200 };
    const r = await eda.pcb_Document.getRatlines(opts);
    if (!r || !Array.isArray(r.items)) break;
    for (const it of r.items) {
      ratItems.push({
        primitiveId: String(it.primitiveId ?? ''),
        net: String(it.net ?? ''),
        startId: String(it.startId ?? ''),
        endId: String(it.endId ?? ''),
        start: it.start,
        end: it.end,
        length: it.length,
        locked: Boolean(it.locked),
      });
    }
    if (typeof r.total === 'number') ratTotal = r.total;
    if (!r.hasMore || !r.nextCursor) {
      ratTrunc = false;
      break;
    }
    cursor = r.nextCursor;
    ratTrunc = true;
  }
  ratItems.sort((u, v) => u.primitiveId.localeCompare(v.primitiveId));
}
const ratlines = { items: ratItems, total: ratTotal || ratItems.length, truncated: ratTrunc };
const pcbNetlist = typeof eda.pcb_Net?.getNetlist === 'function' ? await eda.pcb_Net.getNetlist('JLCEDA') : '';
const finalFocus = await eda.dmt_SelectControl.getCurrentDocumentInfo();
if (finalFocus?.uuid !== a.document_id || finalFocus?.parentProjectUuid !== a.project_id || finalFocus?.documentType !== 3) {
  throw new Error('TARGET_MISMATCH');
}
return {
  current,
  pcb: { uuid: pcb.uuid, name: pcb.name, parentBoardName: pcb.parentBoardName ?? null },
  board: board
    ? {
        uuid: board.uuid,
        name: board.name,
        schematicUuid: board.schematic?.uuid ?? null,
        schematicName: board.schematic?.name ?? null,
      }
    : null,
  origin,
  layers,
  components,
  freePads,
  lines,
  arcs,
  vias,
  outlines,
  nets,
  pours,
  poured,
  ratlines,
  pcbNetlist,
  readinessMode,
};
"""

PCB_CHECK = PCB_PREAMBLE + """
if (typeof eda.dmt_EditorControl?.waitForDocumentReady === 'function' && current.tabId) {
  const ready = await eda.dmt_EditorControl.waitForDocumentReady(current.tabId, a.timeout_ms ?? 10000);
  if (ready !== true) throw new Error('CANVAS_UNAVAILABLE');
}
if (typeof eda.pcb_Drc?.checkDetailed === 'function') {
  try {
    const result = await eda.pcb_Drc.checkDetailed({ includeGroups: true });
    return { ok: true, detailed: true, api: 'eda.pcb_Drc.checkDetailed', result };
  } catch (err) {
    const msg = String(err?.message ?? err ?? '');
    if (msg.includes('INCOMPLETE_RESULT')) {
      return { ok: false, detailed: true, incomplete: true, api: 'eda.pcb_Drc.checkDetailed', message: msg };
    }
    throw err;
  }
}
if (typeof eda.pcb_Drc?.check === 'function') {
  const raw = await eda.pcb_Drc.check(true, false, true);
  return { ok: true, detailed: false, api: 'eda.pcb_Drc.check', raw };
}
throw new Error('UNSUPPORTED_CAPABILITY: eda.pcb_Drc unavailable');
"""
