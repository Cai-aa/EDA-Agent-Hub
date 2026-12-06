"""Review assembly data and prepare a local manufacturing handoff from saved KiCad files."""

from __future__ import annotations

import csv
import hashlib
import json
import os
import tempfile
from collections import Counter, defaultdict
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from . import cli
from .project import Project, revision
from .review import saved_inputs
from .sexpr import Form, parse


BOM_COLUMNS = ("Reference", "Value", "Footprint", "Datasheet", "Manufacturer", "MPN", "Quantity")
PLACEMENT_COLUMNS = ("Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side")
GERBER_LAYERS = {
    "F.Mask": "F.Mask", "B.Mask": "B.Mask", "F.Paste": "F.Paste", "B.Paste": "B.Paste",
    "F.SilkS": "F.Silkscreen", "B.SilkS": "B.Silkscreen",
    "F.Silkscreen": "F.Silkscreen", "B.Silkscreen": "B.Silkscreen", "Edge.Cuts": "Edge.Cuts",
}
BLOCKING_DRC_TYPES = {
    "net_conflict", "missing_footprint", "extra_footprint", "duplicate_footprints",
    "footprint_symbol_mismatch", "invalid_outline",
}


def _export(format_name: str, domain: str, document: Path, output: Path, *options: str) -> None:
    result = cli.invoke([domain, "export", format_name, *options, "--output", str(output),
                         str(document)], document.parent)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-1200:]
        raise ValueError(f"KiCad {format_name} export failed (exit {result.returncode}): {detail}")


def _csv_rows(path: Path, columns: tuple[str, ...]) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle, strict=True)
        try:
            if next(reader, None) != list(columns):
                raise ValueError(f"Unexpected KiCad CSV header in {path.name}")
            return [dict(zip(columns, row, strict=True)) for row in reader]
        except (csv.Error, ValueError) as exc:
            raise ValueError(f"Invalid KiCad CSV in {path.name}: {exc}") from exc


def _export_bom(
    project: Project, path: Path, manufacturer_field: str, mpn_field: str,
) -> list[dict[str, str]]:
    fields = ("Reference", "Value", "Footprint", "Datasheet", manufacturer_field, mpn_field, "QUANTITY")
    if len({field.casefold() for field in fields}) != len(fields):
        raise ValueError("Use distinct BOM properties for manufacturer and MPN")
    for field in (manufacturer_field, mpn_field):
        if not field or field != field.strip() or any(c in ",${}" or ord(c) < 32 for c in field):
            raise ValueError("Use a KiCad symbol property name for manufacturer and MPN")
    _export("bom", "sch", project.document("schematic"), path,
            "--fields", ",".join(fields), "--labels", ",".join(BOM_COLUMNS), "--exclude-dnp")
    return _csv_rows(path, BOM_COLUMNS)


def _bom_findings(rows: list[dict[str, str]]) -> list[dict]:
    findings = []
    parts: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        missing = [field for field in BOM_COLUMNS[1:-1] if row[field].strip() in ("", "~")]
        if missing:
            findings.append({"type": "missing_fields", "reference": row["Reference"], "fields": missing})
        if "Manufacturer" not in missing and "MPN" not in missing:
            parts[(row["Manufacturer"].strip(), row["MPN"].strip())].append(row)
    for (manufacturer, mpn), group in parts.items():
        differences = {}
        for field in ("Value", "Footprint"):
            values = sorted({row[field].strip() for row in group} - {"", "~"})
            if len(values) > 1:
                differences[field] = values
        if differences:
            findings.append({
                "type": "part_design_mismatch", "manufacturer": manufacturer, "mpn": mpn,
                "references": [row["Reference"] for row in group], "differences": differences,
            })
    return findings


def audit_bom(project: Project, manufacturer_field: str, mpn_field: str, offset: int, limit: int) -> dict:
    before = saved_inputs(project, "schematic")
    with tempfile.TemporaryDirectory(prefix="kicad-mcp-bom-") as directory:
        rows = _export_bom(project, Path(directory) / "bom.csv", manufacturer_field, mpn_field)
    if saved_inputs(project, "schematic") != before:
        raise ValueError("Saved schematic inputs changed during BOM export. Audit the latest revision again.")
    findings = _bom_findings(rows)
    next_offset = offset + limit
    return {
        "project": str(project.file), "source": "saved_schematic_bom",
        "source_revision": revision(before),
        "manufacturer_field": manufacturer_field, "mpn_field": mpn_field,
        "component_count": len(rows), "finding_count": len(findings),
        "counts_by_type": dict(Counter(item["type"] for item in findings)),
        "rows": rows[offset:next_offset], "findings": findings[offset:next_offset],
        "next_offset": next_offset if next_offset < max(len(rows), len(findings)) else None,
    }


def _gerber_layers(board_data: bytes) -> list[str]:
    board = parse(board_data.decode("utf-8"), "kicad_pcb")
    enabled = [entry.atom(1).value for entry in board.one("layers").items[1:] if isinstance(entry, Form)]
    if "Edge.Cuts" not in enabled or not {"F.Cu", "B.Cu"}.issubset(enabled):
        raise ValueError("Fabrication requires a PCB with front and back copper and Edge.Cuts")
    return [layer if layer.endswith(".Cu") else GERBER_LAYERS[layer] for layer in enabled
            if layer.endswith(".Cu") or layer in GERBER_LAYERS]


def _require_file(path: Path) -> Path:
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError(f"KiCad did not produce a nonempty {path.name}")
    return path


