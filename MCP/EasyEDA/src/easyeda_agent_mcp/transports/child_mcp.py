"""Bounded internal stdio client for the measured 4.1.128 profile.

Generic upstream calls are private and receive only package-owned templates.
Domain reads and two policy-guarded updates never forward agent code/tool names.
"""
from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path
import uuid
from datetime import datetime
from ..models import EdaError, Target
from ..eprj3.records import check_depth
from ..operations import guard
from ..project import manifest, project_path
from ..security import bounded_result
from ..settings import Settings
from .native_cli import NativeCLI
from . import native128

# Internal domain operation names, NOT vendor MCP tool names.
PROFILE = frozenset({"list_sessions", "list_documents", "inspect_project", "inspect_document", "inspect_pins",
                     "inspect_pcb_pad_neighborhood", "inspect_pcb_open_connections",
                     "search_library", "inspect_library_device",
                     "query_schematic_nets", "check_design"})


def checked_payload(value: dict) -> dict:
    if not isinstance(value, dict):
        raise EdaError("CHECK_ERROR", "Native result must be an object")
    if value.get("isError"):
        raise EdaError("CHECK_ERROR", "Native MCP tool reported an error")
    payload = value.get("structuredContent")
    if payload is None:
        content = value.get("content", [])
        if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
                or content[0].get("type") != "text"):
            raise EdaError("CHECK_ERROR", "Native result has no single structured payload")
        try:
            payload = json.loads(content[0]["text"])
        except (KeyError, TypeError, ValueError) as exc:
            raise EdaError("CHECK_ERROR", "Native result contains invalid JSON") from exc
    if not isinstance(payload, dict):
        raise EdaError("CHECK_ERROR", "Native payload is not an object")
    def failures(node):
        if isinstance(node, dict):
            if node.get("success") is False or node.get("ok") is False or node.get("error") or node.get("status") in {"failed", "error", "accepted", "pending", "running"}:
                return True
            return any(failures(v) for v in node.values())
        if isinstance(node, list):
            return any(failures(v) for v in node)
        return False
    if failures(payload):
        raise EdaError("CHECK_ERROR", "Native payload contains a nested failure")
    if payload.get("status") in {"accepted", "pending", "running"}:
        raise EdaError("CHECK_ERROR", "Async Source is not complete; no verified task polling profile is available")
    return payload


