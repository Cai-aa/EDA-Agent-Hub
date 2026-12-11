"""Measured 4.1.128 adapter. Source text is package-owned, never client-supplied.

The vendor only advertises generic help/discover/call MCP tools. These are NOT
forwarded to our clients. Every invocation below has a closed operation and a
fixed async body; values travel exclusively in the JSON args object.
"""
from __future__ import annotations

from decimal import Decimal, DecimalException, localcontext
import hashlib
import json
import math
from ..models import EdaError

MM_PER_MIL = Decimal("0.0254")

VERSION = "4.1.128.eafc08c8"
DESCRIPTORS = {
    "lceda-pro.help": ({"path": "string"}, set()),
    "lceda-pro.discover": ({"query": "string", "limit": "number"}, {"query"}),
    "lceda-pro.call": ({"path": "string", "input": "object"}, {"path"}),
}
ENUMERATE = """
const project=await eda.dmt_Project.getCurrentProjectInfo();
if(!project?.uuid) throw new Error('TARGET_MISMATCH: no project');
const schematics=await eda.dmt_Schematic.getAllSchematicsInfo();
return {project,schematics,current:await eda.dmt_SelectControl.getCurrentDocumentInfo()};
"""
# Validate current target *inside* each fixed invocation. Never activate a page
# implicitly to make a target match; a page switch invalidates the operation.
PREAMBLE = """
const a=__CLI__.args;
const project=await eda.dmt_Project.getCurrentProjectInfo();
const current=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(project?.uuid!==a.project_id || current?.uuid!==a.document_id || current?.parentProjectUuid!==a.project_id || current?.documentType!==1)
 throw new Error('TARGET_MISMATCH: project/page changed');
const schematics=await eda.dmt_Schematic.getAllSchematicsInfo();
const schematic=schematics.find(s=>s.page.some(p=>p.uuid===a.document_id));
const page=schematic?.page.find(p=>p.uuid===a.document_id);
if(!page) throw new Error('TARGET_MISMATCH: page not enumerated');
const identity={projectId:a.project_id,schematicName:schematic.name,pageName:page.name};
"""
SNAPSHOT_FUNCTION = """
const readSnapshot=async()=>{
const consistent=await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:a.timeout_ms??10000});
if(consistent?.ok!==true) throw new Error('CANVAS_UNAVAILABLE');
const ids=await eda.sch_PrimitiveComponent.getAllPrimitiveId();
if(!Array.isArray(ids)||ids.length>1000) throw new Error('RESULT_TOO_LARGE');
const components=[];
for(const primitiveId of ids){
 const result=await eda.sch_SourcePrimitiveComponent.get({...identity,primitiveId});
 if(result?.ok!==true) throw new Error('SOURCE_READ_FAILED');
 components.push(result.value);
}
const netlist=await eda.sch_Netlist.getNetlist('JLCEDA');
const finalFocus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(finalFocus?.uuid!==a.document_id||finalFocus?.parentProjectUuid!==a.project_id) throw new Error('TARGET_MISMATCH');
return {current,identity,components,netlist};
};
"""
SNAPSHOT = PREAMBLE + SNAPSHOT_FUNCTION + "return await readSnapshot();"
PROBE_WRITE = PREAMBLE + """
return {methods:[typeof eda.sch_SourcePrimitiveComponent.update,typeof eda.sch_Document.save,
 typeof eda.sch_SourceDocument.waitForPersistReady,typeof eda.sch_SourceDocument.getPersistState,
 typeof eda.sch_Document.waitForAllDocsConsistent,typeof eda.dmt_EditorControl.closeDocument,
 typeof eda.dmt_EditorControl.openDocument,typeof eda.dmt_EditorControl.waitForDocumentReady],
 extended:{
  place_component:[typeof eda.sch_SourcePrimitiveComponent.add,typeof eda.lib_Device.get,typeof eda.lib_Symbol.getGeometry],
  connect_pins:[typeof eda.sch_SourcePrimitiveWire.add,typeof eda.sch_SourcePin.getGeometry]},
 persist:await eda.sch_SourceDocument.getPersistState({projectId:a.project_id})};
"""
UPDATE = PREAMBLE + SNAPSHOT_FUNCTION + """
const canonical=v=>JSON.stringify(v,(_,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,x[k]])):x);
const before=await readSnapshot();
if(canonical(before)!==canonical(a.expected)) throw new Error('SOURCE_CHANGED: snapshot drift');
const focus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(focus?.uuid!==a.document_id||focus?.parentProjectUuid!==a.project_id) throw new Error('TARGET_MISMATCH');
const component=before.components.find(c=>c.primitiveId===a.component_id);
if(!component) throw new Error('TARGET_MISMATCH');
const options={...identity,primitiveId:a.component_id};
if(a.action==='move_component'){options.x=a.x;options.y=a.y;}
else if(a.action==='set_component_properties'){
 const reserved=new Set(['Symbol','SymbolName','Symbols','Device','DeviceName','Devices','Footprint','FootprintName','Footprints','Unique ID']);
 options.properties=Object.fromEntries(Object.entries(component.properties).filter(([k])=>!reserved.has(k)));
 for(const [key,value] of Object.entries(a.properties)) options.properties[key]=value;
}else throw new Error('UNSUPPORTED_CAPABILITY');
if(!Number.isFinite(a.expires_at_ms)||Date.now()>=a.expires_at_ms) throw new Error('STALE_PREVIEW');
return await eda.sch_SourcePrimitiveComponent.update(options);
"""
PLACE = PREAMBLE + SNAPSHOT_FUNCTION + """
const canonical=v=>JSON.stringify(v,(_,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,x[k]])):x);
const before=await readSnapshot();
if(canonical(before)!==canonical(a.expected)) throw new Error('SOURCE_CHANGED: snapshot drift');
const focus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(focus?.uuid!==a.document_id||focus?.parentProjectUuid!==a.project_id) throw new Error('TARGET_MISMATCH');
const dev=await eda.lib_Device.get(a.device_uuid,a.library_uuid);
if(!dev||dev.uuid!==a.device_uuid||dev.libraryUuid!==a.library_uuid||dev.name!==a.device_name) throw new Error('TARGET_MISMATCH: library device changed');
const options={...identity,libraryUuid:a.library_uuid,name:a.device_name,x:a.x,y:a.y,rotation:a.rotation,mirror:a.mirror};
if(a.designator) options.designator=a.designator;
if(a.properties&&Object.keys(a.properties).length>0) options.properties=a.properties;
if(!Number.isFinite(a.expires_at_ms)||Date.now()>=a.expires_at_ms) throw new Error('STALE_PREVIEW');
return await eda.sch_SourcePrimitiveComponent.add(options);
"""
CONNECT = PREAMBLE + SNAPSHOT_FUNCTION + """
const canonical=v=>JSON.stringify(v,(_,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,x[k]])):x);
const before=await readSnapshot();
if(canonical(before)!==canonical(a.expected)) throw new Error('SOURCE_CHANGED: snapshot drift');
const focus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(focus?.uuid!==a.document_id||focus?.parentProjectUuid!==a.project_id) throw new Error('TARGET_MISMATCH');
if(!Array.isArray(a.wires)||a.wires.length<1||a.wires.length>2) throw new Error('INVALID_ARGUMENT');
if(!Number.isFinite(a.expires_at_ms)||Date.now()>=a.expires_at_ms) throw new Error('STALE_PREVIEW');
const created=[];
for(const wire of a.wires){
 const options={...identity,line:wire.line};
 if(wire.net) options.net=wire.net;
 const res=await eda.sch_SourcePrimitiveWire.add(options);
 if(res?.ok!==true||!res.value?.primitiveId) return res;
 created.push(res.value);
}
return {ok:true,value:{wires:created}};
"""
PERSIST = PREAMBLE + """
const saved=await eda.sch_Document.save();
if(saved!==true) throw new Error('PERSISTENCE_UNVERIFIED: save rejected');
const persist=await eda.sch_SourceDocument.waitForPersistReady({projectId:a.project_id,timeoutMs:a.timeout_ms});
if(persist?.ok!==true || persist.value?.notApplicable) throw new Error('PERSISTENCE_UNVERIFIED: disk barrier');
const state=await eda.sch_SourceDocument.getPersistState({projectId:a.project_id});
if(state?.ok!==true || state.value?.isFolder!==true || state.value?.pendingDocs?.length!==0 || state.value?.pendingManifest!==false)
 throw new Error('PERSISTENCE_UNVERIFIED: pending disk writes');
const canvas=await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:a.timeout_ms});
if(canvas?.ok!==true) throw new Error('PERSISTENCE_UNVERIFIED: canvas barrier');
if(!(await eda.dmt_EditorControl.closeDocument(current.tabId))) throw new Error('PERSISTENCE_UNVERIFIED: close');
const tab=await eda.dmt_EditorControl.openDocument(a.document_id);
if(!tab||!(await eda.dmt_EditorControl.waitForDocumentReady(tab))) throw new Error('PERSISTENCE_UNVERIFIED: reload');
const fresh=await eda.sch_Document.waitForAllDocsConsistent({timeoutMs:a.timeout_ms});
if(fresh?.ok!==true) throw new Error('PERSISTENCE_UNVERIFIED: reload barrier');
return {saved,persist:state.value,canvas,fresh};
"""
PINS = PREAMBLE + "return await eda.sch_SourcePin.getGeometry({...identity,primitiveId:a.component_id});"
CHECK = PREAMBLE + "return await eda.sch_Drc.check(true,false,true);"
LIBRARY_SEARCH = PREAMBLE + "return await eda.lib_Device.search(a.query,undefined,undefined,undefined,a.limit,1);"
LIBRARY_DEVICE = PREAMBLE + """
const device=await eda.lib_Device.get(a.device_id,a.library_id);
const symbol=device?.association?.symbol;
if(!symbol?.uuid || !symbol?.libraryUuid) throw new Error('LIBRARY_UNAVAILABLE');
const geometry=await eda.lib_Symbol.getGeometry(symbol.uuid,symbol.libraryUuid,device.subPartNames?.[0]);
if(!geometry) throw new Error('LIBRARY_UNAVAILABLE');
return {device,geometry};
"""

