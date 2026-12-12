"""Native PCB fabrication package export, independent Python verification, hashed manifest, and atomic publish.

Never executes arbitrary JS/eval/shell, never uses GUI clicks, never submits orders or uploads
files externally, and never writes into the source project directory.
"""
from __future__ import annotations

import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import shutil
import stat
import uuid
import zipfile
from typing import Any

from . import __version__
from .eprj3.records import read_records
from .models import EdaError, Target
from .operations import guard
from .pcb import compare_schematic_pcb_parity, extract_outline_geometry, point_in_closed_polygons
from .project import manifest, project_path
from .security import within
from .settings import Settings
from .transports.native128 import VERSION as NATIVE_BUILD_VERSION, mil_to_mm_decimal, normalize_pcb_angle

MAX_ZIP_ENTRIES = 128
MAX_ZIP_UNCOMPRESSED_BYTES = 128 * 1024 * 1024
MAX_ZIP_ENTRY_BYTES = 32 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 200.0
MAX_COORD_MM = 10_000.0
MAX_BOARD_DIM_MM = 2_000.0

PACKAGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")

FABRICATION_DISCLAIMER = (
    "Local fabrication package validation independently parses RS-274X Gerber files, "
    "Excellon drill files, BOM, and Pick-and-Place (CPL) tables and cross-checks them "
    "against the bound EasyEDA PCB snapshot and netlist. It does NOT replace manufacturer "
    "DFM review, impedance/stackup engineering, supply-chain sourcing, or human engineering sign-off."
)

# RS-274X patterns
_FS_RE = re.compile(r"%FS([LT])([AI])X(\d)(\d)Y(\d)(\d)\*%")
_MO_RE = re.compile(r"%MO(MM|IN)\*%")
_ADD_RE = re.compile(r"%ADD(\d+)[A-Za-z_][^%*]*\*%")
_LAYER_COMMENT_RE = re.compile(r"G04\s+Layer:\s*([^*]+)\*", re.IGNORECASE)
_GERBER_OP_RE = re.compile(
    r"^(?:G0?[123])?(?:X([+-]?\d+))?(?:Y([+-]?\d+))?(?:I[+-]?\d+)?(?:J[+-]?\d+)?(?:D0?([123]))?\*$"
)

# Excellon patterns
_EXCELLON_TOOL_DEF_RE = re.compile(r"^T0*(\d+)C([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
_EXCELLON_TOOL_SEL_RE = re.compile(r"^T0*(\d+)$", re.IGNORECASE)
_EXCELLON_COORD_RE = re.compile(
    r"^(?:X([+-]?\d+(?:\.\d+)?))?(?:Y([+-]?\d+(?:\.\d+)?))?(?:G85(?:X([+-]?\d+(?:\.\d+)?))?(?:Y([+-]?\d+(?:\.\d+)?))?)?$",
    re.IGNORECASE,
)
_EXCELLON_FMT_RE = re.compile(r"^(METRIC|INCH)(?:,(LZ|TZ))?(?:,([0.]+))?", re.IGNORECASE)

_COORD_VALUE_RE = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d+)?|\.\d+))\s*(mm|mil|in|inch)?\s*$", re.IGNORECASE)

_GERBER_EXTENSIONS = {
    ".gtl", ".gbl", ".gts", ".gbs", ".gto", ".gbo", ".gtp", ".gbp", ".gko", ".gm1", ".gbr",
}
_INNER_COPPER_EXT_RE = re.compile(r"^\.g(?:l?\d+)$", re.IGNORECASE)
_DRILL_EXTENSIONS = {".drl", ".xln", ".exc"}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sanitize_stem(value: str | None, fallback: str = "Board") -> str:
    if not value:
        return fallback
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", value.strip()).strip("_")
    return cleaned[:40] or fallback


def _validate_package_name(name: str) -> str:
    if not isinstance(name, str) or not PACKAGE_NAME_RE.fullmatch(name) or ".." in name:
        raise EdaError(
            "INVALID_ARGUMENT",
            "package_name must be 1-64 safe characters [A-Za-z0-9._-] without path traversal",
        )
    return name


def _is_relative_to(child: Path, parent: Path) -> bool:
    try:
        child.relative_to(parent)
        return True
    except ValueError:
        return False


def resolve_artifact_base_dir(settings: Settings, project_root: Path, output_dir: str | None = None) -> Path:
    """Resolve and sandbox-validate the output directory; never allow writing into source project."""
    resolved_project = project_root.resolve(strict=True)
    if settings.artifact_root is not None:
        raw_root = settings.artifact_root
        if raw_root == raw_root.parent:
            raise EdaError("PATH_ESCAPE", "EASYEDA_MCP_ARTIFACT_ROOT cannot be a filesystem root")
        # Validate every existing ancestor and reject symlinks/reparse/UNC/ADS.
        within(raw_root, raw_root.parent, must_exist=False)
        raw_root.mkdir(parents=True, exist_ok=True)
        sandbox_root = within(raw_root, raw_root, must_exist=True)
        base_dir = within(output_dir, sandbox_root, must_exist=False) if output_dir else sandbox_root
    else:
        workspace = within(settings.require_workspace(), settings.require_workspace(), must_exist=True)
        if output_dir:
            base_dir = within(output_dir, workspace, must_exist=False)
        else:
            base_dir = within(workspace / ".easyeda-artifacts", workspace, must_exist=False)

    if base_dir == resolved_project or _is_relative_to(base_dir, resolved_project):
        raise EdaError("PATH_ESCAPE", "Fabrication artifacts must never be written inside the source project directory")
    return base_dir


def _decode_tabular_bytes(raw: bytes, label: str) -> tuple[str, str]:
    """Decode UTF-16LE/BE (JLCEDA Pro default) or UTF-8 tabular text cleanly."""
    if not raw:
        raise EdaError("CHECK_ERROR", f"{label} file is empty")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError as exc:
            raise ValueError(f"Corrupted UTF-16 text in {label}: {exc}") from exc
    if b"\x00" in raw:
        raise ValueError(f"Unexpected NUL bytes in non-BOM {label} file")
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw.decode("utf-8-sig"), "utf-8-sig"
        except UnicodeDecodeError as exc:
            raise ValueError(f"Corrupted UTF-8 text in {label}: {exc}") from exc
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError as exc:
        raise ValueError(f"Undecodable text in {label}: {exc}") from exc


def _parse_tabular(raw: bytes, label: str) -> tuple[list[str], list[list[str]], str, str]:
    text, encoding = _decode_tabular_bytes(raw, label)
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        raise ValueError(f"{label} contains no header or data lines")
    header_line = lines[0]
    delimiter = "\t" if "\t" in header_line else ","
    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delimiter)
    rows = list(reader)
    if not rows or not rows[0]:
        raise ValueError(f"{label} header row is empty")
    header = [cell.strip() for cell in rows[0]]
    data_rows = rows[1:]
    return header, data_rows, encoding, delimiter


# ---------------------------------------------------------------------------
# 1. Safe ZIP extraction (Zip-Slip & Zip-Bomb protection)
# ---------------------------------------------------------------------------