class ChildMCPTransport:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.cli = NativeCLI(settings)
        self.process = None
        self.epoch = str(uuid.uuid4())
        self.tools: set[str] = set()
        self.sequence = 0
        self.vendor_profile = False
        self.session_paths: dict[str, str | None] = {}
        self.library_ids: dict[tuple[str, str], str] = {}
        self.schematic_netlists: dict[str, dict] = {}
        self.lock = asyncio.Lock()

    async def connect(self):
        if self.process is not None:
            if self.process.returncode is not None:
                raise EdaError("TARGET_MISMATCH", "Native child disconnected; rebind in a fresh server session")
            return
        if not self.settings.native_mcp:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Native child launch requires explicit EASYEDA_MCP_NATIVE_MCP=1; probe never launches it")
        if "--mcp" not in await asyncio.to_thread(self.cli.help):
            raise EdaError("UNSUPPORTED_CAPABILITY", "CLI help does not advertise --mcp")
        if self.cli.installation.get("build") not in {"4.1.128", native128.VERSION}:
            raise EdaError("UNSUPPORTED_CAPABILITY", "No measured native adapter for this passive build; child not launched")
        self.process = await asyncio.create_subprocess_exec(
            self.cli.installation["exe"], "--mcp", "stdio", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=self.settings.max_result_bytes + 1)
        self.epoch = str(uuid.uuid4())
        try:
            initialized = await self._request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                               "clientInfo": {"name": "easyeda-agent-read-only", "version": "0.1.0"}})
            await self._notify("notifications/initialized", {})
            result = await self._request("tools/list", {})
            if result.get("nextCursor"):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Paginated upstream tool discovery is not in the verified profile")
            info = initialized.get("serverInfo", {})
            if info.get("name") == "JLCEDA Pro":
                if (initialized.get("protocolVersion") != "2025-06-18" or info.get("version") != native128.VERSION
                        or not native128.audited_descriptors(result.get("tools", []))):
                    raise EdaError("UNSUPPORTED_CAPABILITY", "Unknown official native build/descriptor profile")
                self.vendor_profile = True
                self.tools.update(PROFILE)
                await self._vendor_command("help", {})
                return
            raise EdaError("UNSUPPORTED_CAPABILITY", "Unknown native server identity; no tool forwarding permitted")
        except BaseException:
            await self.close()
            raise

    async def _notify(self, method, params):
        assert self.process and self.process.stdin
        self.process.stdin.write((json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n").encode())
        await self.process.stdin.drain()

    async def _request(self, method, params, *, timeout: float | None = None):
        assert self.process and self.process.stdin and self.process.stdout
        self.sequence += 1
        request_id = self.sequence
        effective_timeout = self.settings.timeout if timeout is None else timeout
        try:
            async with asyncio.timeout(effective_timeout):
                self.process.stdin.write((json.dumps({"jsonrpc": "2.0", "id": request_id,
                                                      "method": method, "params": params}) + "\n").encode())
                await self.process.stdin.drain()
                for _ in range(32):
                    line = await self.process.stdout.readline()
                    if len(line) > self.settings.max_result_bytes:
                        raise EdaError("RESULT_TOO_LARGE", "Native MCP frame exceeds limit")
                    if line and not line.strip():
                        # Measured Windows 4.1.128 emits a leading CR/blank line.
                        continue
                    response = json.loads(line)
                    check_depth(response, self.settings.max_depth)
                    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                        raise EdaError("CHECK_ERROR", "Invalid native MCP frame")
                    if "id" not in response:
                        continue
                    if response.get("id") != request_id or response.get("error"):
                        raise EdaError("CHECK_ERROR", "Native MCP response mismatch/error")
                    if not isinstance(response.get("result"), dict):
                        raise EdaError("CHECK_ERROR", "Native MCP result is not an object")
                    return response["result"]
                raise EdaError("CHECK_ERROR", "Native MCP notification limit exceeded")
        except (ValueError, RecursionError) as exc:
            await self.close()
            if "limit" in str(exc).lower() or "chunk" in str(exc).lower():
                raise EdaError("RESULT_TOO_LARGE", "Native MCP frame exceeds limit") from exc
            raise EdaError("CHECK_ERROR", "Malformed native MCP JSON") from exc
        except (TimeoutError, BrokenPipeError, ConnectionError) as exc:
            await self.close()
            raise EdaError("CHECK_ERROR", "Native MCP deadline/disconnection; no automatic retry") from exc
        except EdaError:
            await self.close()
            raise

    async def call(self, operation: str, args: dict) -> dict:
        guard(operation)
        raise EdaError("UNSUPPORTED_CAPABILITY", "Generic upstream tool calls are not exposed; use the calibrated domain reader")

    async def _vendor_command(self, path: str, inputs: dict, *, timeout: float | None = None):
        # Internal callers only; not a tool and never a client-controlled path.
        if path == "help":
            tool, arguments = "lceda-pro.help", inputs
        elif path in {"session.list", "invoke"}:
            tool, arguments = "lceda-pro.call", {"path": path, "input": inputs}
        else:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Unregistered native command")
        value = await self._request("tools/call", {"name": tool, "arguments": arguments}, timeout=timeout)
        payload = value.get("structuredContent")
        if payload is None:
            content = value.get("content", [])
            if len(content) != 1 or content[0].get("type") != "text":
                raise EdaError("CHECK_ERROR", "Native MCP content shape is unverified")
            try:
                payload = json.loads(content[0]["text"])
            except (KeyError, ValueError, TypeError) as exc:
                raise EdaError("CHECK_ERROR", "Malformed native MCP content") from exc
        if path == "help":
            return payload
        if not isinstance(payload, dict) or payload.get("path") != path or payload.get("ok") is not True or "data" not in payload:
            # CLI uses {ok,value,logs,durationMs}; MCP uses {ok,path,data}.
            if isinstance(payload, dict) and payload.get("ok") is False:
                native128.envelope(payload)
            raise EdaError("CHECK_ERROR", "Unknown native MCP command envelope")
        return payload["data"]

    async def _source(self, session_id: str, template: str, args: dict, *, timeout: float | None = None):
        effective = self.settings.timeout if timeout is None else timeout
        return await self._vendor_command("invoke", {"session": session_id, "code": template, "args": args,
                                                    "timeout": max(1, int((effective - 1) * 1000))}, timeout=effective)

    async def list_sessions(self) -> dict:
        await self.connect()
        async with self.lock:
            items = await self._vendor_command("session.list", {})
            if not isinstance(items, list) or len(items) > 200:
                raise EdaError("CHECK_ERROR", "Invalid official session list")
            self.session_paths = {item["sessionId"]: item.get("path") for item in items if item.get("status") == "alive"}
            return {"sessions": [{"session_id": key, "local_path": path, "transport": "native"}
                                  for key, path in self.session_paths.items()]}

    async def list_documents(self, session_id: str) -> dict:
        await self.connect()
        if session_id not in self.session_paths:
            raise EdaError("TARGET_MISMATCH", "Session must be freshly enumerated")
        async with self.lock:
            data = await self._source(session_id, native128.ENUMERATE, {})
        project = data["project"]["uuid"]
        documents = []
        for schematic in data["schematics"]:
            for page in schematic["page"]:
                documents.append({"document_id": page["uuid"], "project_id": project, "kind": "SCH_PAGE",
                                  "schematic_name": schematic["name"], "page_name": page["name"]})
        # PCB/panel metadata is enumerated, but their engineering readers are not
        # certified by the schematic Source profile and remain unsupported.
        for item in data["project"].get("data", []):
            pcb = item.get("pcb")
            if pcb:
                documents.append({"document_id": pcb["uuid"], "project_id": project, "kind": "PCB"})
            if item.get("itemType") == "Panel":
                documents.append({"document_id": item["uuid"], "project_id": project, "kind": "PANEL"})
        return {"session_id": session_id, "documents": documents, "project_id": project,
                "connection_epoch": self.epoch, "transport": "native"}

    def _schematic_files_digest(self, target: Target) -> str | None:
        if not target.local_path:
            return None
        try:
            root = project_path(target.local_path, self.settings)
            files, _ = manifest(root, self.settings)
            sch_entries = [(f["path"], f["sha256"]) for f in files
                           if Path(f["path"]).suffix.lower() in {".esch2", ".ecfg"}]
            return native128.digest(sch_entries)
        except EdaError:
            return None

    def _record_schematic_netlist(self, target: Target, raw_netlist: str, revision: str) -> None:
        if not isinstance(raw_netlist, str) or not raw_netlist:
            return
        self.schematic_netlists[target.project_id] = {
            "project_id": target.project_id,
            "document_id": target.document_id,
            "revision": revision,
            "raw_netlist": raw_netlist,
            "sch_files_digest": self._schematic_files_digest(target),
        }

    def fresh_schematic_netlist(self, target: Target, explicit: dict | str | None = None) -> tuple[str | dict | None, str | None]:
        """Return a fresh authoritative eda.sch_Netlist payload for target.project_id if available."""
        if explicit is not None:
            if isinstance(explicit, dict) and "raw_netlist" in explicit:
                raw = explicit["raw_netlist"]
            else:
                raw = explicit
            return raw, None
        cached = self.schematic_netlists.get(target.project_id)
        if not cached:
            return None, "Run easyeda_query_schematic_nets on the schematic page first (or pass schematic_netlist) to capture the authoritative schematic netlist"
        recorded_digest = cached.get("sch_files_digest")
        if recorded_digest is not None:
            current_digest = self._schematic_files_digest(target)
            if current_digest != recorded_digest:
                return None, "Schematic files changed on disk since the last authoritative eda.sch_Netlist read; re-run easyeda_query_schematic_nets on the schematic page"
        return cached["raw_netlist"], None

    async def read(self, operation: str, target: Target, parameters: dict) -> dict:
        if target.connection_epoch != self.epoch:
            raise EdaError("TARGET_MISMATCH", "Native connection epoch changed; rebind target")
        await self.connect()
        if not self.vendor_profile:
            raise EdaError("UNSUPPORTED_CAPABILITY", "No calibrated native profile")
        result = await self._vendor_read(operation, target, parameters)
        if result.get("target") != target.model_dump():
            raise EdaError("TARGET_MISMATCH", "Native readback did not echo the exact bound target")
        revision = result.get("revision")
        allow_incomplete_check = (operation == "check_design"
                                  and result.get("status") in {"incomplete", "unavailable", "check_error"})
        if not isinstance(revision, str) or not revision or len(revision) > 512 or (
                not allow_incomplete_check and result.get("complete") is not True):
            raise EdaError("CHECK_ERROR", "Native read lacks revision or complete readback evidence")
        bounded_result(result, self.settings.max_result_bytes)
        return result

    async def _vendor_read(self, operation: str, target: Target, parameters: dict) -> dict:
        guard(operation)
        if target.document_kind == "PCB":
            return await self._vendor_read_pcb(operation, target, parameters)
        if target.document_kind != "SCH_PAGE":
            raise EdaError("UNSUPPORTED_CAPABILITY", "This measured profile certifies schematic and PCB reads only")
        args = {"project_id": target.project_id, "document_id": target.document_id, **parameters}
        async with self.lock:
            snapshot = await self._source(target.session_id, native128.SNAPSHOT, args)
            revision = native128.digest(snapshot)
            self._record_schematic_netlist(target, snapshot.get("netlist", ""), revision)
            base = {"target": target.model_dump(), "revision": revision, "complete": True, "source": "live_api"}
            if operation == "inspect_document":
                return {**base, "entities": snapshot["components"], "snapshot": snapshot,
                        "coverage": "Page components/pins and official project netlist; not every drawing primitive"}
            if operation == "inspect_project":
                return {**base, "project_id": target.project_id, "snapshot": snapshot}
            if operation == "query_schematic_nets":
                return {**base, "source": "authoritative_netlist", "api": "eda.sch_Netlist", "authoritative": True,
                        "endpoints": native128.normalize_netlist(snapshot["netlist"], target, snapshot["components"])}
            if operation == "inspect_pins":
                value = await self._source(target.session_id, native128.PINS, args)
                after = await self._source(target.session_id, native128.SNAPSHOT, args)
                if native128.digest(after) != revision:
                    raise EdaError("SOURCE_CHANGED", "Source revision changed during real pin geometry read")
                return {**base, "pins": native128.envelope(value), "api": "eda.sch_SourcePin.getGeometry"}
            if operation == "check_design":
                findings = await self._source(target.session_id, native128.CHECK, args)
                after = await self._source(target.session_id, native128.SNAPSHOT, args)
                if native128.digest(after) != revision:
                    raise EdaError("SOURCE_CHANGED", "Source revision changed during native check")
                if not isinstance(findings, list):
                    raise EdaError("CHECK_ERROR", "Detailed native DRC did not return an array")
                return {**base, "source": "native_check", "status": "findings" if findings else "passed", "findings": findings}
            if operation == "search_library":
                devices = await self._source(target.session_id, native128.LIBRARY_SEARCH, args)
                for item in devices:
                    self.library_ids[(target.session_id, item["uuid"])] = item["libraryUuid"]
                return {**base, "devices": devices}
            if operation == "inspect_library_device":
                library = self.library_ids.get((target.session_id, parameters["device_id"]))
                if not library:
                    raise EdaError("TARGET_MISMATCH", "Search the real library in this session before inspecting its device")
                requested_library = parameters.get("library_id")
                if requested_library is not None and requested_library != library:
                    raise EdaError("TARGET_MISMATCH", "Requested library_uuid does not match the searched library readback")
                value = await self._source(target.session_id, native128.LIBRARY_DEVICE, {**args, "library_id": library})
                eligibility = native128.placement_eligibility(value.get("device"), value.get("geometry"))
                return {**base, **value, "placement_eligibility": eligibility,
                        "placement_pin_map": "symbol_geometry_verified" if eligibility["eligible"] else "unverified"}
        raise EdaError("UNSUPPORTED_CAPABILITY", "No calibrated native reader for this operation")

    async def _vendor_read_pcb(self, operation: str, target: Target, parameters: dict) -> dict:
        from ..pcb import (compare_schematic_pcb_parity, compute_pad_neighborhood,
                           extract_pcb_component_pins, format_pcb_document_view,
                           format_pcb_project_view, normalize_pcb_drc_check)
        from ..routing import inspect_open_connections
        if operation not in {"inspect_project", "inspect_document", "inspect_pins",
                             "inspect_pcb_pad_neighborhood", "inspect_pcb_open_connections",
                             "check_design"}:
            raise EdaError("UNSUPPORTED_CAPABILITY", f"Operation {operation} is not supported on a PCB binding")
        args = {"project_id": target.project_id, "document_id": target.document_id}
        async with self.lock:
            snapshot = await self._source(target.session_id, native128.PCB_SNAPSHOT, args)
            revision = native128.pcb_snapshot_digest(snapshot)
            base = {"target": target.model_dump(), "revision": revision, "complete": True, "source": "live_api"}
            if operation in {"inspect_document", "inspect_project"}:
                raw_sch, reason = self.fresh_schematic_netlist(target, parameters.get("schematic_netlist"))
                parity = (compare_schematic_pcb_parity(raw_sch, snapshot, project_id=target.project_id)
                          if raw_sch is not None else {"status": "unavailable", "reason": reason})
                if operation == "inspect_document":
                    return {**base, **format_pcb_document_view(snapshot, parity=parity), "snapshot": snapshot}
                return {**base, "project_id": target.project_id, **format_pcb_project_view(snapshot, parity=parity)}
            if operation == "inspect_pins":
                pins = extract_pcb_component_pins(snapshot, parameters["component_id"])
                return {**base, "pins": pins, "api": "eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId",
                        "units": {"native": "mil", "reported": "mm_and_mil", "mm_per_mil": "0.0254"}}
            if operation == "inspect_pcb_pad_neighborhood":
                window = compute_pad_neighborhood(
                    snapshot,
                    component_id=parameters.get("component_id"),
                    pad_number=parameters.get("pad_number"),
                    pad_primitive_id=parameters.get("pad_primitive_id"),
                    radius_mm=parameters.get("radius_mm", 2.0),
                    offset=parameters.get("offset", 0),
                    limit=parameters.get("limit", 50),
                )
                return {**base, **window}
            if operation == "inspect_pcb_open_connections":
                drc_norm = None
                if parameters.get("include_drc_cross_check", True):
                    raw_check = await self._source(target.session_id, native128.PCB_CHECK, args)
                    after = await self._source(target.session_id, native128.PCB_SNAPSHOT, args)
                    if native128.pcb_snapshot_digest(after) != revision:
                        raise EdaError("SOURCE_CHANGED", "PCB revision changed during open-connection DRC cross-check")
                    drc_norm = normalize_pcb_drc_check(raw_check, target, revision)
                report = inspect_open_connections(
                    snapshot,
                    drc_check=drc_norm,
                    net=parameters.get("net"),
                    offset=parameters.get("offset", 0),
                    limit=parameters.get("limit", 100),
                )
                return {**base, **report}
            if operation == "check_design":
                raw_check = await self._source(target.session_id, native128.PCB_CHECK, args)
                after = await self._source(target.session_id, native128.PCB_SNAPSHOT, args)
                if native128.pcb_snapshot_digest(after) != revision:
                    raise EdaError("SOURCE_CHANGED", "PCB revision changed during native DRC check")
                return normalize_pcb_drc_check(raw_check, target, revision)
        raise EdaError("UNSUPPORTED_CAPABILITY", "No calibrated native PCB reader for this operation")

    async def write_capabilities(self, target: Target) -> dict:
        if not self.vendor_profile or target.connection_epoch != self.epoch:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Controlled writes require the measured native 4.1.128 profile")
        if target.document_kind == "PCB":
            try:
                async with self.lock:
                    result = await self._source(target.session_id, native128.PCB_PROBE_WRITE,
                        {"project_id": target.project_id, "document_id": target.document_id})
                if not isinstance(result, dict):
                    raise EdaError("UNSUPPORTED_CAPABILITY", "PCB write capability probe has no structured result")
                state = native128.envelope(result.get("persist", {}))
            except EdaError as exc:
                if exc.code in {"TARGET_MISMATCH", "SOURCE_CHANGED"}:
                    raise
                raise EdaError("UNSUPPORTED_CAPABILITY", "Required native PCB write capability could not be verified") from exc
            if result.get("methods") != ["function"] * 10 or state.get("isFolder") is not True:
                raise EdaError("UNSUPPORTED_CAPABILITY", "Required PCB modify/save/disk/reload capabilities are unavailable")
            if state.get("pendingDocs") != [] or state.get("pendingManifest") is not False:
                raise EdaError("SOURCE_CHANGED", "Wait for external pending writes before previewing")
            sync_ready = result.get("sync") == ["function", "function"] and bool((result.get("board") or {}).get("schematicUuid"))
            routing = result.get("routing") if isinstance(result.get("routing"), list) else []
            pour = result.get("pour") if isinstance(result.get("pour"), list) else []
            route_ready = routing == ["function"] * 5
            pour_ready = pour == ["function"] * 5 and route_ready
            rip_ready = route_ready and len(pour) == 5 and pour[1] == "function" and pour[3] == "function"
            return {
                "move_pcb_component": True,
                "sync_schematic_to_pcb": sync_ready,
                "route_pcb_net": route_ready,
                "pour_pcb_copper": pour_ready,
                "rip_pcb_net": rip_ready,
                "rollback_routing_state": pour_ready,
            }
        if target.document_kind != "SCH_PAGE":
            raise EdaError("UNSUPPORTED_CAPABILITY", "Controlled writes require the measured native 4.1.128 schematic or PCB profile")
        try:
            async with self.lock:
                result = await self._source(target.session_id, native128.PROBE_WRITE,
                    {"project_id": target.project_id, "document_id": target.document_id})
            if not isinstance(result, dict):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Write capability probe has no structured result")
            state = native128.envelope(result.get("persist", {}))
        except EdaError as exc:
            if exc.code in {"TARGET_MISMATCH", "SOURCE_CHANGED"}:
                raise
            raise EdaError("UNSUPPORTED_CAPABILITY", "Required native write capability could not be verified") from exc
        if result.get("methods") != ["function"] * 8 or state.get("isFolder") is not True:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Required write/save/disk/canvas/reload capabilities are unavailable")
        if state.get("pendingDocs") != [] or state.get("pendingManifest") is not False:
            raise EdaError("SOURCE_CHANGED", "Wait for external pending writes before previewing")
        extended = result.get("extended") if isinstance(result.get("extended"), dict) else {}
        return {"set_component_properties": True, "move_component": True,
                "place_component": extended.get("place_component") == ["function"] * 3,
                "connect_pins": extended.get("connect_pins") == ["function"] * 2}

    async def mutate(self, target: Target, operation: dict, expected: dict, *, expires_at: str) -> dict:
        guard("apply_change", confirm=True, mode=self.settings.mode)
        if not self.vendor_profile or target.connection_epoch != self.epoch:
            raise EdaError("TARGET_MISMATCH", "Native epoch/profile changed")
        expires_at_ms = int(datetime.fromisoformat(expires_at).timestamp() * 1000)
        action = operation.get("action")
        async with self.lock:
            if action in {None, "set_component_properties", "move_component"}:
                result = await self._source(target.session_id, native128.UPDATE,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms, **operation})
                value = native128.envelope(result)
                component = next((c for c in expected["components"] if c["primitiveId"] == operation["component_id"]), {})
                if (not isinstance(value, dict) or set(value) != {"primitiveId", "designator"}
                        or value.get("primitiveId") != operation["component_id"] or value.get("designator") != component.get("designator")):
                    raise EdaError("OUTCOME_UNKNOWN", "Source update did not return the exact planned object; do not retry")
                return value
            if action == "place_component":
                result = await self._source(target.session_id, native128.PLACE,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms, **operation})
                value = native128.envelope(result)
                existing_ids = {c["primitiveId"] for c in expected.get("components", [])}
                if (not isinstance(value, dict) or set(value) != {"primitiveId", "designator"}
                        or not isinstance(value.get("primitiveId"), str) or not value["primitiveId"]
                        or value["primitiveId"] in existing_ids
                        or not isinstance(value.get("designator"), str) or not value["designator"]
                        or (operation.get("designator") and value["designator"] != operation["designator"])):
                    raise EdaError("OUTCOME_UNKNOWN", "Source placement did not return a valid new component; do not retry")
                return value
            if action == "connect_pins":
                result = await self._source(target.session_id, native128.CONNECT,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms, "wires": operation["wires"]})
                value = native128.envelope(result)
                wires = value.get("wires") if isinstance(value, dict) else None
                planned = operation["wires"]
                if (not isinstance(wires, list) or len(wires) != len(planned)
                        or any(not isinstance(w, dict) or not isinstance(w.get("primitiveId"), str) or not w["primitiveId"]
                               or not isinstance(w.get("net"), str) for w in wires)
                        or len({w["primitiveId"] for w in wires}) != len(wires)):
                    raise EdaError("OUTCOME_UNKNOWN", "Source wire creation did not return the planned wires; do not retry")
                for spec, created in zip(planned, wires):
                    if spec.get("net") and created["net"].upper() != spec["net"].upper():
                        raise EdaError("OUTCOME_UNKNOWN", "Source wire net name did not match the planned net; do not retry")
                return value
            if action == "move_pcb_component":
                result = await self._source(target.session_id, native128.PCB_MOVE,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms, **operation})
                value = native128.envelope(result)
                component = next((c for c in expected.get("components", []) if c["primitiveId"] == operation["component_id"]), {})
                if (not isinstance(value, dict) or value.get("primitiveId") != operation["component_id"]
                        or value.get("designator") != component.get("designator")
                        or not math.isclose(float(value.get("x", math.nan)), float(operation["x"]), abs_tol=1e-2)
                        or not math.isclose(float(value.get("y", math.nan)), float(operation["y"]), abs_tol=1e-2)):
                    raise EdaError("OUTCOME_UNKNOWN", "PCB component move did not return the exact planned pose; do not retry")
                return value
            if action == "sync_schematic_to_pcb":
                result = await self._source(target.session_id, native128.PCB_SYNC,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms, "schematic_uuid": operation["schematic_uuid"]})
                value = native128.envelope(result)
                if not isinstance(value, dict) or value.get("imported") is not True or not isinstance(value.get("designators"), list):
                    raise EdaError("OUTCOME_UNKNOWN", "PCB importChanges did not return a verified sync summary; do not retry")
                return value
            if action == "route_pcb_net":
                route_timeout = max(self.settings.timeout, 45.0)
                result = await self._source(target.session_id, native128.PCB_ROUTE,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms,
                     "lines": operation["lines"], "vias": operation["vias"],
                     "verify_mode": operation["verify_mode"], "commit": operation["commit"]},
                    timeout=route_timeout)
                value = native128.envelope(result)
                if not isinstance(value, dict) or not isinstance(value.get("committed"), bool) or not isinstance(value.get("rolledBack"), bool):
                    raise EdaError("OUTCOME_UNKNOWN", "PCB route execution did not return a verified transaction summary; do not retry")
                return value
            if action == "pour_pcb_copper":
                pour_timeout = max(self.settings.timeout, 60.0)
                result = await self._source(target.session_id, native128.PCB_POUR,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms,
                     "net": operation["net"], "layer": operation["layer"],
                     "polygon_source": operation["polygon_source"],
                     "fill_method": operation["fill_method"],
                     "preserve_silos": operation["preserve_silos"],
                     "pour_name": operation["pour_name"],
                     "pour_priority": operation["pour_priority"],
                     "line_width_mil": operation["line_width_mil"],
                     "verify_mode": operation["verify_mode"], "commit": operation["commit"]},
                    timeout=pour_timeout)
                value = native128.envelope(result)
                if not isinstance(value, dict) or not isinstance(value.get("committed"), bool) or not isinstance(value.get("rolledBack"), bool):
                    raise EdaError("OUTCOME_UNKNOWN", "PCB copper pour execution did not return a verified transaction summary; do not retry")
                return value
            if action in {"rip_pcb_net", "rollback_routing_state"}:
                rip_timeout = max(self.settings.timeout, 45.0)
                result = await self._source(target.session_id, native128.PCB_RIP_OR_ROLLBACK,
                    {"project_id": target.project_id, "document_id": target.document_id, "expected": expected,
                     "expires_at_ms": expires_at_ms,
                     "delete_line_ids": operation["delete_line_ids"],
                     "delete_via_ids": operation["delete_via_ids"],
                     "delete_pour_ids": operation["delete_pour_ids"],
                     "restore_lines": operation.get("restore_lines") or [],
                     "restore_vias": operation.get("restore_vias") or [],
                     "restore_pours": operation.get("restore_pours") or [],
                     "rebuild_layers": operation.get("rebuild_layers") or []},
                    timeout=rip_timeout)
                value = native128.envelope(result)
                if not isinstance(value, dict) or not isinstance(value.get("deletedLineIds"), list):
                    raise EdaError("OUTCOME_UNKNOWN", "PCB rip/rollback did not return a verified summary; do not retry")
                return value
            raise EdaError("UNSUPPORTED_CAPABILITY", "Unregistered controlled-write action")

    async def fabrication_preflight(self, target: Target) -> dict:
        guard("build_fabrication_package", mode=self.settings.mode)
        if target.connection_epoch != self.epoch:
            raise EdaError("TARGET_MISMATCH", "Native connection epoch changed; rebind target")
        await self.connect()
        if not self.vendor_profile or target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "Fabrication export requires the measured native 4.1.128 PCB profile")
        async with self.lock:
            result = await self._source(target.session_id, native128.PCB_FABRICATION_PREFLIGHT,
                                        {"project_id": target.project_id, "document_id": target.document_id})
        if not isinstance(result, dict):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Fabrication capability probe returned an invalid envelope")
        state = native128.envelope(result.get("persist", {}))
        if state.get("isFolder") is not True:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Fabrication export requires a local folder project")
        if state.get("pendingDocs") != [] or state.get("pendingManifest") is not False:
            raise EdaError("UNSAVED_CHANGES", "Project has unsaved/pending disk writes; save and settle before exporting fabrication files")
        methods = result.get("methods") if isinstance(result.get("methods"), dict) else {}
        required = ("gerber", "bom", "cpl", "saveToFs", "drc")
        if any(methods.get(k) != "function" for k in required):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Required native PCB manufacture export APIs are unavailable on this host")
        return {"methods": methods, "persist": state, "client_build": native128.VERSION}

    async def export_fabrication_files(
        self,
        target: Target,
        *,
        gerber_path: Path,
        bom_path: Path,
        cpl_path: Path,
        step_path: Path | None = None,
        board_stem: str = "Board",
    ) -> dict:
        guard("build_fabrication_package", mode=self.settings.mode)
        if target.connection_epoch != self.epoch:
            raise EdaError("TARGET_MISMATCH", "Native connection epoch changed; rebind target")
        await self.connect()
        if not self.vendor_profile or target.document_kind != "PCB":
            raise EdaError("UNSUPPORTED_CAPABILITY", "Fabrication export requires the measured native 4.1.128 PCB profile")
        export_timeout = max(self.settings.timeout, 60.0 if step_path is not None else 30.0)
        args = {
            "project_id": target.project_id,
            "document_id": target.document_id,
            "gerber_name": f"{board_stem}_Gerber",
            "gerber_path": gerber_path.as_posix(),
            "bom_name": f"{board_stem}_BOM",
            "bom_path": bom_path.as_posix(),
            "cpl_name": f"{board_stem}_CPL.csv",
            "cpl_path": cpl_path.as_posix(),
            "include_step": step_path is not None,
            "step_name": f"{board_stem}_3D",
            "step_path": step_path.as_posix() if step_path is not None else "",
            "timeout_ms": max(1, int((export_timeout - 2) * 1000)),
        }
        async with self.lock:
            result = await self._source(target.session_id, native128.PCB_FABRICATION_EXPORT, args, timeout=export_timeout)
        return native128.envelope(result)

    async def persist(self, target: Target) -> dict:
        guard("save_and_verify", confirm=True, mode=self.settings.mode)
        if not self.vendor_profile or target.connection_epoch != self.epoch:
            raise EdaError("TARGET_MISMATCH", "Native epoch/profile changed")
        template = native128.PCB_PERSIST if target.document_kind == "PCB" else native128.PERSIST
        async with self.lock:
            return await self._source(target.session_id, template,
                {"project_id": target.project_id, "document_id": target.document_id,
                 "timeout_ms": max(1, int((self.settings.timeout - 2) * 1000 / 3))})

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.kill()
            await self.process.wait()
        self.tools.clear()
        self.vendor_profile = False
        self.session_paths.clear()
        self.library_ids.clear()
        self.schematic_netlists.clear()
        # Do not silently reconnect a dead child or reuse its target epoch.
        self.epoch = str(uuid.uuid4())
