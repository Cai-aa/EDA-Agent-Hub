from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from .eprj3.index import load_project
from .models import EdaError, Target
from .security import within
from .settings import Settings
from .transports.child_mcp import ChildMCPTransport
from .transports.gateway import GatewayTransport
from .transports.offline import OfflineTransport


class Sessions:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.epoch = str(uuid.uuid4())
        self.offline = OfflineTransport(settings)
        self.native = ChildMCPTransport(settings)
        self.gateway = GatewayTransport(settings)
        self.projects: dict[str, Path] = {}
        self.bindings: dict[str, Target] = {}
        self.native_sessions: set[str] = set()
        self.gateway_sessions: set[str] = set()

    def _register(self, path: str | Path):
        from .project import project_path
        root = project_path(str(path), self.settings)
        session_id = "offline-" + hashlib.sha256(str(root).encode()).hexdigest()[:20]
        if len(self.projects) >= 500 and session_id not in self.projects:
            raise EdaError("RESULT_TOO_LARGE", "Session count exceeds limit")
        self.projects[session_id] = root
        return {"session_id": session_id, "project_id": str(root), "transport": "offline",
                "connection_epoch": self.epoch}

    async def list_sessions(self, project: str | None = None, transport: str = "offline") -> dict:
        if self.settings.transport not in {"auto", transport}:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Requested transport conflicts with configured transport; no automatic cross-track fallback")
        if transport == "native":
            if project:
                raise EdaError("INVALID_ARGUMENT", "Native discovery does not accept a local project path")
            result = await self.native.list_sessions()
            items = result.get("sessions")
            if not isinstance(items, list) or len(items) > 200:
                raise EdaError("CHECK_ERROR", "Native session response is invalid")
            try:
                ids = [item["session_id"] for item in items]
                if not all(isinstance(value, str) and value for value in ids) or len(set(ids)) != len(ids):
                    raise ValueError("Invalid session IDs")
                self.native_sessions = set(ids)
            except (KeyError, TypeError, ValueError) as exc:
                raise EdaError("CHECK_ERROR", "Native session identities are invalid") from exc
            return {"sessions": items, "transport": "native", "connection_epoch": self.native.epoch}
        if transport == "gateway":
            if project:
                raise EdaError("INVALID_ARGUMENT", "Gateway discovery does not accept a local project path")
            result = await self.gateway.list_sessions()
            items = result.get("sessions")
            if not isinstance(items, list) or len(items) > 64:
                raise EdaError("CHECK_ERROR", "Gateway session response is invalid")
            try:
                ids = [item["session_id"] for item in items]
                if not all(isinstance(value, str) and value for value in ids) or len(set(ids)) != len(ids):
                    raise ValueError("Invalid gateway window IDs")
                self.gateway_sessions = set(ids)
            except (KeyError, TypeError, ValueError) as exc:
                raise EdaError("CHECK_ERROR", "Gateway session identities are invalid") from exc
            return {"sessions": items, "transport": "gateway",
                    "connection_epoch": result.get("bridge_epoch") or self.gateway.epoch,
                    "bridge_url": result.get("bridge_url")}
        if transport != "offline":
            raise EdaError("INVALID_ARGUMENT", "Unknown transport")
        if project:
            items = [self._register(project)]
        else:
            root = within(self.settings.require_workspace(), self.settings.require_workspace())
            if root.suffix.lower() == ".eprj3":
                items = [self._register(root)]
            else:
                items = []
                # One level only, bounded enumeration; no recursive filesystem scan.
                for i, child in enumerate(root.iterdir()):
                    if i >= self.settings.max_files:
                        raise EdaError("RESULT_TOO_LARGE", "Workspace entry limit exceeded; supply a project path")
                    if child.suffix.lower() == ".eprj3":
                        items.append(self._register(child))
        return {"sessions": items, "transport": "offline", "connection_epoch": self.epoch}

    async def list_documents(self, session_id: str) -> dict:
        if session_id in self.projects:
            snapshot = load_project(str(self.projects[session_id]), self.settings)
            return {"documents": snapshot.documents, "session_id": session_id, "transport": "offline",
                    "project_id": str(snapshot.path), "revision": snapshot.revision,
                    "connection_epoch": self.epoch, "authoritative": False}
        if session_id in self.native_sessions:
            result = await self.native.list_documents(session_id)
            if result.get("session_id") != session_id:
                raise EdaError("TARGET_MISMATCH", "Native document enumeration returned another session")
            return result
        if session_id in self.gateway_sessions:
            result = await self.gateway.list_documents(session_id)
            if result.get("session_id") != session_id:
                raise EdaError("TARGET_MISMATCH", "Gateway document enumeration returned another window")
            return result
        raise EdaError("TARGET_MISMATCH", "Unknown session; enumerate sessions before binding")

    async def bind(self, session_id: str | None, document_id: str | None, project_id: str | None = None) -> dict:
        candidates = list(self.projects) + sorted(self.native_sessions) + sorted(self.gateway_sessions)
        if not session_id:
            if len(candidates) != 1:
                raise EdaError("AMBIGUOUS_SESSION", "Specify exactly one enumerated session")
            session_id = candidates[0]
        response = await self.list_documents(session_id)
        docs = response.get("documents")
        if not isinstance(docs, list) or len(docs) > self.settings.max_files:
            raise EdaError("CHECK_ERROR", "Invalid document enumeration")
        matching = [doc for doc in docs if not document_id or doc.get("document_id") == document_id]
        if len(matching) != 1:
            raise EdaError("AMBIGUOUS_SESSION" if len(matching) > 1 else "TARGET_MISMATCH",
                           "Specify exactly one enumerated document")
        document = matching[0]
        if session_id in self.projects:
            transport = "offline"
            actual_project = str(self.projects[session_id])
            conn_epoch = self.epoch
            local_path = actual_project
        elif session_id in self.native_sessions:
            transport = "native"
            actual_project = document.get("project_id")
            conn_epoch = self.native.epoch
            local_path = self.native.session_paths.get(session_id)
        elif session_id in self.gateway_sessions:
            transport = "gateway"
            actual_project = document.get("project_id")
            conn_epoch = self.gateway.current_epoch(session_id)
            if not conn_epoch:
                raise EdaError("BRIDGE_DISCONNECTED", "Gateway window disconnected during binding; re-enumerate windows")
            local_path = None
        else:
            raise EdaError("TARGET_MISMATCH", "Unknown session; enumerate sessions before binding")
        if not actual_project or (project_id and actual_project != project_id):
            raise EdaError("TARGET_MISMATCH", "Project identity does not match the selected document")
        target = Target(project_id=actual_project, document_id=document["document_id"],
                        document_kind=document.get("kind", "unknown"), session_id=session_id,
                        connection_epoch=conn_epoch, transport=transport, local_path=local_path)
        if len(self.bindings) >= 500:
            raise EdaError("RESULT_TOO_LARGE", "Binding count limit exceeded; restart the server")
        binding_id = str(uuid.uuid4())
        self.bindings[binding_id] = target
        return {"binding_id": binding_id, "target": target.model_dump(), "note": "Server routing only; no page activation or GUI change"}

    def target(self, binding_id: str) -> Target:
        target = self.bindings.get(binding_id)
        if target is None:
            raise EdaError("TARGET_MISMATCH", "Unknown binding; explicitly bind an enumerated document")
        if target.transport == "offline":
            if target.connection_epoch != self.epoch:
                raise EdaError("TARGET_MISMATCH", "Connection epoch changed; binding is invalid")
            return target
        if target.transport == "native":
            if target.connection_epoch != self.native.epoch:
                raise EdaError("TARGET_MISMATCH", "Connection epoch changed; binding is invalid")
            return target
        if target.transport == "gateway":
            live_epoch = self.gateway.current_epoch(target.session_id)
            if not live_epoch or target.connection_epoch != live_epoch:
                raise EdaError("BRIDGE_DISCONNECTED", "Gateway window disconnected or connection epoch changed; rebind target")
            return target
        raise EdaError("TARGET_MISMATCH", "Unknown binding transport")

    async def read(self, binding_id: str, operation: str, parameters: dict | None = None) -> dict:
        target = self.target(binding_id)
        if target.transport == "offline":
            return await self.offline.read(operation, target, parameters or {})
        if target.transport == "native":
            return await self.native.read(operation, target, parameters or {})
        if target.transport == "gateway":
            return await self.gateway.read(operation, target, parameters or {})
        raise EdaError("TARGET_MISMATCH", "Unknown binding transport")