# Measured 4.1.128 native PCB templates (EDMT_EditorDocumentType.PCB === 3).
# Never activate/switch tabs implicitly; every invocation checks focus & project.
PCB_PREAMBLE = """
const a=__CLI__.args;
const project=await eda.dmt_Project.getCurrentProjectInfo();
const current=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(project?.uuid!==a.project_id || current?.uuid!==a.document_id || current?.parentProjectUuid!==a.project_id || current?.documentType!==3)
 throw new Error('TARGET_MISMATCH: project/pcb changed');
const pcbs=await eda.dmt_Pcb.getAllPcbsInfo();
const pcb=Array.isArray(pcbs)?pcbs.find(p=>p.uuid===a.document_id):null;
if(!pcb) throw new Error('TARGET_MISMATCH: pcb not enumerated');
const boards=await eda.dmt_Board.getAllBoardsInfo();
const board=Array.isArray(boards)?boards.find(b=>b.pcb?.uuid===a.document_id)||null:null;
"""
PCB_SNAPSHOT_FUNCTION = """
const readPcbSnapshot=async()=>{
const ready=await eda.dmt_EditorControl.waitForDocumentReady(current.tabId,a.timeout_ms??10000);
if(ready!==true) throw new Error('CANVAS_UNAVAILABLE');
const origin=await eda.pcb_Document.getCanvasOrigin();
const layersRaw=await eda.pcb_Layer.getAllLayers();
const layers=(Array.isArray(layersRaw)?layersRaw:[]).filter(l=>l.layerStatus!==0)
 .map(l=>({id:l.id,name:String(l.name??''),type:String(l.type??''),status:l.layerStatus,locked:Boolean(l.locked)}));
const compsRaw=await eda.pcb_PrimitiveComponent.getAll();
if(!Array.isArray(compsRaw)||compsRaw.length>2000) throw new Error('RESULT_TOO_LARGE');
const compPadIds=new Set();
const components=[];
for(const c of compsRaw){
 const cid=c.getState_PrimitiveId();
 const pinsRaw=await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(cid);
 const pins=[];
 for(const p of (Array.isArray(pinsRaw)?pinsRaw:[])){
  const pid=p.getState_PrimitiveId();
  compPadIds.add(pid);
  const connRaw=await p.getConnectedPrimitives(false);
  const connected=(Array.isArray(connRaw)?connRaw:[]).map(x=>({primitiveId:x.getState_PrimitiveId(),primitiveType:String(x.getState_PrimitiveType()??'')}));
  connected.sort((u,v)=>u.primitiveId.localeCompare(v.primitiveId));
  pins.push({primitiveId:pid,parentComponentId:cid,padNumber:String(p.getState_PadNumber()??''),
   net:String(p.getState_Net()??''),layer:p.getState_Layer(),x:p.getState_X(),y:p.getState_Y(),
   rotation:p.getState_Rotation(),pad:p.getState_Pad(),hole:p.getState_Hole(),
   padType:p.getState_PadType(),locked:Boolean(p.getState_PrimitiveLock()),connectedPrimitives:connected});
 }
 pins.sort((u,v)=>u.padNumber.localeCompare(v.padNumber)||u.primitiveId.localeCompare(v.primitiveId));
 const fp=c.getState_Footprint();
 components.push({primitiveId:cid,designator:String(c.getState_Designator()??''),
  name:String(c.getState_Name()??''),uniqueId:String(c.getState_UniqueId()??''),
  footprint:fp?{uuid:fp.uuid,libraryUuid:fp.libraryUuid,name:String(fp.name??'')}:null,
  layer:c.getState_Layer(),x:c.getState_X(),y:c.getState_Y(),rotation:c.getState_Rotation(),
  locked:Boolean(c.getState_PrimitiveLock()),addIntoBom:Boolean(c.getState_AddIntoBom?.()??true),pins});
}
components.sort((u,v)=>u.primitiveId.localeCompare(v.primitiveId));
const allPadsRaw=await eda.pcb_PrimitivePad.getAll();
const freePads=[];
for(const p of (Array.isArray(allPadsRaw)?allPadsRaw:[])){
 const pid=p.getState_PrimitiveId();
 if(compPadIds.has(pid)) continue;
 freePads.push({primitiveId:pid,parentComponentId:null,padNumber:String(p.getState_PadNumber()??''),
  net:String(p.getState_Net()??''),layer:p.getState_Layer(),x:p.getState_X(),y:p.getState_Y(),
  rotation:p.getState_Rotation(),pad:p.getState_Pad(),hole:p.getState_Hole(),
  padType:p.getState_PadType(),locked:Boolean(p.getState_PrimitiveLock())});
}
freePads.sort((u,v)=>u.primitiveId.localeCompare(v.primitiveId));
const linesRaw=await eda.pcb_PrimitiveLine.getAll();
if(!Array.isArray(linesRaw)||linesRaw.length>20000) throw new Error('RESULT_TOO_LARGE');
const lines=linesRaw.map(l=>({primitiveId:l.getState_PrimitiveId(),net:String(l.getState_Net()??''),
 layer:l.getState_Layer(),startX:l.getState_StartX(),startY:l.getState_StartY(),
 endX:l.getState_EndX(),endY:l.getState_EndY(),width:l.getState_LineWidth(),locked:Boolean(l.getState_PrimitiveLock())}));
lines.sort((u,v)=>u.primitiveId.localeCompare(v.primitiveId));
const arcsRaw=await eda.pcb_PrimitiveArc.getAll();
if(!Array.isArray(arcsRaw)||arcsRaw.length>10000) throw new Error('RESULT_TOO_LARGE');
const arcs=arcsRaw.map(r=>({primitiveId:r.getState_PrimitiveId(),net:String(r.getState_Net()??''),
 layer:r.getState_Layer(),startX:r.getState_StartX(),startY:r.getState_StartY(),
 endX:r.getState_EndX(),endY:r.getState_EndY(),arcAngle:r.getState_ArcAngle(),
 width:r.getState_LineWidth(),locked:Boolean(r.getState_PrimitiveLock())}));
arcs.sort((u,v)=>u.primitiveId.localeCompare(v.primitiveId));
const viasRaw=await eda.pcb_PrimitiveVia.getAll();
if(!Array.isArray(viasRaw)||viasRaw.length>10000) throw new Error('RESULT_TOO_LARGE');
const vias=viasRaw.map(v=>({primitiveId:v.getState_PrimitiveId(),net:String(v.getState_Net()??''),
 x:v.getState_X(),y:v.getState_Y(),diameter:v.getState_Diameter(),holeDiameter:v.getState_HoleDiameter(),
 viaType:v.getState_ViaType(),locked:Boolean(v.getState_PrimitiveLock())}));
vias.sort((u,v)=>u.primitiveId.localeCompare(v.primitiveId));
const outlinesRaw=await eda.pcb_PrimitivePolyline.getAll(undefined,11);
const outlines=(Array.isArray(outlinesRaw)?outlinesRaw:[]).map(pl=>{
 const poly=pl.getState_Polygon();
 let pts=null;try{pts=poly?.discretize?.()??null;}catch(_){pts=null;}
 return {primitiveId:pl.getState_PrimitiveId(),layer:pl.getState_Layer(),width:pl.getState_LineWidth(),
  source:poly?.getSource?.()??null,points:pts};
});
outlines.sort((u,v)=>u.primitiveId.localeCompare(v.primitiveId));
const netsRaw=await eda.pcb_Net.getAllNets();
const nets=(Array.isArray(netsRaw)?netsRaw:[]).map(n=>({net:String(n.net??''),length:n.length??null}));
nets.sort((u,v)=>u.net.localeCompare(v.net));
const pcbNetlist=await eda.pcb_Net.getNetlist('JLCEDA');
const finalFocus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(finalFocus?.uuid!==a.document_id||finalFocus?.parentProjectUuid!==a.project_id||finalFocus?.documentType!==3)
 throw new Error('TARGET_MISMATCH');
return {current,pcb:{uuid:pcb.uuid,name:pcb.name,parentBoardName:pcb.parentBoardName??null},
 board:board?{uuid:board.uuid,name:board.name,schematicUuid:board.schematic?.uuid??null,schematicName:board.schematic?.name??null}:null,
 origin,layers,components,freePads,lines,arcs,vias,outlines,nets,pcbNetlist};
};
"""
PCB_SNAPSHOT = PCB_PREAMBLE + PCB_SNAPSHOT_FUNCTION + "return await readPcbSnapshot();"
PCB_CHECK = PCB_PREAMBLE + """
const ready=await eda.dmt_EditorControl.waitForDocumentReady(current.tabId,a.timeout_ms??10000);
if(ready!==true) throw new Error('CANVAS_UNAVAILABLE');
try{
 const result=await eda.pcb_Drc.checkDetailed({includeGroups:true});
 return {ok:true,result};
}catch(err){
 const msg=String(err?.message??err??'');
 if(msg.includes('INCOMPLETE_RESULT')) return {ok:false,incomplete:true,message:msg};
 throw err;
}
"""
PCB_PROBE_WRITE = PCB_PREAMBLE + """
return {methods:[typeof eda.pcb_PrimitiveComponent.modify,typeof eda.pcb_PrimitiveComponent.get,
 typeof eda.pcb_PrimitiveComponent.getAll,typeof eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId,
 typeof eda.pcb_Document.save,typeof eda.sch_SourceDocument.waitForPersistReady,
 typeof eda.sch_SourceDocument.getPersistState,typeof eda.dmt_EditorControl.closeDocument,
 typeof eda.dmt_EditorControl.openDocument,typeof eda.dmt_EditorControl.waitForDocumentReady],
 sync:[typeof eda.pcb_Document.importChanges,typeof eda.pcb_Drc.checkDetailed],
 board:board?{uuid:board.uuid,name:board.name,schematicUuid:board.schematic?.uuid??null}:null,
 persist:await eda.sch_SourceDocument.getPersistState({projectId:a.project_id})};
"""
PCB_MOVE = PCB_PREAMBLE + PCB_SNAPSHOT_FUNCTION + """
const canonical=v=>JSON.stringify(v,(_,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,x[k]])):x);
const before=await readPcbSnapshot();
if(canonical(before)!==canonical(a.expected)) throw new Error('SOURCE_CHANGED: snapshot drift');
const focus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(focus?.uuid!==a.document_id||focus?.parentProjectUuid!==a.project_id||focus?.documentType!==3) throw new Error('TARGET_MISMATCH');
const comp=before.components.find(c=>c.primitiveId===a.component_id);
if(!comp) throw new Error('TARGET_MISMATCH');
if(comp.locked===true) throw new Error('LOCKED_COMPONENT: locked PCB component cannot be moved');
if(comp.pins.some(p=>Array.isArray(p.connectedPrimitives)&&p.connectedPrimitives.length>0))
 throw new Error('CONNECTED_COMPONENT: PCB component has connected copper primitives');
const options={x:a.x,y:a.y};
if(typeof a.rotation==='number') options.rotation=a.rotation;
if(a.layer===1||a.layer===2) options.layer=a.layer;
if(!Number.isFinite(a.expires_at_ms)||Date.now()>=a.expires_at_ms) throw new Error('STALE_PREVIEW');
await eda.pcb_PrimitiveComponent.modify(a.component_id,options);
const refreshed=await eda.pcb_PrimitiveComponent.get(a.component_id);
if(!refreshed) throw new Error('PCB_READ_FAILED');
return {ok:true,value:{primitiveId:refreshed.getState_PrimitiveId(),designator:String(refreshed.getState_Designator()??''),
 x:refreshed.getState_X(),y:refreshed.getState_Y(),rotation:refreshed.getState_Rotation(),layer:refreshed.getState_Layer()}};
"""
PCB_SYNC = PCB_PREAMBLE + PCB_SNAPSHOT_FUNCTION + """
const canonical=v=>JSON.stringify(v,(_,x)=>x&&typeof x==='object'&&!Array.isArray(x)?Object.fromEntries(Object.keys(x).sort().map(k=>[k,x[k]])):x);
const before=await readPcbSnapshot();
if(canonical(before)!==canonical(a.expected)) throw new Error('SOURCE_CHANGED: snapshot drift');
const focus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(focus?.uuid!==a.document_id||focus?.parentProjectUuid!==a.project_id||focus?.documentType!==3) throw new Error('TARGET_MISMATCH');
if(!board?.schematic?.uuid || board.schematic.uuid!==a.schematic_uuid) throw new Error('TARGET_MISMATCH: associated schematic mismatch');
if(!Number.isFinite(a.expires_at_ms)||Date.now()>=a.expires_at_ms) throw new Error('STALE_PREVIEW');
const ok=await eda.pcb_Document.importChanges(a.schematic_uuid,true);
if(ok!==true) throw new Error('PCB_SYNC_FAILED');
const comps=await eda.pcb_PrimitiveComponent.getAll();
const designators=(Array.isArray(comps)?comps:[]).map(c=>String(c.getState_Designator()??'')).sort();
return {ok:true,value:{imported:true,componentCount:designators.length,designators}};
"""
PCB_PERSIST = PCB_PREAMBLE + """
const saved=await eda.pcb_Document.save();
if(saved!==true) throw new Error('PERSISTENCE_UNVERIFIED: save rejected');
const persist=await eda.sch_SourceDocument.waitForPersistReady({projectId:a.project_id,timeoutMs:a.timeout_ms});
if(persist?.ok!==true || persist.value?.notApplicable) throw new Error('PERSISTENCE_UNVERIFIED: disk barrier');
const state=await eda.sch_SourceDocument.getPersistState({projectId:a.project_id});
if(state?.ok!==true || state.value?.isFolder!==true || state.value?.pendingDocs?.length!==0 || state.value?.pendingManifest!==false)
 throw new Error('PERSISTENCE_UNVERIFIED: pending disk writes');
if(!(await eda.dmt_EditorControl.closeDocument(current.tabId))) throw new Error('PERSISTENCE_UNVERIFIED: close');
const tab=await eda.dmt_EditorControl.openDocument(a.document_id);
if(!tab||!(await eda.dmt_EditorControl.waitForDocumentReady(tab,a.timeout_ms))) throw new Error('PERSISTENCE_UNVERIFIED: reload');
return {saved,persist:state.value,reloaded:true};
"""
PCB_FABRICATION_PREFLIGHT = PCB_PREAMBLE + """
const ready=await eda.dmt_EditorControl.waitForDocumentReady(current.tabId,a.timeout_ms??10000);
if(ready!==true) throw new Error('CANVAS_UNAVAILABLE');
const persist=await eda.sch_SourceDocument.getPersistState({projectId:a.project_id});
return {
 methods:{
  gerber:typeof eda.pcb_ManufactureData?.getGerberFile,
  bom:typeof eda.pcb_ManufactureData?.getBomFile,
  cpl:typeof eda.pcb_ManufactureData?.getPickAndPlaceFile,
  step:typeof eda.pcb_ManufactureData?.get3DFile,
  saveToFs:typeof eda.sys_FileSystem?.saveFileToFileSystem,
  drc:typeof eda.pcb_Drc?.checkDetailed
 },
 persist
};
"""
PCB_FABRICATION_EXPORT = PCB_PREAMBLE + """
const ready=await eda.dmt_EditorControl.waitForDocumentReady(current.tabId,a.timeout_ms??15000);
if(ready!==true) throw new Error('CANVAS_UNAVAILABLE');
const persistBefore=await eda.sch_SourceDocument.getPersistState({projectId:a.project_id});
if(persistBefore?.ok!==true || persistBefore.value?.isFolder!==true || persistBefore.value?.pendingDocs?.length!==0 || persistBefore.value?.pendingManifest!==false)
 throw new Error('UNSAVED_CHANGES: project has pending disk writes');
if(typeof eda.pcb_ManufactureData?.getGerberFile!=='function'
 || typeof eda.pcb_ManufactureData?.getBomFile!=='function'
 || typeof eda.pcb_ManufactureData?.getPickAndPlaceFile!=='function'
 || typeof eda.sys_FileSystem?.saveFileToFileSystem!=='function')
 throw new Error('UNSUPPORTED_CAPABILITY: required native manufacture export APIs are unavailable');
const gFile=await eda.pcb_ManufactureData.getGerberFile(
 a.gerber_name,false,'mm',{integerNumber:4,decimalNumber:5},
 {metallicDrillingInformation:true,nonMetallicDrillingInformation:true,drillTable:false,flyingProbeTestingFile:false}
);
if(!gFile) throw new Error('CHECK_ERROR: getGerberFile returned empty');
const gSaved=await eda.sys_FileSystem.saveFileToFileSystem(a.gerber_path,gFile);
if(gSaved!==true) throw new Error('CHECK_ERROR: saveFileToFileSystem failed for Gerber');
const bFile=await eda.pcb_ManufactureData.getBomFile(a.bom_name,'csv');
if(!bFile) throw new Error('CHECK_ERROR: getBomFile returned empty');
const bSaved=await eda.sys_FileSystem.saveFileToFileSystem(a.bom_path,bFile);
if(bSaved!==true) throw new Error('CHECK_ERROR: saveFileToFileSystem failed for BOM');
const pFile=await eda.pcb_ManufactureData.getPickAndPlaceFile(a.cpl_name,'csv','mm');
if(!pFile) throw new Error('CHECK_ERROR: getPickAndPlaceFile returned empty');
const pSaved=await eda.sys_FileSystem.saveFileToFileSystem(a.cpl_path,pFile);
if(pSaved!==true) throw new Error('CHECK_ERROR: saveFileToFileSystem failed for CPL');
let stepMeta=null;
if(a.include_step===true){
 if(typeof eda.pcb_ManufactureData?.get3DFile!=='function')
  throw new Error('UNSUPPORTED_CAPABILITY: get3DFile API is unavailable');
 const sFile=await eda.pcb_ManufactureData.get3DFile(a.step_name,'step',['Component Model'],'Outfit',true);
 if(!sFile) throw new Error('CHECK_ERROR: get3DFile returned empty');
 const sSaved=await eda.sys_FileSystem.saveFileToFileSystem(a.step_path,sFile);
 if(sSaved!==true) throw new Error('CHECK_ERROR: saveFileToFileSystem failed for STEP');
 stepMeta={name:String(sFile.name??''),type:String(sFile.type??''),size:Number(sFile.size??0),saved:true};
}
const finalFocus=await eda.dmt_SelectControl.getCurrentDocumentInfo();
if(finalFocus?.uuid!==a.document_id||finalFocus?.parentProjectUuid!==a.project_id||finalFocus?.documentType!==3)
 throw new Error('TARGET_MISMATCH: focus changed during fabrication export');
const persistAfter=await eda.sch_SourceDocument.getPersistState({projectId:a.project_id});
if(persistAfter?.ok!==true || persistAfter.value?.isFolder!==true || persistAfter.value?.pendingDocs?.length!==0 || persistAfter.value?.pendingManifest!==false)
 throw new Error('UNSAVED_CHANGES: pending disk writes appeared during fabrication export');
return {
 ok:true,
 value:{
  gerber:{name:String(gFile.name??''),type:String(gFile.type??''),size:Number(gFile.size??0),saved:true},
  bom:{name:String(bFile.name??''),type:String(bFile.type??''),size:Number(bFile.size??0),saved:true},
  cpl:{name:String(pFile.name??''),type:String(pFile.type??''),size:Number(pFile.size??0),saved:true},
  step:stepMeta,
  persist:persistAfter.value
 }
};
"""


