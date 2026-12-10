from __future__ import annotations

from ..eprj3.index import Snapshot, load_project
from ..models import EdaError, Target
from ..operations import guard
from ..settings import Settings


class OfflineTransport:
    def __init__(self, settings: Settings):
        self.settings = settings

    def snapshot(self, target: Target) -> Snapshot:
        if target.transport != "offline" or not target.local_path:
            raise EdaError("TARGET_MISMATCH", "Expected a local offline target")
        snapshot = load_project(target.local_path, self.settings)
        if not any(doc["document_id"] == target.document_id for doc in snapshot.documents):
            raise EdaError("TARGET_MISMATCH", "The bound document is no longer present")
        return snapshot

    async def read(self, operation: str, target: Target, parameters: dict) -> dict:
        guard(operation)
        snapshot = self.snapshot(target)
        base = {"source": "offline_records", "authoritative": False, "revision": snapshot.revision,
                "target": target.model_dump(), "complete": snapshot.complete,
                "limitations": snapshot.limitations}
        if operation == "inspect_project":
            return {**base, **snapshot.summary()}
        if operation == "check_design":
            return {**base, "status": "unavailable", "reason": "Offline files cannot run native ERC/DRC"}
        if operation in {"query_schematic_nets", "search_library", "inspect_library_device"}:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Offline declarations are not authoritative netlists or a live library")
        documents = [doc for doc in snapshot.documents if doc["document_id"] == target.document_id]
        if len(documents) != 1:
            raise EdaError("TARGET_MISMATCH", "Bound document identity is not unique")
        file, scope = documents[0]["file"], documents[0]["scope"]
        records = [r for r in snapshot.records if (r.file, r.scope) == (file, scope)]
        entities = [e for e in snapshot.entities if (e["file"], e["scope"]) == (file, scope)]
        if operation == "inspect_pins":
            component_id = parameters["component_id"]
            entities = [e for e in entities if e["kind"] in {"PIN", "PAD"}
                        and e["identity"].get("component") == component_id]
            return {**base, "pins": entities, "complete": False,
                    "note": "Static declarations only; empty output does not establish that the component has no pins"}
        if operation == "inspect_document":
            return {**base, "entities": entities,
                    "opaque_records": [{"file": r.file, "line": r.line, "type": r.kind,
                                        "sha256": r.sha256, "raw": r.raw} for r in records if r.opaque]}
        raise EdaError("UNSUPPORTED_CAPABILITY", "No offline implementation for this read")