def _gerber_files(directory: Path, layers: list[str]) -> list[Path]:
    jobs = list(directory.glob("*.gbrjob"))
    if len(jobs) != 1:
        raise ValueError("KiCad did not produce one Gerber job file")
    job = json.loads(_require_file(jobs[0]).read_bytes())
    entries = job.get("FilesAttributes") if isinstance(job, dict) else None
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ValueError("KiCad Gerber job does not list the exported layers")
    plots = {_require_file(path) for path in directory.glob("*.gbr")}
    listed = {entry.get("Path", "") for entry in entries}
    functions = [str(entry.get("FileFunction", "")).partition(",")[0] for entry in entries]
    if (len(entries) != len(layers) or len(plots) != len(layers)
            or listed != {plot.name for plot in plots} or functions.count("Profile") != 1
            or functions.count("Copper") != sum(layer.endswith(".Cu") for layer in layers)):
        raise ValueError("KiCad Gerber job does not match the requested layers and files")
    return [jobs[0], *sorted(plots)]


def _hash(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def build_fabrication_package(
    project: Project, manufacturer_field: str, mpn_field: str, limit: int, source_revision: str | None,
) -> dict:
    board = project.document("pcb")
    before = saved_inputs(project, "project")
    response = {"project": str(project.file), "source": "saved_files", "source_revision": revision(before)}
    if source_revision is not None and response["source_revision"] != source_revision:
        raise ValueError("The saved project revision changed. Review the project again.")
    with tempfile.TemporaryDirectory(prefix=".kicad-mcp-fab-", dir=project.file.parent) as directory:
        staging = Path(directory)
        reports = staging / "checks"
        reports.mkdir()
        checks = []
        blockers = []
        for kind in ("erc", "parity"):
            check = cli.check(project, kind, None, reports)
            findings = check.pop("findings")
            check["report_file"] = f"checks/{kind}.json"
            checks.append({**check, "findings": findings[:limit], "truncated": len(findings) > limit})
            blockers.extend(
                {"check": kind, **item} for item in findings
                if not item.get("excluded") and item.get("severity") != "exclusion"
                and (item.get("severity") == "error" or
                     (kind == "parity" and item.get("type") in BLOCKING_DRC_TYPES))
            )
        response.update({"checks": checks, "blocker_count": len(blockers), "blockers": blockers[:limit]})
        if saved_inputs(project, "project") != before:
            raise ValueError("Saved project inputs changed during fabrication checks. Build again.")
        if blockers:
            for check in checks:
                del check["report_file"]
            return {**response, "status": "blocked", "package": None}

        layers = _gerber_layers(before[board.name])
        gerbers = staging / "gerbers"
        drill = staging / "drill"
        assembly = staging / "assembly"
        for folder in (gerbers, drill, assembly):
            folder.mkdir()
        _export("gerbers", "pcb", board, gerbers, "--no-protel-ext", "--layers", ",".join(layers))
        artifacts = _gerber_files(gerbers, layers)
        _export("drill", "pcb", board, drill, "--format", "excellon", "--drill-origin", "absolute",
                "--excellon-units", "mm", "--excellon-separate-th")
        drill_files = sorted(drill.glob("*.drl"))
        if not {f"{board.stem}-{kind}.drl" for kind in ("PTH", "NPTH")}.issubset(
            {path.name for path in drill_files}
        ):
            raise ValueError("KiCad did not produce separate PTH and NPTH drill files")
        artifacts.extend(_require_file(path) for path in drill_files)
        placements = assembly / "placement.csv"
        _export("pos", "pcb", board, placements,
                "--format", "csv", "--units", "mm", "--side", "both", "--exclude-dnp")
        placement_rows = _csv_rows(placements, PLACEMENT_COLUMNS)
        bom = assembly / "bom.csv"
        rows = _export_bom(project, bom, manufacturer_field, mpn_field)
        findings = _bom_findings(rows)
        bom_audit = assembly / "bom-audit.json"
        bom_audit.write_text(json.dumps({
            "manufacturer_field": manufacturer_field, "mpn_field": mpn_field,
            "component_count": len(rows), "findings": findings,
        }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        artifacts.extend((placements, bom, bom_audit, reports / "erc.json", reports / "parity.json"))

        manifest = {
            "schema_version": 1, "project": project.file.name, "source_revision": response["source_revision"],
            "inputs": {name: hashlib.sha256(data).hexdigest() for name, data in sorted(before.items())},
            "kicad_version": cli.version(project.workspace), "gerber_layers": layers,
            "placement_units": "mm", "drill_origin": "absolute",
            "checks": [{key: check[key] for key in ("check", "status", "counts_by_severity", "report_file")}
                       for check in checks],
            "files": {path.relative_to(staging).as_posix(): {"bytes": path.stat().st_size, "sha256": _hash(path)}
                      for path in sorted(artifacts)},
        }
        archive = staging / "fabrication.zip"
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as bundle:
            for path in sorted(artifacts):
                bundle.write(path, path.relative_to(staging).as_posix())
            bundle.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
        if saved_inputs(project, "project") != before:
            raise ValueError("Saved project inputs changed during fabrication export. Build again.")
        archive_sha256 = _hash(archive)
        destination = Path(tempfile.mkdtemp(prefix="kicad-fabrication-", dir=project.file.parent))
        package = destination / archive.name
        try:
            os.replace(archive, package)
        except OSError:
            destination.rmdir()
            raise
    return {
        **response, "status": "created", "package": str(package), "package_sha256": archive_sha256,
        "artifact_count": len(artifacts), "component_count": len(rows), "placement_count": len(placement_rows),
        "bom_finding_count": len(findings), "manifest": "manifest.json",
    }