def audited_descriptors(items: list[dict]) -> bool:
    if not isinstance(items, list) or len(items) != len(DESCRIPTORS):
        return False
    found = {}
    for item in items:
        name = item.get("name")
        if name not in DESCRIPTORS or name in found:
            return False
        fields, required = DESCRIPTORS[name]
        schema = item.get("inputSchema", {})
        props = schema.get("properties", {})
        if (schema.get("type") != "object" or set(props) != set(fields)
                or set(schema.get("required", [])) != required
                or any(props[k].get("type") != v for k, v in fields.items())):
            return False
        if name == "lceda-pro.call" and props["input"].get("additionalProperties") is not True:
            return False
        found[name] = True
    return set(found) == set(DESCRIPTORS)


def envelope(value):
    """Unwrap vendor execution once; never recursively interpret project data as instructions/status."""
    if not isinstance(value, dict) or value.get("ok") is not True or "value" not in value:
        error = value.get("error", {}) if isinstance(value, dict) else {}
        message = str(error.get("message", "Native execution failed"))
        if error.get("code") == "REQUEST_TIMEOUT":
            raise EdaError("OUTCOME_UNKNOWN", "Native invocation timed out; execution may still be running")
        # Only host execution errors carrying our fixed script prefixes describe
        # known prewrite rejections. Source business-error text may quote design
        # data and must never be used to bypass an uncertain-write fence.
        if error.get("code") == "EXECUTION_ERROR":
            marker = message.split(":", 1)[0]
            if marker == "CANVAS_UNAVAILABLE":
                raise EdaError("UNSUPPORTED_CAPABILITY", "Official canvas consistency barrier did not verify a fresh native read")
            if marker == "LIBRARY_UNAVAILABLE":
                raise EdaError("UNSUPPORTED_CAPABILITY", "Native library device/symbol geometry is unavailable")
            if marker == "STALE_PREVIEW":
                raise EdaError("STALE_PREVIEW", "Preview expired before native write dispatch")
            if marker == "SOURCE_CHANGED":
                raise EdaError("SOURCE_CHANGED", "Native snapshot changed immediately before write")
            if marker == "UNSAVED_CHANGES":
                raise EdaError("UNSAVED_CHANGES", message)
            if marker == "UNSUPPORTED_CAPABILITY":
                raise EdaError("UNSUPPORTED_CAPABILITY", message)
            if marker == "PERSISTENCE_UNVERIFIED":
                raise EdaError("PERSISTENCE_UNVERIFIED", "Native save/Barrier/reload did not complete")
            if marker == "TARGET_MISMATCH":
                raise EdaError("TARGET_MISMATCH", "Native current project/page no longer matches binding")
            if marker == "INVALID_ARGUMENT":
                raise EdaError("INVALID_ARGUMENT", "Native invocation rejected invalid operation arguments")
            if marker in {"LOCKED_COMPONENT", "CONNECTED_COMPONENT"}:
                raise EdaError("UNSUPPORTED_CAPABILITY", message)
        raise EdaError("CHECK_ERROR", "Native execution failed; business result is unavailable")
    return value["value"]


