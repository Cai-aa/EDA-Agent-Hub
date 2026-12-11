"""Measured 4.1.128 adapter. Source text is package-owned, never client-supplied.

The vendor only advertises generic help/discover/call MCP tools. These are NOT
forwarded to our clients. Every invocation below has a closed operation and a
fixed async body; values travel exclusively in the JSON args object.
"""
from __future__ import annotations

import hashlib
import json
from ..models import EdaError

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
            if marker == "PERSISTENCE_UNVERIFIED":
                raise EdaError("PERSISTENCE_UNVERIFIED", "Native save/Barrier/reload did not complete")
            if marker == "TARGET_MISMATCH":
                raise EdaError("TARGET_MISMATCH", "Native current project/page no longer matches binding")
            if marker == "INVALID_ARGUMENT":
                raise EdaError("INVALID_ARGUMENT", "Native invocation rejected invalid operation arguments")
        raise EdaError("CHECK_ERROR", "Native execution failed; business result is unavailable")
    return value["value"]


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