def safe_extract_zip(
    zip_path: Path,
    dest_dir: Path,
    *,
    max_entries: int = MAX_ZIP_ENTRIES,
    max_entry_bytes: int = MAX_ZIP_ENTRY_BYTES,
    max_total_bytes: int = MAX_ZIP_UNCOMPRESSED_BYTES,
    max_ratio: float = MAX_ZIP_COMPRESSION_RATIO,
) -> list[Path]:
    """Extract a zip archive strictly inside dest_dir with Zip-Slip and Zip-Bomb guards."""
    dest_root = dest_dir.resolve(strict=True)
    extracted: list[Path] = []
    total_written = 0

    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except (zipfile.BadZipFile, OSError) as exc:
        raise EdaError("CHECK_ERROR", f"Invalid Gerber ZIP archive: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) == 0:
            raise EdaError("CHECK_ERROR", "Gerber ZIP archive contains no files")
        if len(infos) > max_entries:
            raise EdaError("RESULT_TOO_LARGE", f"Gerber ZIP exceeds maximum entry limit ({max_entries})")

        for info in infos:
            name = info.filename
            if not name or "\x00" in name:
                raise EdaError("PATH_ESCAPE", "ZIP entry has empty or NUL filename")
            # Reject symlinks encoded in Unix external attributes
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                raise EdaError("PATH_ESCAPE", f"Symlink ZIP entry is forbidden: {name}")
            # Reject absolute paths, drive letters, UNC, ADS, and traversal
            if name.startswith(("/", "\\")) or ":" in name:
                raise EdaError("PATH_ESCAPE", f"Illegal absolute/drive/ADS ZIP entry path: {name}")
            win_path = PureWindowsPath(name)
            posix_path = PurePosixPath(name.replace("\\", "/"))
            if win_path.is_absolute() or posix_path.is_absolute():
                raise EdaError("PATH_ESCAPE", f"Absolute ZIP entry path is forbidden: {name}")
            parts = [p for p in re.split(r"[\\/]", name) if p]
            if any(part in {".", ".."} for part in parts):
                raise EdaError("PATH_ESCAPE", f"Path traversal ZIP entry is forbidden: {name}")

            if info.is_dir():
                if parts:
                    target_dir = within(dest_root.joinpath(*parts), dest_root, must_exist=False)
                    target_dir.mkdir(parents=True, exist_ok=True)
                continue

            if not parts:
                raise EdaError("PATH_ESCAPE", "ZIP file entry has no relative path components")

            if info.file_size > max_entry_bytes:
                raise EdaError("RESULT_TOO_LARGE", f"ZIP entry {name} exceeds single-file size limit")

            target_file = within(dest_root.joinpath(*parts), dest_root, must_exist=False)
            target_file.parent.mkdir(parents=True, exist_ok=True)
            within(target_file.parent, dest_root, must_exist=True)

            written = 0
            with zf.open(info, "r") as src, target_file.open("wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    written += len(chunk)
                    total_written += len(chunk)
                    if written > max_entry_bytes:
                        raise EdaError("RESULT_TOO_LARGE", f"ZIP entry {name} exceeded decompressed file size limit")
                    if total_written > max_total_bytes:
                        raise EdaError("RESULT_TOO_LARGE", "ZIP archive exceeded total decompressed size limit")
                    if written > 65536:
                        ratio = written / max(1, info.compress_size)
                        if ratio > max_ratio:
                            raise EdaError("RESULT_TOO_LARGE", f"ZIP entry {name} exceeded compression ratio limit")
                    dst.write(chunk)
            extracted.append(target_file)

    extracted.sort()
    return extracted


# ---------------------------------------------------------------------------
# 2. Live-vs-Disk Unsaved Dirty Check for PCB
# ---------------------------------------------------------------------------

def verify_pcb_disk_synced(project_root: Path, settings: Settings, target: Target, pcb_snapshot: dict) -> dict:
    """Verify saved .epcb2 on disk matches live PCB snapshot components and pad nets."""
    disk_components: dict[str, dict] = {}
    disk_pad_nets: dict[tuple[str, str], dict[str, str]] = {}
    found_pcb_scope = False

    for epcb_file in sorted(project_root.rglob("*.epcb2")):
        records = read_records(epcb_file, project_root, settings)
        for rec in records:
            if rec.scope != target.document_id:
                continue
            found_pcb_scope = True
            if rec.kind == "COMPONENT":
                if rec.payload is None:
                    disk_components.pop(rec.entity_id, None)
                elif isinstance(rec.payload, dict):
                    disk_components[rec.entity_id] = rec.payload
            elif rec.kind == "PAD_NET":
                try:
                    parsed_id = json.loads(rec.entity_id)
                except ValueError:
                    continue
                if isinstance(parsed_id, list) and len(parsed_id) >= 4 and parsed_id[0] == "PAD_NET":
                    comp_id = str(parsed_id[1])
                    pad_num = str(parsed_id[2])
                    sub_id = str(parsed_id[3])
                    bucket = disk_pad_nets.setdefault((comp_id, pad_num), {})
                    if rec.payload is None:
                        bucket.pop(sub_id, None)
                    elif isinstance(rec.payload, dict):
                        bucket[sub_id] = str(rec.payload.get("padNet") or "")

    if not found_pcb_scope:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Bound PCB scope was not found in saved .epcb2 project files")

    live_components = {c["primitiveId"]: c for c in pcb_snapshot.get("components") or []}
    if set(live_components) != set(disk_components):
        raise EdaError(
            "UNSAVED_CHANGES",
            "Live PCB component inventory differs from saved .epcb2 on disk; save before exporting fabrication files",
        )

    for cid, live in live_components.items():
        disk = disk_components[cid]
        dx = disk.get("x")
        dy = disk.get("y")
        dangle = disk.get("angle", 0)
        dlayer = disk.get("layerId")
        if (not isinstance(dx, (int, float)) or not isinstance(dy, (int, float))
                or not math.isclose(float(live["x"]), float(dx), abs_tol=0.2)
                or not math.isclose(float(live["y"]), float(dy), abs_tol=0.2)):
            raise EdaError(
                "UNSAVED_CHANGES",
                f"Live PCB component {live.get('designator') or cid} position differs from saved .epcb2 on disk",
            )
        if not math.isclose(normalize_pcb_angle(live.get("rotation", 0)), normalize_pcb_angle(dangle), abs_tol=0.2):
            raise EdaError(
                "UNSAVED_CHANGES",
                f"Live PCB component {live.get('designator') or cid} rotation differs from saved .epcb2 on disk",
            )
        if dlayer is not None and int(live.get("layer", 0)) != int(dlayer):
            raise EdaError(
                "UNSAVED_CHANGES",
                f"Live PCB component {live.get('designator') or cid} layer differs from saved .epcb2 on disk",
            )
        attrs = disk.get("attrs") if isinstance(disk.get("attrs"), dict) else {}
        if "Add into BOM" in attrs and isinstance(attrs["Add into BOM"], str):
            disk_bom = attrs["Add into BOM"].strip().lower() != "no"
            if bool(live.get("addIntoBom", True)) != disk_bom:
                raise EdaError(
                    "UNSAVED_CHANGES",
                    f"Live PCB component {live.get('designator') or cid} Add-into-BOM state differs from saved .epcb2",
                )
        for pad in live.get("pins") or []:
            pnum = str(pad.get("padNumber", ""))
            live_net = str(pad.get("net", ""))
            disk_nets = disk_pad_nets.get((cid, pnum))
            if disk_nets:
                if live_net not in set(disk_nets.values()):
                    raise EdaError(
                        "UNSAVED_CHANGES",
                        f"Live PCB pad {live.get('designator') or cid}.{pnum} net differs from saved .epcb2",
                    )
            elif live_net:
                raise EdaError(
                    "UNSAVED_CHANGES",
                    f"Live PCB pad {live.get('designator') or cid}.{pnum} net '{live_net}' is not saved in .epcb2",
                )

    return {"checked_components": len(live_components), "synced": True}


# ---------------------------------------------------------------------------
# 3. Independent RS-274X Gerber Validator
# ---------------------------------------------------------------------------

def _classify_gerber_layer(filename: str, layer_comment: str | None) -> str:
    low = filename.lower()
    comment = (layer_comment or "").strip().lower()
    ext = Path(filename).suffix.lower()

    if ext == ".gtl" or "toplayer" in low or "toplayer" in comment or "f_cu" in low:
        return "top_copper"
    if ext == ".gbl" or "bottomlayer" in low or "bottomlayer" in comment or "b_cu" in low:
        return "bottom_copper"
    if ext == ".gts" or "topsoldermask" in low or "topsoldermask" in comment or "f_mask" in low:
        return "top_mask"
    if ext == ".gbs" or "bottomsoldermask" in low or "bottomsoldermask" in comment or "b_mask" in low:
        return "bottom_mask"
    if ext == ".gto" or "topsilkscreen" in low or "topsilkscreen" in comment or "f_silks" in low:
        return "top_silkscreen"
    if ext == ".gbo" or "bottomsilkscreen" in low or "bottomsilkscreen" in comment or "b_silks" in low:
        return "bottom_silkscreen"
    if ext == ".gtp" or "toppastemask" in low or "toppastemask" in comment or "f_paste" in low:
        return "top_paste"
    if ext == ".gbp" or "bottompastemask" in low or "bottompastemask" in comment or "b_paste" in low:
        return "bottom_paste"
    if ext in {".gko", ".gm1"} or "boardoutline" in low or "boardoutline" in comment or "profile" in comment or "edge_cuts" in low:
        return "board_outline"
    if _INNER_COPPER_EXT_RE.match(ext) or "inner" in low or "inner" in comment:
        return "inner_copper"
    return "other"


def _decode_gerber_coord(token: str, int_digits: int, dec_digits: int, zero_suppression: str, unit: str) -> float:
    sign = -1.0 if token.startswith("-") else 1.0
    digits = token.lstrip("+-")
    if not digits.isdigit():
        raise ValueError(f"Non-numeric Gerber coordinate: {token}")
    if zero_suppression == "T":
        total = int_digits + dec_digits
        if len(digits) < total:
            digits = digits.ljust(total, "0")
    value = sign * (int(digits) / (10 ** dec_digits))
    return value * 25.4 if unit == "inch" else value


def validate_gerber_file(path: Path) -> dict:
    """Independently parse and validate one RS-274X Gerber file."""
    errors: list[str] = []
    warnings: list[str] = []
    raw = path.read_bytes()
    if not raw:
        return {
            "file": path.name, "layer_role": _classify_gerber_layer(path.name, None),
            "valid": False, "errors": ["Gerber file is empty"], "warnings": [],
            "units": None, "format": None, "aperture_count": 0, "has_eof": False,
            "has_geometry": False, "draw_ops": 0, "flash_ops": 0, "move_ops": 0, "bbox_mm": None,
        }
    if b"\x00" in raw:
        return {
            "file": path.name, "layer_role": _classify_gerber_layer(path.name, None),
            "valid": False, "errors": ["Gerber file contains NUL bytes (binary/corrupted)"], "warnings": [],
            "units": None, "format": None, "aperture_count": 0, "has_eof": False,
            "has_geometry": False, "draw_ops": 0, "flash_ops": 0, "move_ops": 0, "bbox_mm": None,
        }
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        try:
            text = raw.decode("latin-1")
        except UnicodeDecodeError:
            text = ""
            errors.append("Gerber file cannot be decoded as ASCII/UTF-8")

    layer_match = _LAYER_COMMENT_RE.search(text)
    layer_comment = layer_match.group(1).strip() if layer_match else None
    role = _classify_gerber_layer(path.name, layer_comment)

    fs_matches = list(_FS_RE.finditer(text))
    zero_sup = "L"
    coord_mode = "A"
    x_int = x_dec = y_int = y_dec = 0
    fmt_str = None
    if not fs_matches:
        errors.append("Missing RS-274X format specification (%FS...*%)")
    else:
        m = fs_matches[0]
        zero_sup, coord_mode = m.group(1), m.group(2)
        x_int, x_dec, y_int, y_dec = int(m.group(3)), int(m.group(4)), int(m.group(5)), int(m.group(6))
        fmt_str = f"{zero_sup}{coord_mode}X{x_int}{x_dec}Y{y_int}{y_dec}"
        if coord_mode != "A":
            warnings.append("Incremental Gerber coordinates (%FSI) are uncommon for fabrication")

    mo_matches = list(_MO_RE.finditer(text))
    unit: str | None = None
    if not mo_matches:
        errors.append("Missing RS-274X unit specification (%MOMM*% or %MOIN*%)")
    else:
        units_found = {m.group(1) for m in mo_matches}
        if len(units_found) > 1:
            errors.append("Conflicting RS-274X unit declarations in single Gerber file")
        unit = "mm" if mo_matches[0].group(1) == "MM" else "inch"

    apertures = _ADD_RE.findall(text)
    aperture_count = len(set(apertures))

    # Strip comments & extended parameters to inspect commands sequentially
    draw_ops = flash_ops = move_ops = region_count = 0
    in_region = False
    has_eof = False
    cur_x: float | None = None
    cur_y: float | None = None
    cur_d: str | None = None
    xs: list[float] = []
    ys: list[float] = []
    coord_out_of_range = False

    # Tokenize by '*' outside '%' parameter blocks
    stripped = re.sub(r"%[^%]*%", "", text)
    for raw_cmd in stripped.split("*"):
        cmd = raw_cmd.strip()
        if not cmd or cmd.startswith("G04"):
            continue
        if cmd == "M02":
            has_eof = True
            break
        if cmd == "G36":
            if in_region:
                errors.append("Nested G36* region start without closing G37*")
            in_region = True
            region_count += 1
            continue
        if cmd == "G37":
            if not in_region:
                errors.append("Unmatched G37* region end without G36*")
            in_region = False
            continue
        m = _GERBER_OP_RE.match(cmd + "*")
        if m and (m.group(1) is not None or m.group(2) is not None or m.group(3) is not None) and unit is not None and fmt_str is not None:
            x_tok, y_tok, d_code = m.group(1), m.group(2), m.group(3)
            if d_code is not None:
                cur_d = d_code
            elif cur_d is not None:
                d_code = cur_d
            prev_x, prev_y = cur_x, cur_y
            try:
                if x_tok is not None:
                    vx = _decode_gerber_coord(x_tok, x_int, x_dec, zero_sup, unit)
                    cur_x = (cur_x + vx) if (coord_mode == "I" and cur_x is not None) else vx
                if y_tok is not None:
                    vy = _decode_gerber_coord(y_tok, y_int, y_dec, zero_sup, unit)
                    cur_y = (cur_y + vy) if (coord_mode == "I" and cur_y is not None) else vy
            except ValueError as exc:
                errors.append(str(exc))
                continue
            if d_code == "1":
                draw_ops += 1
            elif d_code == "2":
                move_ops += 1
            elif d_code == "3":
                flash_ops += 1
            if cur_x is not None and cur_y is not None and d_code in {"1", "2", "3"}:
                if abs(cur_x) > MAX_COORD_MM or abs(cur_y) > MAX_COORD_MM:
                    coord_out_of_range = True
                elif d_code == "1":
                    if prev_x is not None and prev_y is not None:
                        xs.append(prev_x)
                        ys.append(prev_y)
                    xs.append(cur_x)
                    ys.append(cur_y)
                elif d_code == "3" or in_region:
                    xs.append(cur_x)
                    ys.append(cur_y)

    if in_region:
        errors.append("Unclosed G36* region (missing G37*)")
    if not has_eof:
        errors.append("Missing RS-274X end-of-file command (M02*) — file may be truncated")
    if coord_out_of_range:
        errors.append(f"Gerber coordinates exceed sanity bound (+/- {MAX_COORD_MM} mm)")
    if (draw_ops > 0 or flash_ops > 0) and aperture_count == 0 and region_count == 0:
        errors.append("Gerber draws/flashes primitives without any %ADD aperture definitions")

    bbox_mm = None
    if xs and ys:
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        bbox_mm = {
            "min_x_mm": round(min_x, 4),
            "max_x_mm": round(max_x, 4),
            "min_y_mm": round(min_y, 4),
            "max_y_mm": round(max_y, 4),
            "width_mm": round(max_x - min_x, 4),
            "height_mm": round(max_y - min_y, 4),
        }

    return {
        "file": path.name,
        "layer_role": role,
        "layer_comment": layer_comment,
        "valid": len(errors) == 0,
        "errors": errors,
        "warnings": warnings,
        "units": unit,
        "format": fmt_str,
        "aperture_count": aperture_count,
        "has_eof": has_eof,
        "has_geometry": (draw_ops > 0 or flash_ops > 0),
        "draw_ops": draw_ops,
        "flash_ops": flash_ops,
        "move_ops": move_ops,
        "region_count": region_count,
        "bbox_mm": bbox_mm,
    }


def _pcb_side_usage(pcb_snapshot: dict | None) -> dict[str, bool]:
    """Determine which sides actually have copper/pads/SMD parts on the PCB."""
    if not pcb_snapshot:
        return {
            "has_top_copper": True, "has_bottom_copper": False,
            "has_top_smd": False, "has_bottom_smd": False,
        }
    has_top_cu = has_bot_cu = has_top_smd = has_bot_smd = False
    for comp in pcb_snapshot.get("components") or []:
        clayer = comp.get("layer")
        if clayer == 1:
            has_top_cu = True
        elif clayer == 2:
            has_bot_cu = True
        for pad in comp.get("pins") or []:
            pl = pad.get("layer")
            is_th = pad.get("hole") is not None or pl == 12
            if pl in {1, 12}:
                has_top_cu = True
                if not is_th:
                    has_top_smd = True
            if pl in {2, 12}:
                has_bot_cu = True
                if not is_th:
                    has_bot_smd = True
    for pad in pcb_snapshot.get("freePads") or []:
        pl = pad.get("layer")
        is_th = pad.get("hole") is not None or pl == 12
        if pl in {1, 12}:
            has_top_cu = True
            if not is_th:
                has_top_smd = True
        if pl in {2, 12}:
            has_bot_cu = True
            if not is_th:
                has_bot_smd = True
    for track in (*(pcb_snapshot.get("lines") or []), *(pcb_snapshot.get("arcs") or [])):
        if track.get("layer") == 1:
            has_top_cu = True
        elif track.get("layer") == 2:
            has_bot_cu = True
    if pcb_snapshot.get("vias"):
        has_top_cu = True
        has_bot_cu = True
    return {
        "has_top_copper": has_top_cu,
        "has_bottom_copper": has_bot_cu,
        "has_top_smd": has_top_smd,
        "has_bottom_smd": has_bot_smd,
    }


def validate_gerber_set(gerber_files: list[Path], pcb_snapshot: dict | None = None) -> dict:
    """Validate a complete set of Gerber files and cross-check layers & outline against PCB snapshot."""
    file_reports = [validate_gerber_file(p) for p in sorted(gerber_files)]
    errors: list[str] = []
    warnings: list[str] = []
    legitimate_empty_layers: list[str] = []

    if not file_reports:
        return {
            "passed": False,
            "file_count": 0,
            "units": None,
            "layers_found": [],
            "board_outline_bbox_mm": None,
            "legitimate_empty_layers": [],
            "errors": ["No Gerber files were found in the exported archive"],
            "warnings": [],
            "files": [],
        }

    for rep in file_reports:
        for err in rep["errors"]:
            errors.append(f"{rep['file']}: {err}")
        for warn in rep["warnings"]:
            warnings.append(f"{rep['file']}: {warn}")

    units = sorted({r["units"] for r in file_reports if r["units"]})
    if len(units) > 1:
        errors.append(f"Inconsistent Gerber units across layers: {units}")

    by_role: dict[str, list[dict]] = {}
    for rep in file_reports:
        by_role.setdefault(rep["layer_role"], []).append(rep)

    required_roles = ("top_copper", "bottom_copper", "top_mask", "bottom_mask", "board_outline")
    for role in required_roles:
        if role not in by_role:
            errors.append(f"Missing required core Gerber layer: {role}")

    usage = _pcb_side_usage(pcb_snapshot)

    # Check board outline geometry and dimensions
    outline_bbox: dict | None = None
    outline_reps = by_role.get("board_outline") or []
    if outline_reps:
        outline = outline_reps[0]
        if not outline["has_geometry"] or outline["bbox_mm"] is None:
            errors.append("Board outline Gerber layer is empty (no board outline geometry)")
        else:
            outline_bbox = outline["bbox_mm"]
            if outline_bbox["width_mm"] <= 0.1 or outline_bbox["height_mm"] <= 0.1:
                errors.append("Board outline Gerber has zero or degenerate width/height")
            elif outline_bbox["width_mm"] > MAX_BOARD_DIM_MM or outline_bbox["height_mm"] > MAX_BOARD_DIM_MM:
                errors.append(f"Board outline Gerber dimensions exceed {MAX_BOARD_DIM_MM} mm sanity bound")

    # Cross-check board outline against PCB snapshot outline if present
    if pcb_snapshot is not None:
        snap_outline = extract_outline_geometry(pcb_snapshot.get("outlines") or [])
        if snap_outline["bbox"] and outline_bbox:
            sb = snap_outline["bbox"]
            snap_w = float(sb["width_mm"])
            snap_h = float(sb["height_mm"])
            if abs(outline_bbox["width_mm"] - snap_w) > 1.0 or abs(outline_bbox["height_mm"] - snap_h) > 1.0:
                errors.append(
                    f"Gerber board outline size ({outline_bbox['width_mm']}x{outline_bbox['height_mm']} mm) "
                    f"does not match PCB outline ({snap_w}x{snap_h} mm)"
                )

    # Intelligent empty-layer classification (non-mechanical)
    for rep in file_reports:
        role = rep["layer_role"]
        if rep["has_geometry"]:
            continue
        if role == "board_outline":
            continue  # already handled as error above
        if role == "top_copper" and usage["has_top_copper"]:
            errors.append(f"{rep['file']}: top_copper Gerber is empty despite top copper features on PCB")
        elif role == "bottom_copper" and usage["has_bottom_copper"]:
            errors.append(f"{rep['file']}: bottom_copper Gerber is empty despite bottom copper features on PCB")
        elif role == "top_paste" and usage["has_top_smd"]:
            warnings.append(f"{rep['file']}: top_paste Gerber is empty despite top SMD pads")
        elif role == "bottom_paste" and usage["has_bottom_smd"]:
            warnings.append(f"{rep['file']}: bottom_paste Gerber is empty despite bottom SMD pads")
        else:
            legitimate_empty_layers.append(f"{rep['file']} ({role})")

    # Check copper layers are reasonably within outline bounds (if outline exists)
    if outline_bbox:
        margin = 50.0
        for role in ("top_copper", "bottom_copper", "inner_copper"):
            for rep in by_role.get(role) or []:
                bb = rep.get("bbox_mm")
                if not bb:
                    continue
                if (bb["min_x_mm"] < outline_bbox["min_x_mm"] - margin
                        or bb["max_x_mm"] > outline_bbox["max_x_mm"] + margin
                        or bb["min_y_mm"] < outline_bbox["min_y_mm"] - margin
                        or bb["max_y_mm"] > outline_bbox["max_y_mm"] + margin):
                    errors.append(f"{rep['file']}: copper geometry lies far outside board outline bounds")

    return {
        "passed": len(errors) == 0,
        "file_count": len(file_reports),
        "units": units[0] if len(units) == 1 else (units or None),
        "layers_found": sorted(by_role.keys()),
        "board_outline_bbox_mm": outline_bbox,
        "legitimate_empty_layers": legitimate_empty_layers,
        "errors": errors,
        "warnings": warnings,
        "files": file_reports,
    }


# ---------------------------------------------------------------------------
# 4. Independent Excellon Drill Validator
# ---------------------------------------------------------------------------

def _decode_excellon_coord(token: str, unit: str, zero_mode: str, int_digits: int, dec_digits: int) -> float:
    if "." in token:
        val = float(token)
    else:
        sign = -1.0 if token.startswith("-") else 1.0
        digits = token.lstrip("+-")
        if not digits.isdigit():
            raise ValueError(f"Invalid Excellon coordinate: {token}")
        if zero_mode == "TZ":
            total = int_digits + dec_digits
            if len(digits) < total:
                digits = digits.ljust(total, "0")
        val = sign * (int(digits) / (10 ** dec_digits))
    if not math.isfinite(val):
        raise ValueError(f"Non-finite Excellon coordinate: {token}")
    return val * 25.4 if unit == "inch" else val


def _is_excellon_file(path: Path) -> bool:
    if path.suffix.lower() in _DRILL_EXTENSIONS:
        return True
    if path.suffix.lower() == ".txt":
        try:
            head = path.read_bytes()[:512].decode("utf-8", errors="ignore")
        except OSError:
            return False
        return "M48" in head and ("METRIC" in head.upper() or "INCH" in head.upper())
    return False


def validate_excellon_file(path: Path, outline_bbox_mm: dict | None = None) -> dict:
    """Independently parse and validate an Excellon drill file."""
    errors: list[str] = []
    warnings: list[str] = []
    raw = path.read_bytes()
    low_name = path.name.lower()
    is_via_subset = "via" in low_name

    if not raw or b"\x00" in raw:
        return {
            "file": path.name, "plating": "unknown", "is_via_subset": is_via_subset,
            "valid": False, "units": None, "tools_mm": {}, "hole_count": 0,
            "has_eof": False, "errors": ["Drill file is empty or contains binary NUL bytes"], "warnings": [],
        }

    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("latin-1")

    plating = "unknown"
    if "npth" in low_name or "non_plated" in low_name or "non-plated" in low_name:
        plating = "NPTH"
    elif "pth" in low_name or "plated" in low_name:
        plating = "PTH"

    unit: str | None = None
    zero_mode = "LZ"
    int_digits = 4
    dec_digits = 5
    saw_m48 = False
    in_header = False
    saw_header_end = False
    has_eof = False
    tools_mm: dict[int, float] = {}
    active_tool: int | None = None
    cur_x: float | None = None
    cur_y: float | None = None
    hits: list[tuple[float, float, int]] = []
    out_of_outline_hits = 0

    for line_no, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith(";"):
            upper = line.upper()
            if "TYPE=NON_PLATED" in upper or "NPTH" in upper:
                plating = "NPTH"
            elif "TYPE=PLATED" in upper or "PTH" in upper:
                if plating != "NPTH":
                    plating = "PTH"
            continue

        upper = line.upper()
        if upper == "M48":
            saw_m48 = True
            in_header = True
            continue
        if upper in {"%", "M95"}:
            in_header = False
            saw_header_end = True
            continue
        if upper in {"M30", "M00"}:
            has_eof = True
            break

        fmt_m = _EXCELLON_FMT_RE.match(line)
        if fmt_m:
            unit = "mm" if fmt_m.group(1).upper() == "METRIC" else "inch"
            if fmt_m.group(2):
                zero_mode = fmt_m.group(2).upper()
            if fmt_m.group(3) and "." in fmt_m.group(3):
                left, right = fmt_m.group(3).split(".", 1)
                int_digits = max(1, len(left))
                dec_digits = max(1, len(right))
            elif unit == "inch":
                int_digits, dec_digits = 2, 4
            else:
                int_digits, dec_digits = 3, 3
            continue

        if upper in {"FMAT,2", "ICI,OFF", "G05", "G90", "G91", "M71", "M72"}:
            if upper == "M71":
                unit = "mm"
            elif upper == "M72":
                unit = "inch"
            continue

        tdef = _EXCELLON_TOOL_DEF_RE.match(line)
        if tdef:
            tnum = int(tdef.group(1))
            diam = float(tdef.group(2))
            diam_mm = diam * 25.4 if unit == "inch" else diam
            if not math.isfinite(diam_mm) or diam_mm <= 0 or diam_mm > 100.0:
                errors.append(f"Line {line_no}: invalid drill diameter {diam_mm} mm for T{tnum:02d}")
            else:
                tools_mm[tnum] = round(diam_mm, 5)
            continue

        tsel = _EXCELLON_TOOL_SEL_RE.match(line)
        if tsel:
            tnum = int(tsel.group(1))
            if tnum == 0:
                active_tool = None
                continue
            if tnum not in tools_mm:
                errors.append(f"Line {line_no}: selected undefined drill tool T{tnum:02d}")
            else:
                active_tool = tnum
            continue

        if not in_header and ("X" in upper or "Y" in upper):
            cm = _EXCELLON_COORD_RE.match(line)
            if not cm:
                errors.append(f"Line {line_no}: malformed Excellon coordinate '{line}'")
                continue
            if unit is None:
                errors.append(f"Line {line_no}: drill coordinate before METRIC/INCH unit declaration")
                continue
            if active_tool is None:
                errors.append(f"Line {line_no}: drill hit without active tool selection")
                continue
            try:
                if cm.group(1) is not None:
                    cur_x = _decode_excellon_coord(cm.group(1), unit, zero_mode, int_digits, dec_digits)
                if cm.group(2) is not None:
                    cur_y = _decode_excellon_coord(cm.group(2), unit, zero_mode, int_digits, dec_digits)
            except ValueError as exc:
                errors.append(f"Line {line_no}: {exc}")
                continue
            if cur_x is None or cur_y is None:
                errors.append(f"Line {line_no}: incomplete X/Y drill coordinate")
                continue
            if abs(cur_x) > MAX_COORD_MM or abs(cur_y) > MAX_COORD_MM:
                errors.append(f"Line {line_no}: drill coordinate ({cur_x}, {cur_y}) mm out of sanity bounds")
                continue
            hits.append((round(cur_x, 4), round(cur_y, 4), active_tool))
            if outline_bbox_mm is not None:
                tol = 1.0
                if (cur_x < outline_bbox_mm["min_x_mm"] - tol or cur_x > outline_bbox_mm["max_x_mm"] + tol
                        or cur_y < outline_bbox_mm["min_y_mm"] - tol or cur_y > outline_bbox_mm["max_y_mm"] + tol):
                    out_of_outline_hits += 1

    if not saw_m48:
        warnings.append("Missing M48 Excellon header start marker")
    if saw_m48 and not saw_header_end:
        errors.append("Unclosed M48 header (missing % / M95)")
    if unit is None:
        errors.append("Missing Excellon unit declaration (METRIC or INCH)")
    if not tools_mm:
        errors.append("No drill tool definitions (T01C...) found")
    if not has_eof:
        errors.append("Missing Excellon end-of-program command (M30) — file may be truncated")
    if out_of_outline_hits > 0:
        errors.append(f"{out_of_outline_hits} drill hit(s) lie outside the board outline bounds")

    return {
        "file": path.name,
        "plating": plating,
        "is_via_subset": is_via_subset,
        "valid": len(errors) == 0,
        "units": unit,
        "tools_mm": {f"T{k:02d}": v for k, v in sorted(tools_mm.items())},
        "hole_count": len(hits),
        "has_eof": has_eof,
        "errors": errors,
        "warnings": warnings,
    }


def _expected_pcb_holes(pcb_snapshot: dict | None) -> dict[str, int]:
    if not pcb_snapshot:
        return {"vias": 0, "through_pads": 0, "total_holes": 0}
    vias = sum(1 for v in (pcb_snapshot.get("vias") or []) if float(v.get("holeDiameter") or 0) > 0)
    th_pads = 0
    for comp in pcb_snapshot.get("components") or []:
        for pad in comp.get("pins") or []:
            if pad.get("hole"):
                th_pads += 1
    for pad in pcb_snapshot.get("freePads") or []:
        if pad.get("hole"):
            th_pads += 1
    return {"vias": vias, "through_pads": th_pads, "total_holes": vias + th_pads}


def validate_drill_set(
    drill_files: list[Path],
    pcb_snapshot: dict | None = None,
    outline_bbox_mm: dict | None = None,
) -> dict:
    """Validate all Excellon drill files and cross-check PTH/NPTH hole presence against PCB snapshot."""
    reports = [validate_excellon_file(p, outline_bbox_mm=outline_bbox_mm) for p in sorted(drill_files)]
    errors: list[str] = []
    warnings: list[str] = []

    for rep in reports:
        for err in rep["errors"]:
            errors.append(f"{rep['file']}: {err}")
        for warn in rep["warnings"]:
            warnings.append(f"{rep['file']}: {warn}")

    # JLCEDA Pro emits both Drill_PTH_Through.DRL (all PTH) and Drill_PTH_Through_Via.DRL (via subset).
    # Avoid double-counting when both are present.
    has_primary_pth = any(r["plating"] == "PTH" and not r["is_via_subset"] for r in reports)
    pth_holes = sum(
        r["hole_count"] for r in reports
        if r["plating"] == "PTH" and (not r["is_via_subset"] or not has_primary_pth)
    )
    npth_holes = sum(r["hole_count"] for r in reports if r["plating"] == "NPTH")
    unknown_holes = sum(r["hole_count"] for r in reports if r["plating"] == "unknown")
    total_exported_holes = pth_holes + npth_holes + unknown_holes

    expected = _expected_pcb_holes(pcb_snapshot)
    note = None
    if pcb_snapshot is not None:
        if expected["vias"] > 0 and pth_holes < expected["vias"]:
            errors.append(
                f"PCB has {expected['vias']} via(s), but plated (PTH) drill files only contain {pth_holes} hole(s)"
            )
        if expected["total_holes"] > 0 and total_exported_holes < expected["total_holes"]:
            errors.append(
                f"PCB has {expected['total_holes']} through-hole(s) (vias + through pads), "
                f"but drill files only contain {total_exported_holes} hole(s)"
            )
        if expected["total_holes"] == 0 and len(reports) == 0:
            note = "no_drills_expected_pure_smd"

    return {
        "passed": len(errors) == 0,
        "file_count": len(reports),
        "pth_hole_count": pth_holes,
        "npth_hole_count": npth_holes,
        "total_hole_count": total_exported_holes,
        "expected_pcb_holes": expected,
        "note": note,
        "errors": errors,
        "warnings": warnings,
        "files": reports,
    }


# ---------------------------------------------------------------------------
# 5. Independent BOM Validator
# ---------------------------------------------------------------------------

def _find_col(header_lower: list[str], candidates: tuple[str, ...]) -> int | None:
    for cand in candidates:
        for idx, col in enumerate(header_lower):
            if col == cand:
                return idx
    for cand in candidates:
        for idx, col in enumerate(header_lower):
            if cand in col:
                return idx
    return None


def _split_designators(cell: str) -> list[str]:
    return [tok.strip() for tok in re.split(r"[,;\s]+", cell.strip()) if tok.strip()]


def validate_bom_file(path: Path, pcb_snapshot: dict | None = None) -> dict:
    """Independently parse BOM (UTF-16LE TSV or UTF-8 CSV/TSV) and cross-check against PCB."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        header, rows, encoding, delimiter = _parse_tabular(path.read_bytes(), path.name)
    except (ValueError, EdaError, OSError) as exc:
        return {
            "passed": False, "file": path.name, "encoding": None, "delimiter": None,
            "row_count": 0, "designator_count": 0, "designators": [],
            "dnp_designators": [], "missing_from_bom": [], "extra_in_bom": [],
            "errors": [str(exc)], "warnings": [],
        }

    h_low = [h.casefold() for h in header]
    idx_des = _find_col(h_low, ("designator", "reference", "ref", "位号"))
    idx_qty = _find_col(h_low, ("quantity", "qty", "数量"))
    idx_fp = _find_col(h_low, ("footprint", "package", "封装"))
    idx_val = _find_col(h_low, ("value", "comment", "device", "manufacturer part", "mpn", "器件", "值"))
    idx_mpn = _find_col(h_low, ("manufacturer part", "mpn", "part number", "supplier part"))
    idx_dnp = _find_col(h_low, ("dnp", "do not populate", "add into bom", "bom"))

    if idx_des is None:
        errors.append("BOM header is missing required Designator/Reference column")
        return {
            "passed": False, "file": path.name, "encoding": encoding,
            "delimiter": "tab" if delimiter == "\t" else "comma",
            "row_count": len(rows), "designator_count": 0, "designators": [],
            "dnp_designators": [], "missing_from_bom": [], "extra_in_bom": [],
            "errors": errors, "warnings": warnings,
        }

    bom_designators: list[str] = []
    dnp_in_file: list[str] = []
    seen: set[str] = set()
    duplicates: list[str] = []
    missing_fields: list[dict] = []

    for row_idx, row in enumerate(rows, 2):
        if not any(cell.strip() for cell in row):
            continue
        if len(row) <= idx_des:
            errors.append(f"Row {row_idx}: truncated row missing Designator column")
            continue
        des_list = _split_designators(row[idx_des])
        if not des_list:
            errors.append(f"Row {row_idx}: empty Designator cell")
            continue

        is_dnp_row = False
        if idx_dnp is not None and idx_dnp < len(row):
            dnp_val = row[idx_dnp].strip().lower()
            col_name = h_low[idx_dnp]
            if "add into bom" in col_name:
                is_dnp_row = dnp_val in {"no", "false", "0", "n"}
            else:
                is_dnp_row = dnp_val in {"yes", "true", "1", "dnp"}

        if idx_qty is not None and idx_qty < len(row):
            qty_raw = row[idx_qty].strip()
            try:
                qty_val = int(qty_raw)
                if qty_val != len(des_list):
                    errors.append(
                        f"Row {row_idx}: Quantity ({qty_val}) does not match designator count ({len(des_list)}) for {des_list}"
                    )
            except ValueError:
                errors.append(f"Row {row_idx}: non-integer Quantity '{qty_raw}'")

        fp_val = row[idx_fp].strip() if (idx_fp is not None and idx_fp < len(row)) else ""
        part_val = row[idx_val].strip() if (idx_val is not None and idx_val < len(row)) else ""
        mpn_val = row[idx_mpn].strip() if (idx_mpn is not None and idx_mpn < len(row)) else ""
        if not is_dnp_row:
            missing = []
            if idx_fp is not None and not fp_val:
                missing.append("Footprint")
            if not part_val and not mpn_val:
                missing.append("Value/Comment/Part")
            if missing:
                missing_fields.append({"row": row_idx, "designators": des_list, "missing": missing})
                errors.append(f"Row {row_idx} ({','.join(des_list)}): missing required BOM fields {missing}")

        for des in des_list:
            if des in seen:
                duplicates.append(des)
            seen.add(des)
            if is_dnp_row:
                dnp_in_file.append(des)
            else:
                bom_designators.append(des)

    if duplicates:
        errors.append(f"Duplicate designators found in BOM: {sorted(set(duplicates))}")

    missing_from_bom: list[str] = []
    extra_in_bom: list[str] = []
    dnp_present_in_bom: list[str] = []
    pcb_dnp_designators: list[str] = []

    if pcb_snapshot is not None:
        pcb_comps = pcb_snapshot.get("components") or []
        expected_populated = sorted({
            str(c.get("designator", "")).strip()
            for c in pcb_comps
            if c.get("addIntoBom", True) and str(c.get("designator", "")).strip()
        })
        pcb_dnp_designators = sorted({
            str(c.get("designator", "")).strip()
            for c in pcb_comps
            if not c.get("addIntoBom", True) and str(c.get("designator", "")).strip()
        })
        bom_set = set(bom_designators)
        pop_set = set(expected_populated)
        dnp_set = set(pcb_dnp_designators)
        missing_from_bom = sorted(pop_set - bom_set)
        dnp_present_in_bom = sorted(dnp_set & bom_set)
        extra_in_bom = sorted(bom_set - pop_set - dnp_set)

        if missing_from_bom:
            errors.append(f"Non-DNP PCB components missing from BOM: {missing_from_bom}")
        if dnp_present_in_bom:
            errors.append(f"DNP (Add into BOM=no) PCB components unexpectedly populated in BOM: {dnp_present_in_bom}")
        if extra_in_bom:
            errors.append(f"Extra BOM designators not found on PCB: {extra_in_bom}")
    elif not bom_designators and not dnp_in_file:
        errors.append("BOM contains zero component rows")

    return {
        "passed": len(errors) == 0,
        "file": path.name,
        "encoding": encoding,
        "delimiter": "tab" if delimiter == "\t" else "comma",
        "headers": header,
        "row_count": len(rows),
        "designator_count": len(bom_designators),
        "designators": sorted(bom_designators),
        "dnp_designators": sorted(set(dnp_in_file) | set(pcb_dnp_designators)),
        "missing_from_bom": missing_from_bom,
        "extra_in_bom": extra_in_bom,
        "dnp_present_in_bom": dnp_present_in_bom,
        "missing_fields": missing_fields,
        "errors": errors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 6. Independent Pick-and-Place (CPL) Validator
# ---------------------------------------------------------------------------

def _parse_coord_mm(raw: str, default_unit: str = "mm") -> float:
    m = _COORD_VALUE_RE.match(raw)
    if not m:
        raise ValueError(f"Unparseable coordinate '{raw}'")
    val = float(m.group(1))
    if not math.isfinite(val):
        raise ValueError(f"Non-finite coordinate '{raw}'")
    unit = (m.group(2) or default_unit).lower()
    if unit == "mil":
        return val * 0.0254
    if unit in {"in", "inch"}:
        return val * 25.4
    return val


def _normalize_cpl_side(raw: str) -> str | None:
    val = raw.strip().lower()
    if val in {"t", "top", "toplayer", "top layer", "f.cu", "front", "1"}:
        return "top"
    if val in {"b", "bottom", "bottomlayer", "bottom layer", "b.cu", "back", "2"}:
        return "bottom"
    return None


def validate_cpl_file(
    path: Path,
    pcb_snapshot: dict | None = None,
    outline_bbox_mm: dict | None = None,
) -> dict:
    """Independently parse Pick-and-Place (CPL) file and cross-check coordinates, layer, and rotation."""
    errors: list[str] = []
    warnings: list[str] = []
    try:
        header, rows, encoding, delimiter = _parse_tabular(path.read_bytes(), path.name)
    except (ValueError, EdaError, OSError) as exc:
        return {
            "passed": False, "file": path.name, "encoding": None, "delimiter": None,
            "row_count": 0, "designators": [], "missing_from_cpl": [], "extra_in_cpl": [],
            "dnp_components_in_cpl": [], "errors": [str(exc)], "warnings": [],
        }

    h_low = [h.casefold() for h in header]
    idx_des = _find_col(h_low, ("designator", "ref", "reference", "位号"))
    idx_mid_x = _find_col(h_low, ("mid x", "posx", "pos x", "center-x", "x"))
    idx_mid_y = _find_col(h_low, ("mid y", "posy", "pos y", "center-y", "y"))
    idx_ref_x = _find_col(h_low, ("ref x",))
    idx_ref_y = _find_col(h_low, ("ref y",))
    idx_layer = _find_col(h_low, ("layer", "side", "tb", "板面"))
    idx_rot = _find_col(h_low, ("rotation", "rot", "angle", "旋转"))

    missing_cols = [
        name for name, idx in (
            ("Designator", idx_des), ("X", idx_mid_x), ("Y", idx_mid_y),
            ("Layer/Side", idx_layer), ("Rotation", idx_rot),
        ) if idx is None
    ]
    if missing_cols:
        errors.append(f"CPL header is missing required columns: {missing_cols}")
        return {
            "passed": False, "file": path.name, "encoding": encoding,
            "delimiter": "tab" if delimiter == "\t" else "comma",
            "row_count": len(rows), "designators": [], "missing_from_cpl": [], "extra_in_cpl": [],
            "dnp_components_in_cpl": [], "errors": errors, "warnings": warnings,
        }

    assert idx_des is not None and idx_mid_x is not None and idx_mid_y is not None
    assert idx_layer is not None and idx_rot is not None

    # Use PCB outline bbox fallback if Gerber outline bbox wasn't supplied
    effective_bbox = outline_bbox_mm
    closed_polygons: list[list[tuple[float, float]]] = []
    outline_segments: list[tuple[tuple[float, float], tuple[float, float]]] = []
    if pcb_snapshot is not None:
        geom = extract_outline_geometry(pcb_snapshot.get("outlines") or [])
        closed_polygons = geom["closed_polygons"]
        outline_segments = geom["segments"]
        if effective_bbox is None and geom["bbox"]:
            effective_bbox = {
                "min_x_mm": float(geom["bbox"]["min_x_mm"]),
                "max_x_mm": float(geom["bbox"]["max_x_mm"]),
                "min_y_mm": float(geom["bbox"]["min_y_mm"]),
                "max_y_mm": float(geom["bbox"]["max_y_mm"]),
            }

    entries: dict[str, dict] = {}
    duplicates: list[str] = []

    for row_idx, row in enumerate(rows, 2):
        if not any(cell.strip() for cell in row):
            continue
        if max(idx_des, idx_mid_x, idx_mid_y, idx_layer, idx_rot) >= len(row):
            errors.append(f"Row {row_idx}: truncated CPL row")
            continue
        des = row[idx_des].strip()
        if not des:
            errors.append(f"Row {row_idx}: empty Designator")
            continue
        if des in entries:
            duplicates.append(des)
        try:
            mx = _parse_coord_mm(row[idx_mid_x])
            my = _parse_coord_mm(row[idx_mid_y])
        except ValueError as exc:
            errors.append(f"Row {row_idx} ({des}): {exc}")
            continue
        rx, ry = mx, my
        if idx_ref_x is not None and idx_ref_y is not None and max(idx_ref_x, idx_ref_y) < len(row):
            if row[idx_ref_x].strip() and row[idx_ref_y].strip():
                try:
                    rx = _parse_coord_mm(row[idx_ref_x])
                    ry = _parse_coord_mm(row[idx_ref_y])
                except ValueError as exc:
                    errors.append(f"Row {row_idx} ({des}): Ref coordinate error: {exc}")
                    continue

        side = _normalize_cpl_side(row[idx_layer])
        if side is None:
            errors.append(f"Row {row_idx} ({des}): invalid Layer/Side '{row[idx_layer]}'")
            continue
        try:
            rot = normalize_pcb_angle(float(row[idx_rot].strip()))
        except (ValueError, EdaError):
            errors.append(f"Row {row_idx} ({des}): invalid Rotation '{row[idx_rot]}'")
            continue

        if abs(mx) > MAX_COORD_MM or abs(my) > MAX_COORD_MM:
            errors.append(f"Row {row_idx} ({des}): CPL coordinates ({mx}, {my}) mm out of sanity bounds")
            continue

        if effective_bbox is not None:
            tol = 1.0
            if (mx < effective_bbox["min_x_mm"] - tol or mx > effective_bbox["max_x_mm"] + tol
                    or my < effective_bbox["min_y_mm"] - tol or my > effective_bbox["max_y_mm"] + tol):
                errors.append(
                    f"Row {row_idx} ({des}): CPL coordinate ({mx:.3f}, {my:.3f}) mm lies outside board outline bounds"
                )
        if closed_polygons:
            mx_mil = mx / 0.0254
            my_mil = my / 0.0254
            inside = point_in_closed_polygons(mx_mil, my_mil, closed_polygons, outline_segments)
            if inside is False:
                errors.append(
                    f"Row {row_idx} ({des}): CPL coordinate ({mx:.3f}, {my:.3f}) mm lies outside closed board outline polygon"
                )

        entries[des] = {
            "designator": des, "mid_x_mm": round(mx, 4), "mid_y_mm": round(my, 4),
            "ref_x_mm": round(rx, 4), "ref_y_mm": round(ry, 4),
            "side": side, "rotation": rot,
        }

    if duplicates:
        errors.append(f"Duplicate designators found in CPL: {sorted(set(duplicates))}")

    missing_from_cpl: list[str] = []
    extra_in_cpl: list[str] = []
    dnp_components_in_cpl: list[str] = []

    if pcb_snapshot is not None:
        pcb_by_des: dict[str, dict] = {}
        for comp in pcb_snapshot.get("components") or []:
            des = str(comp.get("designator", "")).strip()
            if des:
                pcb_by_des[des] = comp

        for des, comp in sorted(pcb_by_des.items()):
            is_populated = bool(comp.get("addIntoBom", True))
            cpl_item = entries.get(des)
            if cpl_item is None:
                if is_populated:
                    missing_from_cpl.append(des)
                continue
            if not is_populated:
                dnp_components_in_cpl.append(des)
                warnings.append(f"{des}: marked DNP (Add into BOM=no) but included in native CPL output")

            expected_side = "top" if int(comp.get("layer", 1)) == 1 else "bottom" if int(comp.get("layer", 1)) == 2 else None
            if expected_side and cpl_item["side"] != expected_side:
                errors.append(f"{des}: CPL side '{cpl_item['side']}' does not match PCB layer '{expected_side}'")

            expected_rot = normalize_pcb_angle(comp.get("rotation", 0))
            rot_diff = abs((cpl_item["rotation"] - expected_rot + 180.0) % 360.0 - 180.0)
            if rot_diff > 0.5:
                errors.append(f"{des}: CPL rotation {cpl_item['rotation']} deg does not match PCB rotation {expected_rot} deg")

            pcb_x_mm = float(mil_to_mm_decimal(comp["x"]))
            pcb_y_mm = float(mil_to_mm_decimal(comp["y"]))
            if abs(cpl_item["ref_x_mm"] - pcb_x_mm) > 0.5 or abs(cpl_item["ref_y_mm"] - pcb_y_mm) > 0.5:
                errors.append(
                    f"{des}: CPL reference coordinate ({cpl_item['ref_x_mm']}, {cpl_item['ref_y_mm']}) mm "
                    f"does not match PCB component pose ({pcb_x_mm:.3f}, {pcb_y_mm:.3f}) mm"
                )

        extra_in_cpl = sorted(set(entries) - set(pcb_by_des))
        if missing_from_cpl:
            errors.append(f"Non-DNP PCB components missing from CPL: {missing_from_cpl}")
        if extra_in_cpl:
            errors.append(f"Extra CPL designators not found on PCB: {extra_in_cpl}")
    elif not entries:
        errors.append("CPL contains zero component rows")

    return {
        "passed": len(errors) == 0,
        "file": path.name,
        "encoding": encoding,
        "delimiter": "tab" if delimiter == "\t" else "comma",
        "headers": header,
        "row_count": len(entries),
        "designators": sorted(entries),
        "missing_from_cpl": missing_from_cpl,
        "extra_in_cpl": extra_in_cpl,
        "dnp_components_in_cpl": sorted(dnp_components_in_cpl),
        "errors": errors,
        "warnings": warnings,
    }


# ---------------------------------------------------------------------------
# 7. End-to-End Orchestrator: 5-Gate Fabrication Package Builder
# ---------------------------------------------------------------------------

async def build_fabrication_package(
    sessions: Any,
    changes: Any,
    binding_id: str,
    *,
    output_dir: str | None = None,
    package_name: str | None = None,
    include_step: bool = False,
    allow_diagnostic_on_check_failure: bool = False,
    schematic_netlist: dict | None = None,
) -> dict:
    """Execute the 5-gate EasyEDA fabrication package build and independent verification loop."""
    settings: Settings = sessions.settings
    guard("build_fabrication_package", mode=settings.mode)
    target: Target = sessions.target(binding_id)

    # Gate 1: Target, fence, sandbox, saved revision & unsaved dirty check
    if target.transport == "gateway":
        raise EdaError(
            "UNSUPPORTED_CAPABILITY",
            "Gateway compatibility track currently allows read-only diagnosis and review only; "
            "fabrication package export requires a certified native 4.1.128 local PCB target",
        )
    if target.transport != "native":
        raise EdaError("UNSUPPORTED_CAPABILITY", "Fabrication export requires a live native 4.1.128 PCB target")
    if target.document_kind != "PCB":
        raise EdaError("TARGET_MISMATCH", "Fabrication package requires a bound PCB document")
    if not target.local_path:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Fabrication export requires a workspace-local folder project")
    if changes is not None:
        changes._fence(target)

    project_root = project_path(target.local_path, settings)
    if hashlib.sha256(str(project_root).encode("utf-8")).hexdigest() != target.project_id:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Local project/path identity could not be certified")

    base_out = resolve_artifact_base_dir(settings, project_root, output_dir)
    if package_name is not None:
        package_name = _validate_package_name(package_name)

    before_entries, before_disk_rev = manifest(project_root, settings)
    preflight = await sessions.native.fabrication_preflight(target)
    if include_step and preflight["methods"].get("step") != "function":
        raise EdaError("UNSUPPORTED_CAPABILITY", "Native 3D STEP export (get3DFile) is unavailable on this host")

    # Capture fresh live PCB snapshot + schematic parity + native PCB DRC
    read_params = {"schematic_netlist": schematic_netlist} if schematic_netlist is not None else {}
    pcb_doc = await sessions.read(binding_id, "inspect_document", read_params)
    pcb_snapshot = pcb_doc.get("snapshot")
    if not isinstance(pcb_snapshot, dict):
        raise EdaError("CHECK_ERROR", "Live PCB snapshot is unavailable")
    live_pcb_rev = pcb_doc["revision"]

    # Detect unsaved in-memory PCB edits against saved .epcb2 on disk
    disk_sync_info = verify_pcb_disk_synced(project_root, settings, target, pcb_snapshot)

    # Native PCB DRC check (fail-closed)
    try:
        drc_report = await sessions.read(binding_id, "check_design")
    except EdaError as exc:
        if exc.code in {"SOURCE_CHANGED", "TARGET_MISMATCH", "OUTCOME_UNKNOWN"}:
            raise
        drc_report = {"status": "unavailable" if exc.code == "UNSUPPORTED_CAPABILITY" else "check_error", "complete": False}

    parity_report = pcb_doc.get("schematic_parity") or {"status": "unavailable"}
    has_associated_schematic = bool((pcb_snapshot.get("board") or {}).get("schematicUuid"))
    if not has_associated_schematic:
        parity_report = {"status": "not_applicable", "reason": "Standalone PCB has no associated schematic"}

    # Evaluate native check blockers
    blocking_reasons: list[str] = []
    drc_status = drc_report.get("status")
    if drc_status != "passed" or drc_report.get("complete") is not True:
        blocking_reasons.append(
            f"Native PCB DRC did not pass cleanly (status={drc_status}, complete={drc_report.get('complete')}, "
            f"total_count={drc_report.get('total_count')})"
        )
    if has_associated_schematic:
        if parity_report.get("status") != "matched":
            blocking_reasons.append(
                f"Schematic-to-PCB netlist parity did not match (status={parity_report.get('status')})"
            )

    # Verify source did not drift during checks
    mid_entries, mid_disk_rev = manifest(project_root, settings)
    if mid_entries != before_entries or mid_disk_rev != before_disk_rev:
        raise EdaError("SOURCE_CHANGED", "Source project changed on disk during pre-export checks")

    if blocking_reasons and not allow_diagnostic_on_check_failure:
        return {
            "ok": True,
            "status": "blocked",
            "package_status": "blocked",
            "fabrication_ready": False,
            "effect": "artifact_write",
            "source_unchanged": True,
            "source_disk_revision": before_disk_rev,
            "live_pcb_revision": live_pcb_rev,
            "disk_sync": disk_sync_info,
            "package_dir": None,
            "manifest_path": None,
            "blocking_reasons": blocking_reasons,
            "checks": {
                "pcb_drc": {
                    "status": drc_status,
                    "complete": drc_report.get("complete", False),
                    "total_count": drc_report.get("total_count"),
                    "failed_items": drc_report.get("failed_items"),
                    "findings": (drc_report.get("findings") or [])[:20],
                },
                "schematic_parity": parity_report,
            },
            "disclaimer": FABRICATION_DISCLAIMER,
        }

    # Gate 2 & 3: Export to private staging directory, safe-extract, independently validate
    base_out.mkdir(parents=True, exist_ok=True)
    resolved_base_out = base_out.resolve(strict=True)
    if resolved_base_out == project_root.resolve(strict=True) or _is_relative_to(resolved_base_out, project_root.resolve(strict=True)):
        raise EdaError("PATH_ESCAPE", "Fabrication artifacts must never be written inside the source project directory")

    board_stem = _sanitize_stem((pcb_snapshot.get("pcb") or {}).get("name"), "Board")
    staging_dir = resolved_base_out / f".staging-easyeda-fab-{uuid.uuid4().hex[:12]}"
    staging_dir.mkdir(parents=False, exist_ok=False)
    published = False
    try:
        archives_dir = staging_dir / "archives"
        gerber_dir = staging_dir / "gerber"
        assembly_dir = staging_dir / "assembly"
        checks_dir = staging_dir / "checks"
        for sub in (archives_dir, gerber_dir, assembly_dir, checks_dir):
            sub.mkdir()

        raw_zip_path = archives_dir / "gerber_raw.zip"
        bom_path = assembly_dir / "bom.csv"
        cpl_path = assembly_dir / "cpl.csv"
        step_path: Path | None = None
        if include_step:
            step_dir = staging_dir / "3d"
            step_dir.mkdir()
            step_path = step_dir / "board.step"

        export_meta = await sessions.native.export_fabrication_files(
            target,
            gerber_path=raw_zip_path,
            bom_path=bom_path,
            cpl_path=cpl_path,
            step_path=step_path,
            board_stem=board_stem,
        )

        # Verify source project disk hashes IMMEDIATELY after export (zero mutation invariant)
        after_entries, after_disk_rev = manifest(project_root, settings)
        if after_entries != before_entries or after_disk_rev != before_disk_rev:
            raise EdaError("SOURCE_CHANGED", "Source project changed on disk during fabrication export")

        for expected_file, label in ((raw_zip_path, "Gerber ZIP"), (bom_path, "BOM"), (cpl_path, "CPL")):
            if not expected_file.is_file() or expected_file.stat().st_size == 0:
                raise EdaError("CHECK_ERROR", f"Native export did not produce a non-empty {label} file")
        if step_path is not None and (not step_path.is_file() or step_path.stat().st_size == 0):
            raise EdaError("CHECK_ERROR", "Native export did not produce a non-empty 3D STEP file")

        # Safe ZIP extraction with Zip-Slip & Zip-Bomb guards
        extracted_files = safe_extract_zip(raw_zip_path, gerber_dir)

        gerber_files: list[Path] = []
        drill_files: list[Path] = []
        other_archive_files: list[str] = []
        for path in extracted_files:
            ext = path.suffix.lower()
            if _is_excellon_file(path):
                drill_files.append(path)
            elif ext in _GERBER_EXTENSIONS or _INNER_COPPER_EXT_RE.match(ext):
                gerber_files.append(path)
            else:
                other_archive_files.append(path.relative_to(gerber_dir).as_posix())

        # Independent Python validations
        gerber_val = validate_gerber_set(gerber_files, pcb_snapshot=pcb_snapshot)
        outline_bbox_mm = gerber_val.get("board_outline_bbox_mm")
        drill_val = validate_drill_set(drill_files, pcb_snapshot=pcb_snapshot, outline_bbox_mm=outline_bbox_mm)
        bom_val = validate_bom_file(bom_path, pcb_snapshot=pcb_snapshot)
        cpl_val = validate_cpl_file(cpl_path, pcb_snapshot=pcb_snapshot, outline_bbox_mm=outline_bbox_mm)

        validation_errors: list[str] = []
        if not gerber_val["passed"]:
            validation_errors.extend(f"gerber: {e}" for e in gerber_val["errors"])
        if not drill_val["passed"]:
            validation_errors.extend(f"drill: {e}" for e in drill_val["errors"])
        if not bom_val["passed"]:
            validation_errors.extend(f"bom: {e}" for e in bom_val["errors"])
        if not cpl_val["passed"]:
            validation_errors.extend(f"cpl: {e}" for e in cpl_val["errors"])

        all_blockers = [*blocking_reasons, *validation_errors]
        if all_blockers and not allow_diagnostic_on_check_failure:
            return {
                "ok": True,
                "status": "blocked",
                "package_status": "blocked",
                "fabrication_ready": False,
                "effect": "artifact_write",
                "source_unchanged": True,
                "source_disk_revision": before_disk_rev,
                "live_pcb_revision": live_pcb_rev,
                "disk_sync": disk_sync_info,
                "package_dir": None,
                "manifest_path": None,
                "blocking_reasons": all_blockers,
                "checks": {
                    "pcb_drc": {
                        "status": drc_status,
                        "complete": drc_report.get("complete", False),
                        "total_count": drc_report.get("total_count"),
                    },
                    "schematic_parity": parity_report,
                },
                "validation": {
                    "overall_passed": False,
                    "gerber": {"passed": gerber_val["passed"], "errors": gerber_val["errors"], "file_count": gerber_val["file_count"]},
                    "drill": {"passed": drill_val["passed"], "errors": drill_val["errors"], "file_count": drill_val["file_count"]},
                    "bom": {"passed": bom_val["passed"], "errors": bom_val["errors"], "designator_count": bom_val["designator_count"]},
                    "cpl": {"passed": cpl_val["passed"], "errors": cpl_val["errors"], "row_count": cpl_val["row_count"]},
                },
                "disclaimer": FABRICATION_DISCLAIMER,
            }

        is_verified = len(all_blockers) == 0
        pkg_status = "verified" if is_verified else "diagnostic_only"

        # Write structured check & validation reports into staging/checks/
        (checks_dir / "pcb_drc.json").write_text(
            json.dumps(drc_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        (checks_dir / "schematic_parity.json").write_text(
            json.dumps(parity_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        validation_report = {
            "overall_passed": len(validation_errors) == 0,
            "other_archive_files": other_archive_files,
            "gerber": gerber_val,
            "drill": drill_val,
            "bom": bom_val,
            "cpl": cpl_val,
        }
        (checks_dir / "independent_validation.json").write_text(
            json.dumps(validation_report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )

        # Gate 4: Compute per-file SHA-256 manifest
        file_inventory: dict[str, dict[str, Any]] = {}
        for item in sorted(staging_dir.rglob("*")):
            if item.is_file():
                rel = item.relative_to(staging_dir).as_posix()
                file_inventory[rel] = {
                    "bytes": item.stat().st_size,
                    "sha256": _sha256_file(item),
                }

        # Final source-unchanged check right before writing manifest and atomic publish
        final_entries, final_disk_rev = manifest(project_root, settings)
        if final_entries != before_entries or final_disk_rev != before_disk_rev:
            raise EdaError("SOURCE_CHANGED", "Source project changed on disk before atomic fabrication publish")

        manifest_doc = {
            "schema_version": 1,
            "package_status": pkg_status,
            "fabrication_ready": is_verified,
            "disclaimer": FABRICATION_DISCLAIMER,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "tool": {
                "name": "eda-agent-hub-easyeda",
                "version": __version__,
                "client_product": "JLCEDA Pro",
                "client_build": preflight.get("client_build", NATIVE_BUILD_VERSION),
            },
            "source": {
                "target": target.model_dump(),
                "project_path": str(project_root),
                "disk_revision_before": before_disk_rev,
                "disk_revision_after": final_disk_rev,
                "source_unchanged": True,
                "live_pcb_revision": live_pcb_rev,
                "disk_sync": disk_sync_info,
                "project_file_count": len(before_entries),
                "project_files": {entry["path"]: entry["sha256"] for entry in before_entries},
            },
            "checks": {
                "pcb_drc": {
                    "status": drc_status,
                    "complete": drc_report.get("complete", False),
                    "total_count": drc_report.get("total_count"),
                    "failed_items": drc_report.get("failed_items"),
                    "report_file": "checks/pcb_drc.json",
                },
                "schematic_parity": {
                    "status": parity_report.get("status"),
                    "report_file": "checks/schematic_parity.json",
                },
            },
            "exports": {
                "gerber_and_drill": {
                    "api": "eda.pcb_ManufactureData.getGerberFile",
                    "units": "mm",
                    "format": "4:5",
                    "raw_archive": "archives/gerber_raw.zip",
                    "meta": export_meta.get("gerber"),
                },
                "bom": {
                    "api": "eda.pcb_ManufactureData.getBomFile",
                    "format": "utf16le_tsv_csv",
                    "file": "assembly/bom.csv",
                    "meta": export_meta.get("bom"),
                },
                "cpl": {
                    "api": "eda.pcb_ManufactureData.getPickAndPlaceFile",
                    "units": "mm",
                    "format": "utf16le_tsv_csv",
                    "file": "assembly/cpl.csv",
                    "meta": export_meta.get("cpl"),
                },
                "step_3d": (
                    {
                        "api": "eda.pcb_ManufactureData.get3DFile",
                        "file": "3d/board.step",
                        "meta": export_meta.get("step"),
                    }
                    if step_path is not None
                    else {"api": "eda.pcb_ManufactureData.get3DFile", "status": "not_requested"}
                ),
            },
            "validation": {
                "overall_passed": len(validation_errors) == 0,
                "report_file": "checks/independent_validation.json",
                "gerber": {
                    "passed": gerber_val["passed"],
                    "file_count": gerber_val["file_count"],
                    "units": gerber_val["units"],
                    "layers_found": gerber_val["layers_found"],
                    "board_outline_bbox_mm": gerber_val["board_outline_bbox_mm"],
                    "legitimate_empty_layers": gerber_val["legitimate_empty_layers"],
                    "error_count": len(gerber_val["errors"]),
                },
                "drill": {
                    "passed": drill_val["passed"],
                    "file_count": drill_val["file_count"],
                    "pth_hole_count": drill_val["pth_hole_count"],
                    "npth_hole_count": drill_val["npth_hole_count"],
                    "total_hole_count": drill_val["total_hole_count"],
                    "note": drill_val["note"],
                    "error_count": len(drill_val["errors"]),
                },
                "bom": {
                    "passed": bom_val["passed"],
                    "row_count": bom_val["row_count"],
                    "designator_count": bom_val["designator_count"],
                    "dnp_designators": bom_val["dnp_designators"],
                    "error_count": len(bom_val["errors"]),
                },
                "cpl": {
                    "passed": cpl_val["passed"],
                    "row_count": cpl_val["row_count"],
                    "dnp_components_in_cpl": cpl_val["dnp_components_in_cpl"],
                    "error_count": len(cpl_val["errors"]),
                },
            },
            "blocking_reasons": all_blockers,
            "files": file_inventory,
        }

        manifest_path_staging = staging_dir / "manifest.json"
        manifest_path_staging.write_text(
            json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        manifest_sha256 = _sha256_file(manifest_path_staging)

        # Strictly isolate diagnostic_only directory names from verified package names
        if package_name is not None:
            final_name = package_name if is_verified else f"{package_name}__diagnostic_only"
        else:
            prefix = "verified" if is_verified else "diagnostic"
            final_name = f"{prefix}-{board_stem}-{before_disk_rev[:12]}-{uuid.uuid4().hex[:8]}"

        final_dir = within(resolved_base_out / final_name, resolved_base_out, must_exist=False)
        resolved_proj = project_root.resolve(strict=True)
        if final_dir == resolved_proj or _is_relative_to(final_dir, resolved_proj) or _is_relative_to(resolved_proj, final_dir):
            raise EdaError("PATH_ESCAPE", "Fabrication destination overlaps source project directory")
        if final_dir.exists():
            raise EdaError("TARGET_MISMATCH", f"Destination fabrication directory already exists: {final_name}")

        # Atomic directory publish on same volume
        os.replace(staging_dir, final_dir)
        published = True

        return {
            "ok": True,
            "status": pkg_status,
            "package_status": pkg_status,
            "fabrication_ready": is_verified,
            "effect": "artifact_write",
            "source_unchanged": True,
            "source_disk_revision": final_disk_rev,
            "live_pcb_revision": live_pcb_rev,
            "package_dir": str(final_dir),
            "manifest_path": str(final_dir / "manifest.json"),
            "manifest_sha256": manifest_sha256,
            "file_count": len(file_inventory),
            "blocking_reasons": all_blockers,
            "checks": manifest_doc["checks"],
            "validation": manifest_doc["validation"],
            "disclaimer": FABRICATION_DISCLAIMER,
        }
    finally:
        if not published and staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