def mil_to_mm_decimal(value: float | int | str | Decimal) -> Decimal:
    try:
        raw = Decimal(str(value))
        if not raw.is_finite():
            raise ValueError("nonfinite")
        with localcontext() as ctx:
            ctx.prec = 28
            return raw * MM_PER_MIL
    except (DecimalException, ValueError, TypeError) as exc:
        raise EdaError("INVALID_ARGUMENT", "Coordinate must be a finite number") from exc


def mm_to_mil_decimal(value: float | int | str | Decimal) -> Decimal:
    try:
        raw = Decimal(str(value))
        if not raw.is_finite():
            raise ValueError("nonfinite")
        with localcontext() as ctx:
            ctx.prec = 28
            return raw / MM_PER_MIL
    except (DecimalException, ValueError, TypeError) as exc:
        raise EdaError("INVALID_ARGUMENT", "Coordinate must be a finite number") from exc


def format_decimal(value: Decimal, places: int = 6) -> str:
    quant = Decimal(1).scaleb(-places)
    rounded = value.quantize(quant)
    if rounded == 0:
        return "0"
    text = format(rounded.normalize(), "f")
    return "0" if text == "-0" else text


def normalize_pcb_layer(layer) -> int:
    if isinstance(layer, bool):
        raise EdaError("INVALID_ARGUMENT", "PCB component layer must be 1/'top' or 2/'bottom'")
    if layer in {1, "top"}:
        return 1
    if layer in {2, "bottom"}:
        return 2
    raise EdaError("INVALID_ARGUMENT", "PCB component layer must be 1/'top' or 2/'bottom'")


