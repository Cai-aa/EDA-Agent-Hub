"""V1 two-phase policy and fail-closed persistence verification.

No arbitrary operation/template enters this module. Two measured schematic
updates are supported; placement and pin wiring remain explicit capability gaps.
"""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal
from pydantic import Field, field_validator
from .models import EdaError, StrictModel, Target
from .operations import guard
from .project import manifest, project_path
from .eprj3.records import read_records, _pairs, check_depth
from .transports.native128 import digest, normalize_netlist

RESERVED = {"Symbol", "SymbolName", "Symbols", "Device", "DeviceName", "Devices", "Footprint",
            "FootprintName", "Footprints", "Unique ID", "Designator", "Reuse Block", "Group ID", "Channel ID", "Multi-Part Group"}


class ChangeOperation(StrictModel):
    action: Literal["set_component_properties", "move_component", "place_component", "connect_pins"]
    component_id: str = Field(min_length=1, max_length=512)
    properties: dict[str, str] | None = None
    x: float | None = Field(default=None, strict=True)
    y: float | None = Field(default=None, strict=True)


class ChangePreview(StrictModel):
    preview_id: str
    target: Target
    target_digest: str
    base_revision: str
    operations_hash: str
    expires_at: str


class ApplyRequest(StrictModel):
    preview_id: str = Field(min_length=1, max_length=128)
    target_digest: str = Field(min_length=1, max_length=512)
    base_revision: str = Field(min_length=1, max_length=512)
    confirm: Literal[True]

    @field_validator("confirm", mode="before")
    @classmethod
    def exact_confirmation(cls, value):
        if value is not True:
            raise ValueError("Explicit boolean true is required")
        return value


class PersistenceState(StrictModel):
    execution_status: str = "not_started"
    verification_status: str = "unavailable"
    persistence_status: str = "unavailable"
    engineering_check_status: str = "unavailable"
    stages: list[str] = Field(default_factory=lambda: ["save", "disk_barrier", "canvas_barrier", "reload", "fresh_readback"])


@dataclass
class Plan:
    preview: ChangePreview
    operation: dict
    baseline: dict
    deadline: float
    state: str = "previewed"
    applied_snapshot: dict | None = None


def _stable_snapshot(snapshot: dict) -> dict:
    value = copy.deepcopy(snapshot)
    value["netlist"] = json.loads(value["netlist"])
    value["components"].sort(key=lambda c: c["primitiveId"])
    for component in value["components"]:
        component["pins"].sort(key=lambda p: p["pinId"])
        for key in ("@Update Date", "@Update Time"):
            component["properties"].pop(key, None)
    return value


def _expected_snapshot(snapshot: dict, operation: dict) -> dict:
    value = _stable_snapshot(snapshot)
    c = next(c for c in value["components"] if c["primitiveId"] == operation["component_id"])
    if operation["action"] == "move_component":
        dx, dy = operation["x"] - c["x"], operation["y"] - c["y"]
        c.update(x=operation["x"], y=operation["y"])
        for pin in c["pins"]:
            pin.update(x=pin["x"] + dx, y=pin["y"] + dy)
    else:
        c["properties"].update(operation["properties"])
        unique = c["properties"].get("Unique ID")
        if unique:
            value["netlist"]["components"][unique]["props"].update(operation["properties"])
    return value


