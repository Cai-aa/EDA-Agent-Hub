from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .sexpr import Atom, Form, parse, quoted, replace


@dataclass(frozen=True)
class Project:
    workspace: Path
    file: Path

    @classmethod
    def open(cls, workspace: Path, project_file: str) -> Project:
        root = workspace.resolve(strict=True)
        path = (root / project_file).resolve(strict=True)
        if not root.is_dir() or not path.is_relative_to(root):
            raise ValueError("Project is outside KICAD_MCP_WORKSPACE")
        if not path.is_file() or path.suffix.lower() != ".kicad_pro":
            raise ValueError("An existing .kicad_pro is required")
        return cls(root, path)

    def document(self, kind: str) -> Path:
        path = self.file.with_suffix({"pcb": ".kicad_pcb", "schematic": ".kicad_sch"}[kind])
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Expected a regular project sibling: {path.name}")
        return path

    def stage_inputs(self) -> dict[str, bytes]:
        # Preserve the project-specific design rules and companion schematic/PCB when present.
        if any(os.path.lexists(self.file.parent / name) for name in ("sym-lib-table", "fp-lib-table")):
            raise ValueError("Staging projects with custom library tables is not supported yet")
        files = {self.file.name: self.file.read_bytes()}
        for extension in (".kicad_pcb", ".kicad_sch", ".kicad_dru"):
            path = self.file.with_suffix(extension)
            if os.path.lexists(path):
                if not path.is_file() or path.resolve() != path:
                    raise ValueError(f"Expected a regular project sibling: {path.name}")
                files[path.name] = path.read_bytes()
        schematic = files.get(self.file.with_suffix(".kicad_sch").name)
        if schematic is not None and parse(schematic.decode("utf-8"), "kicad_sch").forms("sheet"):
            raise ValueError("Staging hierarchical schematics is not supported yet")
        return files


def revision(files: dict[str, bytes]) -> str:
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in files.items()}
    return hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest()


def coordinate(value: str) -> str:
    try:
        number = Decimal(value)
        if not number.is_finite() or abs(number) >= 2000:
            raise ValueError("Coordinate must be finite and within ±2000 mm")
        if number != number.quantize(Decimal("0.000001")):
            raise ValueError("Coordinates must have nanometre precision or coarser")
    except InvalidOperation as exc:
        raise ValueError(f"Invalid coordinate: {value!r}") from exc
    return format(number.quantize(Decimal("0.000001")), "f")


def footprint_rows(root: Form) -> list[dict[str, str]]:
    rows = []
    for footprint in root.forms("footprint"):
        at = footprint_position(footprint)
        identifier = (footprint.forms("uuid") or footprint.forms("tstamp"))
        legacy_ref = [form for form in footprint.forms("fp_text") if form.atom(1).value == "reference"]
        props = [form for form in footprint.forms("property") if form.atom(1).value == "Reference"]
        ref = (props or legacy_ref)
        rows.append({
            "reference": ref[0].atom(2).value if len(ref) == 1 else "",
            "uuid": identifier[0].atom(1).value if len(identifier) == 1 else "",
            "x_mm": at.atom(1).value,
            "y_mm": at.atom(2).value,
            "footprint": footprint.atom(1).value,
        })
    return rows


def footprint_position(footprint: Form) -> Form:
    if footprint.forms("transform"):
        return footprint.one("transform").one("translate")
    return footprint.one("at")


def patch_footprint(source: str, item_uuid: str, x_mm: str, y_mm: str) -> tuple[str, dict]:
    root = parse(source, "kicad_pcb")
    matches = [
        footprint for footprint in root.forms("footprint")
        if any(tag.atom(1).value == item_uuid for tag in footprint.forms("uuid") + footprint.forms("tstamp"))
    ]
    if len(matches) != 1:
        raise ValueError("Target UUID must identify one footprint")
    footprint = matches[0]
    if any(isinstance(part, Atom) and part.value == "locked" for part in footprint.items[2:]):
        raise ValueError("Footprint is locked")
    locks = footprint.forms("locked")
    if locks and (len(locks) != 1 or len(locks[0].items) != 2 or locks[0].atom(1).value != "no"):
        raise ValueError("Footprint is locked")
    at = footprint_position(footprint)
    x, y = at.atom(1), at.atom(2)
    x_new, y_new = coordinate(x_mm), coordinate(y_mm)
    updated = replace(source, [(x, x_new), (y, y_new)])
    return updated, {
        "uuid": item_uuid,
        "before_mm": [x.value, y.value],
        "after_mm": [x_new, y_new],
    }


def patch_value(source: str, item_uuid: str, value: str) -> tuple[str, dict]:
    if not value.strip() or len(value) > 256 or any(ord(char) < 32 for char in value):
        raise ValueError("Value must contain 1–256 printable characters")
    root = parse(source, "kicad_sch")
    matches = [
        symbol for symbol in root.forms("symbol")
        if symbol.one("uuid").atom(1).value == item_uuid
    ]
    if len(matches) != 1:
        raise ValueError("Target UUID must identify one schematic symbol")
    symbol = matches[0]
    reference = symbol.property("Reference").value
    if any(other is not symbol and other.property("Reference").value == reference
           for other in root.forms("symbol")):
        raise ValueError("Changing a shared value across multi-unit or unannotated symbols is not supported")
    before = symbol.property("Value")
    return replace(source, [(before, quoted(value))]), {
        "uuid": item_uuid,
        "reference": reference,
        "before": before.value,
        "after": value,
    }


def write_candidate(project: Project, files: dict[str, bytes]) -> Path:
    parent = Path(tempfile.mkdtemp(prefix="kicad-candidate-", dir=project.file.parent))
    # Publish the .kicad_pro last so a partial write cannot be opened as a candidate project.
    try:
        for name, data in sorted(files.items(), key=lambda entry: entry[0] == project.file.name):
            (parent / name).write_bytes(data)
    except OSError:
        for name in files:
            (parent / name).unlink(missing_ok=True)
        parent.rmdir()
        raise
    return parent / project.file.name