def normalize_pcb_angle(angle: float) -> float:
    if isinstance(angle, bool) or not isinstance(angle, (int, float)) or not math.isfinite(angle):
        raise EdaError("INVALID_ARGUMENT", "PCB rotation must be a finite angle in degrees")
    if abs(angle) >= 360:
        raise EdaError("INVALID_ARGUMENT", "PCB rotation must be strictly between -360 and 360 degrees")
    normalized = float(angle) % 360.0
    return 0.0 if math.isclose(normalized, 360.0, abs_tol=1e-9) or math.isclose(normalized, 0.0, abs_tol=1e-9) else normalized


def transform_pcb_pad(px: float, py: float, cx0: float, cy0: float, rot0: float, layer0: int,
                      cx1: float, cy1: float, rot1: float, layer1: int) -> tuple[float, float]:
    """Measured 4.1.128 PCB pad transform under move, CCW rotation, and Top<->Bottom flip.

    Bottom placement mirrors local Y (ly -> -ly) prior to CCW rotation by `rotation`.
    """
    dx, dy = float(px) - float(cx0), float(py) - float(cy0)
    r0 = math.radians(float(rot0))
    c0, s0 = math.cos(r0), math.sin(r0)
    ux = dx * c0 + dy * s0
    uy = -dx * s0 + dy * c0
    lx, ly = (ux, uy) if layer0 == 1 else (ux, -uy)
    nx, ny = (lx, ly) if layer1 == 1 else (lx, -ly)
    r1 = math.radians(float(rot1))
    c1, s1 = math.cos(r1), math.sin(r1)
    rx = nx * c1 - ny * s1
    ry = nx * s1 + ny * c1
    return float(cx1) + rx, float(cy1) + ry