def _disk_records(root, settings, target: Target | None = None) -> dict:
    """Compare every saved atom, including opaque content, not just components."""
    result = {}
    seen = set()
    files, _ = manifest(root, settings)
    for item in files:
        path = root / item["path"]
        if path.suffix.lower() in {".esch2", ".epcb2", ".epan2", ".ecfg"}:
            for r in read_records(path, root, settings):
                if target and r.scope == target.document_id:
                    if ((r.kind == "DOCHEAD" and (r.dialect != "vendor" or r.opaque or r.document_kind != "SCH_PAGE"))
                            or (r.kind in {"COMPONENT", "ATTR"} and r.opaque)):
                        raise EdaError("UNSUPPORTED_CAPABILITY", "Target component/attribute storage profile is not certified")
                key = (r.file, r.scope, r.kind, r.entity_id)
                if key in seen:
                    raise EdaError("UNSUPPORTED_CAPABILITY", "Repeated atom history needs a certified consistency resolver")
                seen.add(key)
                if r.dialect == "vendor":
                    extension = {k: v for k, v in r.raw["header"].items()
                                 if k not in {"type", "id", "ticket", "firstTicket", "client"}}
                    if extension:
                        # Preserve unknown outer-header semantics too. A tuple ID
                        # cannot collide with the vendor's string IDs.
                        result[(r.file, r.scope, "_HEADER_EXTENSION", (r.kind, r.entity_id))] = extension
                if r.kind == "DOCHEAD":
                    # Only documented writer metadata is ignored, not identity/type.
                    data = {k: v for k, v in (r.payload or {}).items() if k not in
                            {"ticket", "firstTicket", "updateTime", "version", "editVersion", "client", "user"}}
                elif r.deleted:
                    continue
                else:
                    data = r.raw.get("data") if r.dialect == "vendor" else r.raw
                result[key] = data
        elif path.suffix.lower() == ".eprj3":
            data = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=_pairs,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
            check_depth(data, settings.max_depth)
            for group in data.get("profile", {}).values():
                if isinstance(group, dict):
                    for entry in group.values():
                        if isinstance(entry, dict):
                            entry.pop("version", None)
                            entry.pop("updateTime", None)
            result[(item["path"], "manifest", "manifest", None)] = data
        else:
            result[(item["path"], "file", "opaque", None)] = item["sha256"]
    return result


def _direct_component(atoms: dict, target: Target, component_id: str):
    matches = [(k, v) for k, v in atoms.items() if k[1:] == (target.document_id, "COMPONENT", component_id)]
    if len(matches) != 1 or not isinstance(matches[0][1], dict):
        raise EdaError("UNSUPPORTED_CAPABILITY", "Exactly one direct native component atom is required")
    attributes = {k: v for k, v in atoms.items() if k[1] == target.document_id and k[2] == "ATTR"
                  and isinstance(v, dict) and v.get("parentId") == component_id}
    return matches[0][0], matches[0][1], attributes


def _verify_disk(before: dict, after: dict, plan: Plan) -> None:
    op, target = plan.operation, plan.preview.target
    baseline_component = next(c for c in plan.baseline["snapshot"]["components"] if c["primitiveId"] == op["component_id"])
    requested = op.get("properties") or {}
    inherited = baseline_component.get("properties", {})
    expected_values = {**inherited, **requested}
    component_key, disk_component, attributes = _direct_component(after, target, op["component_id"])
    old_key, old_component, old_attributes = _direct_component(before, target, op["component_id"])
    if component_key != old_key:
        raise EdaError("PERSISTENCE_UNVERIFIED", "Target atom moved to another file")
    if op["action"] == "move_component":
        if disk_component.get("x") != op["x"] or disk_component.get("y") != op["y"] or disk_component.get("yAxisDirection") != "up":
            raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk target coordinates do not match the plan")
        dx, dy = op["x"] - baseline_component["x"], op["y"] - baseline_component["y"]
        for key, old in old_attributes.items():
            new = attributes.get(key)
            expected_x = old["x"] + dx if old.get("x") is not None else None
            expected_y = old["y"] + dy if old.get("y") is not None else None
            if new is None or new.get("x") != expected_x or new.get("y") != expected_y:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk target attributes did not follow the planned movement")
    else:
        for key, value in requested.items():
            matches = [a for a in attributes.values() if a.get("key") == key]
            if len(matches) != 1 or matches[0].get("value") != value:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh disk target property does not match the plan")
    for key in before.keys() | after.keys():
        old, new = before.get(key), after.get(key)
        if old == new:
            continue
        _, scope, kind, entity_id = key
        if scope != target.document_id or not isinstance(new, dict):
            raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned file/atom change detected")
        if op["action"] == "move_component" and isinstance(old, dict):
            dx, dy = op["x"] - baseline_component["x"], op["y"] - baseline_component["y"]
            if (kind == "COMPONENT" and entity_id == op["component_id"]) or (kind == "ATTR" and old.get("parentId") == op["component_id"]):
                expected = {**old, "x": old["x"] + dx if old.get("x") is not None else None,
                            "y": old["y"] + dy if old.get("y") is not None else None}
                if new == expected:
                    continue
        if op["action"] == "set_component_properties" and kind == "ATTR" and new.get("parentId") == op["component_id"] and new.get("key") in expected_values:
            prop = new["key"]
            # Source properties is a whole-table write. It materializes inherited
            # library values previously stored as null; preview lists these too.
            if (new.get("value") == expected_values[prop] and
                    (old is None or ((prop in requested or old.get("value") is None)
                     and new == {**old, "value": new["value"]}))):
                continue
        # Save may update only these documented drawing timestamp values.
        if kind == "ATTR" and isinstance(old, dict) and old.get("key") in {"@Update Time", "@Update Date"} and new == {**old, "value": new.get("value")}:
            continue
        raise EdaError("PERSISTENCE_UNVERIFIED", "Unplanned saved object change detected")


