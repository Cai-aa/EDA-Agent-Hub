from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from ..models import EdaError
from ..project import manifest, project_path
from ..settings import Settings
from .records import Record, read_records
from .schema import entity


@dataclass
class Snapshot:
    path: Path
    revision: str
    files: list[dict]
    documents: list[dict]
    records: list[Record]
    entities: list[dict]
    complete: bool
    limitations: list[str]

    def summary(self) -> dict:
        return {"source": "offline_records", "authoritative": False, "revision": self.revision,
                "project": str(self.path), "files": self.files, "documents": self.documents,
                "record_count": len(self.records), "entity_count": len(self.entities),
                "complete": self.complete, "limitations": self.limitations,
                "native_check": "unavailable"}


def load_project(value: str, settings: Settings) -> Snapshot:
    root = project_path(value, settings)
    try:
        files, revision = manifest(root, settings)
        records = []
        documents = []
        entities = []
        seen = set()
        limitations = {"Offline declarations are not authoritative connectivity or native ERC/DRC",
                       "Vendor header/object subset is measured on 4.1.128; positional/unknown records remain opaque"}
        complete = True
        document_files = [item for item in files if Path(item["path"]).suffix.lower() in {".esch2", ".epcb2", ".epan2", ".ecfg"}]
        if not document_files:
            complete = False
            limitations.add("No supported document files found")
        for item in document_files:
            for record in read_records(root / item["path"], root, settings):
                if len(records) >= settings.max_records:
                    raise EdaError("RESULT_TOO_LARGE", "Project record count limit exceeded")
                records.append(record)
                if record.kind == "DOCHEAD":
                    if not record.payload or (record.payload.get("format_version") != "fixture-1"
                            and (record.dialect != "vendor" or record.opaque)):
                        complete = False
                        limitations.add("DOCHEAD format version is unverified; semantic subset only")
                    documents.append({"document_id": f"{record.file}#{record.scope}", "scope": record.scope,
                                      "kind": record.document_kind or Path(record.file).suffix[1:], "file": record.file,
                                      "metadata": record.payload or {}, "opaque": record.opaque})
                if record.entity_id and record.kind != "DOCHEAD":
                    key = record.file, record.scope, record.entity_id
                    if key in seen:
                        raise EdaError("CHECK_ERROR", "Duplicate entity ID within one document scope")
                    seen.add(key)
                if record.deleted:
                    # Deletion atoms retain provenance, but are not live engineering entities.
                    continue
                if record.opaque:
                    complete = False
                    limitations.add(f"Opaque record coverage: {record.kind}")
                elif record.kind != "DOCHEAD":
                    data, known_geometry = entity(record)
                    entities.append(data)
                    if not known_geometry:
                        complete = False
                        limitations.add("Unknown coordinate scale/origin; raw units were not converted")
        after, after_revision = manifest(root, settings)
        if revision != after_revision or files != after:
            raise EdaError("SOURCE_CHANGED", "Input manifest or SHA-256 revision changed while reading")
        return Snapshot(root, revision, files, documents, records, entities, complete, sorted(limitations))
    except EdaError as exc:
        if exc.code == "CHECK_ERROR" and "revision" in locals():
            try:
                if manifest(root, settings)[1] != revision:
                    raise EdaError("SOURCE_CHANGED", "Input changed while parsing; malformed mixed-revision data discarded") from exc
            except FileNotFoundError as disappeared:
                raise EdaError("SOURCE_CHANGED", "Input disappeared while parsing") from disappeared
        raise
    except FileNotFoundError as exc:
        raise EdaError("SOURCE_CHANGED", "Project input disappeared while reading") from exc
