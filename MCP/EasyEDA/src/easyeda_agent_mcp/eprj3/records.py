"""Bounded line-record reader. Unknown/positional payloads remain opaque, never guessed."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from ..models import EdaError
from ..security import within
from ..settings import Settings

KNOWN = {"DOCHEAD", "COMPONENT", "PIN", "WIRE", "NET", "ATTR", "PAD", "PAD_NET", "LINE", "TRACK", "VIA", "BOARD", "PANEL"}


@dataclass
class Record:
    file: str
    line: int
    scope: str
    kind: str
    entity_id: str | None
    payload: dict | None
    raw: Any
    sha256: str
    opaque: bool
    dialect: str = "fixture"
    document_kind: str | None = None
    deleted: bool = False


def check_depth(value: Any, maximum: int) -> None:
    pending = [(value, 0)]
    while pending:
        node, depth = pending.pop()
        if depth > maximum:
            raise EdaError("RESULT_TOO_LARGE", "Record nesting limit exceeded")
        if isinstance(node, dict):
            pending.extend((item, depth + 1) for item in node.values())
        elif isinstance(node, list):
            pending.extend((item, depth + 1) for item in node)


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise EdaError("CHECK_ERROR", "Duplicate JSON property")
        result[key] = value
    return result


def read_records(path: Path, root: Path, settings: Settings):
    path = within(path, settings.require_workspace())
    scope = None
    seen_heads = set()
    size = 0
    line_number = 0
    document_kind = None
    verified_vendor = False
    with path.open("rb") as stream:
        while True:
            line = stream.readline(settings.max_line_bytes + 1)
            if not line:
                break
            line_number += 1
            size += len(line)
            if len(line) > settings.max_line_bytes or size > settings.max_file_bytes:
                raise EdaError("RESULT_TOO_LARGE", "Record line/file byte limit exceeded")
            if not line.strip():
                continue
            try:
                text = line.decode("utf-8-sig").rstrip("\r\n").lstrip()
                decoder = json.JSONDecoder(object_pairs_hook=_pairs,
                    parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
                first, end = decoder.raw_decode(text)
                dialect = "vendor" if isinstance(first, dict) else "fixture"
                deleted = False
                if dialect == "vendor":
                    if text[end:end + 2] != "||":
                        raise ValueError("Missing vendor record delimiter")
                    if text.endswith("|"):
                        data = text[end + 2:-1]
                    elif not line.endswith((b"\n", b"\r")):
                        # Measured native save omits the terminal | on the last
                        # complete JSON record in .epan2/.epcb2/.ecfg files.
                        data = text[end + 2:]
                    else:
                        raise ValueError("Missing vendor record terminator")
                    deleted = data == ""
                    body = decoder.decode(data) if data else None
                    raw = {"header": first, "data": body}
                else:
                    if text[end:].strip():
                        raise ValueError("Trailing record content")
                    raw = first
            except RecursionError as exc:
                raise EdaError("RESULT_TOO_LARGE", "Record nesting exceeds parser safety limit") from exc
            except (ValueError, UnicodeError) as exc:
                raise EdaError("CHECK_ERROR", f"Invalid or truncated record at {path.name}:{line_number}") from exc
            check_depth(raw, settings.max_depth)
            if dialect == "vendor":
                kind = first.get("type")
                if not isinstance(kind, str) or not kind or len(kind) > 128:
                    raise EdaError("CHECK_ERROR", "Vendor record header has no bounded type")
                payload = body if isinstance(body, dict) else None
                entity_id = payload.get("uuid") if kind == "DOCHEAD" and payload else first.get("id")
                if kind == "DOCHEAD":
                    document_kind = (payload or {}).get("docType")
                    verified_vendor = str((payload or {}).get("editVersion", "")).split(".eafc")[0] == "4.1.128"
            else:
                if not isinstance(raw, list) or not raw or not isinstance(raw[0], str):
                    raise EdaError("CHECK_ERROR", "Expected a typed array or vendor header record")
                kind = raw[0]
                payload = raw[1] if len(raw) == 2 and isinstance(raw[1], dict) else None
                entity_id = payload.get("id", payload.get("uuid")) if payload else None
            if entity_id is not None and (not isinstance(entity_id, str) or not entity_id or len(entity_id) > 512):
                raise EdaError("CHECK_ERROR", "Record ID must be a nonempty string")
            if kind == "DOCHEAD":
                # Do not assign the current document to the preceding segment.
                scope = str(entity_id or f"segment-{len(seen_heads) + 1}")
                if scope in seen_heads:
                    raise EdaError("CHECK_ERROR", "Duplicate DOCHEAD identity")
                seen_heads.add(scope)
            elif scope is None:
                raise EdaError("CHECK_ERROR", "Record encountered before DOCHEAD")
            opaque = kind not in KNOWN or (payload is None and not deleted)
            if dialect == "vendor":
                if not verified_vendor:
                    opaque = True
                if kind == "LINE" and document_kind not in {"SCH_PAGE", "SYMBOL", "SIMULATION"}:
                    opaque = True
                if kind == "PAD_NET":
                    try:
                        keyed = json.loads(entity_id or "null")
                        if (document_kind != "PCB" or not isinstance(keyed, list) or len(keyed) != 4
                                or keyed[0] != "PAD_NET" or not all(isinstance(v, str) for v in keyed[1:])
                                or not keyed[1] or not keyed[2]):
                            opaque = True
                    except ValueError:
                        opaque = True
            yield Record(path.relative_to(root).as_posix(), line_number, scope, kind, entity_id,
                         payload, raw, hashlib.sha256(line).hexdigest(), opaque,
                         dialect, document_kind, deleted)
    if scope is None:
        raise EdaError("CHECK_ERROR", "Document has no DOCHEAD")
