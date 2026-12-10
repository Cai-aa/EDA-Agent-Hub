from __future__ import annotations

import hashlib
import json
from collections import Counter, defaultdict
from .eprj3.index import Snapshot, load_project
from .models import EdaError
from .settings import Settings


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _scope(item):
    return item["file"], item["scope"], item["kind"]


def _fallback(item):
    identity = item["identity"]
    if item["kind"] in {"PIN", "PAD"}:
        if not all(identity.get(key) for key in ("component", "pin", "unit_id")):
            return None
        return (*_scope(item), "pin", str(identity["component"]), str(identity["pin"]), str(identity["unit_id"]))
    if identity.get("reference"):
        return (*_scope(item), "reference", str(identity["reference"]), str(identity.get("unit_id", "")))
    return None


def _network(value):
    # Endpoint membership order has no electrical meaning. Other arrays keep order.
    result = dict(value)
    if isinstance(result.get("endpoints"), list):
        result["endpoints"] = sorted(result["endpoints"], key=canonical)
    return result


def compare_snapshots(left: Snapshot, right: Snapshot, *, limit: int = 200) -> dict:
    changes = []
    ambiguities = []
    old = list(left.entities)
    new = list(right.entities)
    pairs = []
    used_old = set()
    used_new = set()
    by_id = {(*_scope(item), item["id"]): i for i, item in enumerate(new) if item["id"]}
    for i, item in enumerate(old):
        key = (*_scope(item), item["id"])
        if item["id"] and key in by_id:
            j = by_id[key]
            pairs.append((i, j))
            used_old.add(i)
            used_new.add(j)
    a, b = defaultdict(list), defaultdict(list)
    for items, used, mapping in ((old, used_old, a), (new, used_new, b)):
        for i, item in enumerate(items):
            if i not in used and (key := _fallback(item)):
                mapping[key].append(i)
    for key in sorted(set(a) | set(b)):
        if len(a[key]) > 1 or len(b[key]) > 1:
            ambiguities.append({"status": "ambiguous", "key": list(key),
                                "before_count": len(a[key]), "after_count": len(b[key])})
            used_old.update(a[key])
            used_new.update(b[key])
        elif a[key] and b[key]:
            pairs.append((a[key][0], b[key][0]))
            used_old.update(a[key])
            used_new.update(b[key])
    for i, j in pairs:
        before, after = old[i], new[j]
        for field, kind in (("properties", "properties"), ("geometry", "geometry"),
                            ("declared_network", "static_declared_network"), ("identity", "identity")):
            va, vb = before[field], after[field]
            if field == "identity":
                va = {k: v for k, v in va.items() if k not in {"id", "uuid"}}
                vb = {k: v for k, v in vb.items() if k not in {"id", "uuid"}}
            if field == "declared_network":
                va, vb = _network(va), _network(vb)
            if canonical(va) != canonical(vb):
                changes.append({"change": kind, "scope": list(_scope(before)), "id": before["id"],
                                "before": va, "after": vb})
    for items, used, kind in ((old, used_old, "removed"), (new, used_new, "added")):
        for i, item in enumerate(items):
            if i not in used:
                changes.append({"change": kind, "entity": item})
    heads_left = {(r.file, r.scope): r.payload for r in left.records if r.kind == "DOCHEAD"}
    heads_right = {(r.file, r.scope): r.payload for r in right.records if r.kind == "DOCHEAD"}
    for key in sorted(set(heads_left) | set(heads_right)):
        if canonical(heads_left.get(key)) != canonical(heads_right.get(key)):
            changes.append({"change": "document_metadata", "scope": list(key),
                            "before": heads_left.get(key), "after": heads_right.get(key)})
    def opaque(snapshot):
        return Counter((r.file, r.scope, hashlib.sha256(canonical(r.raw).encode()).hexdigest())
                       for r in snapshot.records if r.opaque)
    if opaque(left) != opaque(right):
        changes.append({"change": "opaque", "meaning": "Unknown record content changed; semantic coverage incomplete"})
    changes.sort(key=canonical)
    if len(changes) + len(ambiguities) > limit:
        raise EdaError("RESULT_TOO_LARGE", "Diff exceeds requested limit; compare smaller projects")
    return {"source": "offline_records", "authoritative": False,
            "before_revision": left.revision, "after_revision": right.revision,
            "status": "ambiguous" if ambiguities else "compared",
            "complete": left.complete and right.complete and not ambiguities,
            "changes": changes, "ambiguities": ambiguities,
            "limitations": sorted(set(left.limitations + right.limitations))}


def compare_designs(before: str, after: str, settings: Settings, *, limit: int = 200) -> dict:
    left = load_project(before, settings)
    right = load_project(after, settings)
    # Revalidate both after the combined read, not only each individual load.
    from .project import manifest
    if manifest(left.path, settings)[1] != left.revision or manifest(right.path, settings)[1] != right.revision:
        raise EdaError("SOURCE_CHANGED", "A comparison input changed during the combined read")
    return compare_snapshots(left, right, limit=limit)