def transform_pin(px: float, py: float, x: float, y: float, rotation: int = 0, mirror: bool = False) -> tuple[float, float]:
    """Measured 4.1.128 symbol->page pin transform: CCW rotation, then optional X-mirror, then translate."""
    if rotation == 0:
        rx, ry = px, py
    elif rotation == 90:
        rx, ry = -py, px
    elif rotation == 180:
        rx, ry = -px, -py
    elif rotation == 270:
        rx, ry = py, -px
    else:
        raise EdaError("INVALID_ARGUMENT", "Rotation must be 0, 90, 180, or 270 degrees")
    if mirror:
        rx = -rx
    return x + rx, y + ry


def placement_eligibility(device: dict, geometry: dict) -> dict:
    """Certify single-part electrical schematic placement eligibility from real library readback."""
    assoc = device.get("association") if isinstance(device, dict) else None
    symbol = assoc.get("symbol") if isinstance(assoc, dict) else None
    footprint = assoc.get("footprint") if isinstance(assoc, dict) else None
    sub_parts = device.get("subPartNames") if isinstance(device, dict) else None
    pins = geometry.get("pins") if isinstance(geometry, dict) else None
    reasons: list[str] = []
    symbol_type = symbol.get("type") if isinstance(symbol, dict) else None
    if symbol_type != 2:
        reasons.append("Symbol type is not an electrical COMPONENT (type=2)")
    if not isinstance(sub_parts, list) or len(sub_parts) > 1:
        reasons.append("Only single-part devices are certified for placement")
    pin_list = []
    seen_numbers: set[str] = set()
    if not isinstance(pins, list) or not pins:
        reasons.append("Symbol geometry has no certified real pins")
    else:
        for pin in pins:
            if (not isinstance(pin, dict) or not isinstance(pin.get("pinNumber"), str) or not pin["pinNumber"]
                    or not isinstance(pin.get("pinName"), str) or not isinstance(pin.get("x"), (int, float))
                    or isinstance(pin.get("x"), bool) or not isinstance(pin.get("y"), (int, float))
                    or isinstance(pin.get("y"), bool)):
                reasons.append("Symbol geometry contains malformed pin record")
                break
            if pin["pinNumber"] in seen_numbers:
                reasons.append("Duplicate pin number in symbol geometry")
                break
            seen_numbers.add(pin["pinNumber"])
            pin_list.append({"pinNumber": pin["pinNumber"], "pinName": pin["pinName"],
                             "x": pin["x"], "y": pin["y"], "side": pin.get("side", "unknown")})
    return {
        "eligible": not reasons,
        "reasons": reasons,
        "single_part": isinstance(sub_parts, list) and len(sub_parts) <= 1,
        "symbol_type": symbol_type,
        "sub_part_name": sub_parts[0] if isinstance(sub_parts, list) and len(sub_parts) == 1 else None,
        "pin_count": len(pin_list),
        "pins": pin_list,
        "footprint_associated": isinstance(footprint, dict) and bool(footprint.get("uuid")) and bool(footprint.get("libraryUuid")),
    }


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def pcb_snapshot_digest(snapshot: dict) -> str:
    """Stable digest for live PCB snapshots.

    Measured on 4.1.128: running pcb_Drc.checkDetailed lazily populates an
    in-memory synthetic placeholder `UNIQUE<Designator>` on PCB components
    whose Unique ID is empty (`""`) without editing disk or engineering data.
    Canonicalizing that placeholder prevents false revision drift during DRC.
    """
    normalized = json.loads(json.dumps(snapshot, allow_nan=False))
    for comp in normalized.get("components") or []:
        des = comp.get("designator") or ""
        if des and comp.get("uniqueId") == f"UNIQUE{des}":
            comp["uniqueId"] = ""
    return digest(normalized)