class ChangeManager:
    def __init__(self, sessions, *, clock=time.monotonic, ttl: float = 300):
        self.sessions = sessions
        self.settings = sessions.settings
        self.clock, self.ttl = clock, ttl
        self.plans: dict[str, Plan] = {}
        self.locks: dict[tuple, asyncio.Lock] = {}
        self.write_admission = asyncio.Lock()
        self.fences: dict[tuple, str] = {}
        self.outcome_unknown = False

    @staticmethod
    def key(target):
        return target.project_id, target.document_id

    def _fence(self, target):
        if self.outcome_unknown:
            raise EdaError("OUTCOME_UNKNOWN", "An uncertain native write blocks all subsequent writes; investigate before establishing a new baseline")
        reason = self.fences.get(self.key(target))
        if not reason and any(key[0] == target.project_id for key in self.fences):
            reason = "PERSISTENCE_UNVERIFIED"  # whole-project baselines cannot overlap unsettled edits
        if reason:
            raise EdaError(reason, "Further writes to this document are blocked pending outcome/persistence investigation")

    async def _capture(self, binding_id):
        target = self.sessions.target(binding_id)
        if target.transport != "native" or not target.local_path:
            raise EdaError("UNSUPPORTED_CAPABILITY", "V1 requires a real local folder project and native schematic profile")
        root = project_path(target.local_path, self.settings)
        # Measured local 4.1.128 identity is SHA-256 of the canonical folder path,
        # not manifest.uuid. Never verify persistence against an unrelated path
        # merely because a session echoed some path text (or a relative alias).
        if hashlib.sha256(str(root).encode("utf-8")).hexdigest() != target.project_id:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Local project/path identity could not be certified; no write permitted")
        files, revision = manifest(root, self.settings)
        read = await self.sessions.read(binding_id, "inspect_document")
        atoms = _disk_records(root, self.settings, target)
        after, end = manifest(root, self.settings)
        if files != after or revision != end:
            raise EdaError("SOURCE_CHANGED", "Project files changed during preview/preflight readback")
        return {"snapshot": read["snapshot"], "atoms": atoms, "files": files,
                "revision": digest({"live": read["revision"], "disk": revision})}

    async def preview(self, binding_id: str, operation: ChangeOperation) -> dict:
        target = self.sessions.target(binding_id)
        self._fence(target)
        for identifier, previous in list(self.plans.items()):
            if previous.state in {"verified", "rejected"} or (previous.state == "previewed" and self.clock() >= previous.deadline):
                del self.plans[identifier]
        if len(self.plans) >= 16:
            raise EdaError("RESULT_TOO_LARGE", "Active preview limit reached; settle or expire existing changes")
        op = operation.model_dump(exclude_none=True)
        if op["action"] in {"place_component", "connect_pins"}:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Placement pin-to-pad mapping and full wiring persistence are not yet live-certified")
        caps = await self.sessions.native.write_capabilities(target)
        if caps.get(op["action"]) is not True:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Requested action was not capability-probed")
        baseline = await self._capture(binding_id)
        component = [c for c in baseline["snapshot"]["components"] if c["primitiveId"] == op["component_id"]]
        if len(component) != 1 or not component[0].get("properties", {}).get("Unique ID"):
            raise EdaError("TARGET_MISMATCH", "Exactly one real electrical component must be selected")
        unique = component[0]["properties"]["Unique ID"]
        if ("Multi-Part Group" in component[0]["properties"] or
                sum(c.get("properties", {}).get("Unique ID") == unique for c in baseline["snapshot"]["components"]) != 1):
            raise EdaError("UNSUPPORTED_CAPABILITY", "V1 multipart/group propagation is not certified")
        _, raw_component, raw_attributes = _direct_component(baseline["atoms"], target, op["component_id"])
        c = component[0]
        if (raw_component.get("yAxisDirection") != "up" or raw_component.get("partId") != c["subPartName"]
                or raw_component.get("x") != c["x"] or raw_component.get("y") != c["y"]
                or raw_component.get("rotation") != c["rotation"] or raw_component.get("isMirror") != c["mirror"]):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Target Source/disk identity or coordinate convention is not certified")
        if any((a.get("x") is not None or a.get("y") is not None) and a.get("yAxisDirection") != "up" for a in raw_attributes.values()):
            raise EdaError("UNSUPPORTED_CAPABILITY", "Target attribute coordinate convention is not certified")
        endpoints = normalize_netlist(baseline["snapshot"]["netlist"], target, component)
        if op["action"] == "set_component_properties":
            props = op.get("properties")
            if (not props or len(props) > 50 or "x" in op or "y" in op
                    or any(not k or len(k) > 100 or len(v) > 4000 or k.startswith("@") or k in RESERVED or k in {"__proto__", "constructor", "prototype"} for k, v in props.items())):
                raise EdaError("INVALID_ARGUMENT", "Provide 1-50 bounded business properties; reserved bindings/designator are immutable")
            if any(sum(a.get("key") == key for a in raw_attributes.values()) > 1 for key in props):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Duplicate target attribute keys need a certified resolver")
        else:
            import math
            if ("properties" in op or any(k not in op or not math.isfinite(op[k]) or abs(op[k]) > 1_000_000 for k in ("x", "y"))):
                raise EdaError("INVALID_ARGUMENT", "Move requires finite x/y in native 0.01-inch units")
            if not component[0].get("pins"):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Move requires certified nonempty real pin membership")
            if any(e["net"] for e in endpoints):
                raise EdaError("UNSUPPORTED_CAPABILITY", "V1 move is certified only for disconnected components; no implicit wire rerouting")
        self._fence(target)  # a different invocation may have become uncertain during preview reads
        preview = ChangePreview(preview_id=str(uuid.uuid4()), target=target, target_digest=digest(target.model_dump()),
            base_revision=baseline["revision"], operations_hash=digest(op),
            expires_at=datetime.fromtimestamp(time.time() + self.ttl, timezone.utc).isoformat())
        self.plans[preview.preview_id] = Plan(preview, op, baseline, self.clock() + self.ttl)
        return {**preview.model_dump(), "operation": op, "expected_difference": {"component_id": op["component_id"], "action": op["action"],
                "fields": op.get("properties") or {"x": op.get("x"), "y": op.get("y")},
                "materialized_effective_properties": component[0]["properties"] if op["action"] == "set_component_properties" else {},
                "metadata_policy": "Document writer clocks/client/user and drawing update timestamps may refresh; identity/type and unknown header extensions remain checked"},

                "source_modified": False, "confirmation_required": True}

    def _plan(self, target, request: ApplyRequest) -> Plan:
        plan = self.plans.get(request.preview_id)
        if not plan or plan.preview.target != target or plan.preview.target_digest != request.target_digest or plan.preview.base_revision != request.base_revision:
            raise EdaError("TARGET_MISMATCH", "Preview target/revision/connection epoch does not match")
        if digest(plan.operation) != plan.preview.operations_hash:
            raise EdaError("TARGET_MISMATCH", "Stored operation hash no longer matches preview")
        return plan

    async def apply(self, binding_id: str, request: ApplyRequest) -> dict:
        guard("apply_change", mode=self.settings.mode, confirm=request.confirm)
        target = self.sessions.target(binding_id)
        async with self.write_admission, self.locks.setdefault(self.key(target), asyncio.Lock()):
            self._fence(target)
            plan = self._plan(target, request)
            if plan.state != "previewed" or self.clock() >= plan.deadline:
                raise EdaError("STALE_PREVIEW", "Preview is expired or already consumed")
            current = await self._capture(binding_id)
            if current["revision"] != plan.preview.base_revision:
                raise EdaError("SOURCE_CHANGED", "Source revision changed since preview; no write was sent")
            await self.sessions.native.write_capabilities(target)
            if self.clock() >= plan.deadline or self.plans.get(request.preview_id) is not plan:
                raise EdaError("STALE_PREVIEW", "Preview expired during preflight; no write was sent")
            plan.state = "applying"
            try:
                result = await self.sessions.native.mutate(target, plan.operation, plan.baseline["snapshot"],
                                                          expires_at=plan.preview.expires_at)
            except EdaError as exc:
                if exc.code in {"TARGET_MISMATCH", "SOURCE_CHANGED", "STALE_PREVIEW"}:
                    plan.state = "rejected"
                    raise
                plan.state = "outcome_unknown"
                self.outcome_unknown = True
                self.fences[self.key(target)] = "OUTCOME_UNKNOWN"
                raise EdaError("OUTCOME_UNKNOWN", "Write may still execute; never retry automatically") from exc
            except BaseException as exc:
                plan.state = "outcome_unknown"
                self.outcome_unknown = True
                self.fences[self.key(target)] = "OUTCOME_UNKNOWN"
                raise EdaError("OUTCOME_UNKNOWN", "Write interrupted; never retry automatically") from exc
            plan.state = "applied"
            self.fences[self.key(target)] = "PERSISTENCE_UNVERIFIED"
            return {"ok": True, "preview_id": request.preview_id, "execution_status": "executed",
                    "persistence_status": "unverified", "verification_status": "pending", "result": result}

    async def save(self, binding_id: str, request: ApplyRequest) -> dict:
        guard("save_and_verify", mode=self.settings.mode, confirm=request.confirm)
        target = self.sessions.target(binding_id)
        async with self.write_admission, self.locks.setdefault(self.key(target), asyncio.Lock()):
            if self.outcome_unknown:
                raise EdaError("OUTCOME_UNKNOWN", "An uncertain native write blocks save/reload too; no automatic retry")
            plan = self._plan(target, request)
            if plan.state != "applied" or self.fences.get(self.key(target)) == "OUTCOME_UNKNOWN":
                raise EdaError("PERSISTENCE_UNVERIFIED", "Only a known executed change may enter persistence verification")
            try:
                evidence = await self.sessions.native.persist(target)
                after = await self._capture(binding_id)  # no transport/parser cache exists
                if _stable_snapshot(after["snapshot"]) != _expected_snapshot(plan.baseline["snapshot"], plan.operation):
                    raise EdaError("PERSISTENCE_UNVERIFIED", "Fresh target/other-object readback does not match expected state")
                _verify_disk(plan.baseline["atoms"], after["atoms"], plan)
            except BaseException as exc:
                plan.state = "persistence_unverified"
                self.fences[self.key(target)] = "PERSISTENCE_UNVERIFIED"
                raise EdaError("PERSISTENCE_UNVERIFIED", "Save/Barrier/reload/fresh whole-project verification is incomplete") from exc
            plan.state = "verified"
            plan.baseline.clear()  # settled plans must not retain whole-project snapshots
            self.fences.pop(self.key(target), None)
            return {"ok": True, "preview_id": request.preview_id, "execution_status": "executed", "verification_status": "verified",
                    "persistence_status": "verified", "engineering_check_status": "unavailable", "revision": after["revision"],
                    "stages": PersistenceState().stages, "evidence": evidence,
                    "scope": "Current local folder project atoms and fresh schematic snapshot; not manufacturing sign-off"}


def save_and_verify(*, confirm: bool = False):
    """Legacy direct helper cannot bypass the manager or its preview binding."""
    guard("save_and_verify", confirm=confirm)