def normalize_netlist(raw: str, target, components: list[dict]) -> list[dict]:
    """Measured JLCEDA 2.0.0: components is an object, pins are pinInfoMap.

    Scope every pin through the page's Source component Unique ID and exact
    subpart pin membership. A reused/multipart identity is not guessed.
    """
    try:
        value = json.loads(raw)
        if value.get("version") != "2.0.0" or value.get("projectId") != target.project_id or not isinstance(value.get("components"), dict):
            raise ValueError()
        result = []
        for component in components:
            unique = component.get("properties", {}).get("Unique ID")
            if not unique:  # drawing/non-electrical component, not a missing pin
                if component.get("pins"):
                    raise ValueError()
                continue
            actual = value["components"].get(unique)
            if not actual or not isinstance(actual.get("pinInfoMap"), dict):
                raise ValueError()
            if actual.get("props", {}).get("Designator") != component.get("designator"):
                raise ValueError()
            if not component.get("pins") and actual["pinInfoMap"]:
                raise ValueError()
            for pin in component["pins"]:
                number = pin["pinNumber"]
                native = actual["pinInfoMap"][number]
                if not isinstance(native.get("net"), str) or native.get("number") != number:
                    raise ValueError()
                result.append({"page": target.document_id, "component": component["primitiveId"],
                               "pin": number, "unit": component["subPartName"] or "1", "net": native["net"]})
        if len({(p["page"],p["component"],p["pin"],p["unit"]) for p in result}) != len(result):
            raise ValueError()
        return result
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Netlist schema or page/subpart pin association is not certified; no inferred endpoints returned") from exc
