"""Offline unit tests for EasyEDA fabrication package export, independent validators, security boundaries, and manifest."""
from __future__ import annotations

import asyncio
import hashlib
import json
from pathlib import Path
import shutil
import stat
from types import SimpleNamespace
import zipfile

import pytest
from easyeda_agent_mcp.fabrication import (
    FABRICATION_DISCLAIMER,
    build_fabrication_package,
    resolve_artifact_base_dir,
    safe_extract_zip,
    validate_bom_file,
    validate_cpl_file,
    validate_drill_set,
    validate_excellon_file,
    validate_gerber_file,
    validate_gerber_set,
    verify_pcb_disk_synced,
)
from easyeda_agent_mcp.models import EdaError, Target
from easyeda_agent_mcp.operations import Effect, OPERATIONS, guard
from easyeda_agent_mcp.project import manifest
from easyeda_agent_mcp.settings import Settings


def _gerber_text(
    layer_name: str,
    *,
    units: str = "MM",
    fmt: str = "LAX45Y45",
    body: str = "G54D10*\nG01X2540000Y2540000D03*\n",
    include_eof: bool = True,
    include_aperture: bool = True,
) -> str:
    parts = [f"G04 Layer: {layer_name}*"]
    if fmt:
        parts.append(f"%FS{fmt}*%")
    if units:
        parts.append(f"%MO{units}*%")
    if include_aperture:
        parts.append("%ADD10C,0.254*%")
    parts.append("G75*")
    parts.append(body)
    if include_eof:
        parts.append("M02*")
    return "\n".join(parts) + "\n"


def _outline_gerber() -> str:
    # 500..2100 mil (12.7..53.34 mm) x 500..1700 mil (12.7..43.18 mm)
    body = "\n".join([
        "G54D10*",
        "G01X1270000Y1270000D02*",
        "G01X5334000Y1270000D01*",
        "G01X5334000Y4318000D01*",
        "G01X1270000Y4318000D01*",
        "G01X1270000Y1270000D01*",
    ])
    return _gerber_text("BoardOutlineLayer", body=body)


def _excellon_text(
    *,
    plating: str = "PLATED",
    layer: str = "PTH_Through",
    units: str = "METRIC,LZ,0000.00000",
    tool: str = "T01C0.30480",
    hits: list[str] | None = None,
    include_eof: bool = True,
) -> str:
    lines = [f";TYPE={plating}", f";Layer: {layer}", "M48"]
    if units:
        lines.append(units)
    if tool:
        lines.append(tool)
    lines.extend(["%", "G05", "G90", "T01"])
    lines.extend(hits if hits is not None else ["X30.48Y25.4"])
    if include_eof:
        lines.append("M30")
    return "\n".join(lines) + "\n"


def _utf16_tsv(rows: list[list[str]]) -> bytes:
    text = "\r\n".join("\t".join(r) for r in rows) + "\r\n"
    return text.encode("utf-16")


def _sample_pcb_snapshot(*, with_bottom=False, with_via=True, with_npth=False, with_dnp=False, with_outline=True):
    comps = [
        {
            "primitiveId": "c1", "designator": "R1", "name": "10k", "uniqueId": "gge1",
            "footprint": {"uuid": "fp1", "libraryUuid": "p", "name": "R0402"},
            "layer": 1, "x": 1000.0, "y": 1000.0, "rotation": 0.0, "locked": False, "addIntoBom": True,
            "pins": [
                {"primitiveId": "c1p1", "padNumber": "1", "net": "", "layer": 1, "x": 983.0, "y": 1000.0, "hole": None},
                {"primitiveId": "c1p2", "padNumber": "2", "net": "NET1", "layer": 1, "x": 1017.0, "y": 1000.0, "hole": None},
            ],
        },
        {
            "primitiveId": "c2", "designator": "R2", "name": "10k", "uniqueId": "gge2",
            "footprint": {"uuid": "fp1", "libraryUuid": "p", "name": "R0402"},
            "layer": 2 if with_bottom else 1, "x": 1200.0, "y": 1000.0, "rotation": 90.0, "locked": False,
            "addIntoBom": not with_dnp,
            "pins": [
                {"primitiveId": "c2p1", "padNumber": "1", "net": "NET1", "layer": 2 if with_bottom else 1, "x": 1200.0, "y": 983.0, "hole": None},
                {"primitiveId": "c2p2", "padNumber": "2", "net": "", "layer": 2 if with_bottom else 1, "x": 1200.0, "y": 1017.0, "hole": None},
            ],
        },
    ]
    free_pads = []
    if with_npth:
        free_pads.append({
            "primitiveId": "h1", "padNumber": "H1", "net": "", "layer": 12,
            "x": 800.0, "y": 800.0, "hole": ["ROUND", 80], "padType": 0,
        })
    vias = [{"primitiveId": "v1", "net": "NET1", "x": 1100.0, "y": 1000.0, "diameter": 24.0, "holeDiameter": 12.0}] if with_via else []
    outlines = [{
        "primitiveId": "o1", "layer": 11, "width": 10.0,
        "source": [500, 500, "L", 2100, 500, 2100, 1700, 500, 1700, 500, 500], "points": None,
    }] if with_outline else []
    return {
        "current": {"uuid": "pcb1", "documentType": 3},
        "pcb": {"uuid": "pcb1", "name": "PCB1", "parentBoardName": "Board1"},
        "board": {"uuid": "b1", "name": "Board1", "schematicUuid": "sch1", "schematicName": "Schematic1"},
        "layers": [
            {"id": 1, "name": "Top Layer", "type": "SIGNAL", "status": 1, "locked": False},
            {"id": 2, "name": "Bottom Layer", "type": "SIGNAL", "status": 1, "locked": False},
            {"id": 11, "name": "Board Outline Layer", "type": "OTHER", "status": 1, "locked": False},
        ],
        "components": comps,
        "freePads": free_pads,
        "lines": [],
        "arcs": [],
        "vias": vias,
        "outlines": outlines,
        "nets": [{"net": "NET1", "length": 100.0}],
        "pcbNetlist": "{}",
    }


def _make_fake_project(tmp_path: Path, snap: dict) -> tuple[Path, Target]:
    proj = tmp_path / "board.eprj3"
    (proj / "pcb").mkdir(parents=True)
    (proj / "project.eprj3").write_text(json.dumps({"uuid": "p-manifest", "name": "Board"}), encoding="utf-8")
    lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"PCB","uuid":"pcb1","editVersion":"4.1.128"}|',
    ]
    ticket = 2
    for comp in snap["components"]:
        bom_str = "yes" if comp.get("addIntoBom", True) else "no"
        rec = {
            "layerId": comp["layer"], "x": comp["x"], "y": comp["y"], "angle": comp["rotation"],
            "attrs": {"Add into BOM": bom_str, "Unique ID": comp.get("uniqueId", "")},
        }
        lines.append(f'{{"type":"COMPONENT","ticket":{ticket},"id":"{comp["primitiveId"]}"}}||{json.dumps(rec)}|')
        ticket += 1
        for pad in comp.get("pins") or []:
            pid = json.dumps(["PAD_NET", comp["primitiveId"], pad["padNumber"], pad["primitiveId"]])
            lines.append(f'{{"type":"PAD_NET","ticket":{ticket},"id":{json.dumps(pid)}}}||{json.dumps({"padNet": pad["net"]})}|')
            ticket += 1
    (proj / "pcb" / "PCB1.epcb2").write_text("\n".join(lines) + "\n", encoding="utf-8")
    project_id = hashlib.sha256(str(proj.resolve()).encode("utf-8")).hexdigest()
    target = Target(
        project_id=project_id,
        document_id="pcb1",
        document_kind="PCB",
        session_id="sess-1",
        connection_epoch="epoch-1",
        transport="native",
        local_path=str(proj.resolve()),
    )
    return proj, target


def _write_valid_bundle(
    gerber_zip: Path,
    bom_path: Path,
    cpl_path: Path,
    *,
    snap: dict,
    step_path: Path | None = None,
    corrupt_gerber_eof: bool = False,
    omit_pth_drill: bool = False,
    bom_override: bytes | None = None,
    cpl_override: bytes | None = None,
) -> None:
    has_bottom = any(c["layer"] == 2 for c in snap["components"])
    has_via = bool(snap.get("vias"))
    has_npth = bool(snap.get("freePads"))
    with zipfile.ZipFile(gerber_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gerber_TopLayer.GTL", _gerber_text("TopLayer", include_eof=not corrupt_gerber_eof))
        zf.writestr(
            "Gerber_BottomLayer.GBL",
            _gerber_text("BottomLayer", body="G54D10*\nG01X3048000Y2540000D03*\n" if (has_bottom or has_via) else "G54D10*\n"),
        )
        zf.writestr("Gerber_TopSolderMaskLayer.GTS", _gerber_text("TopSolderMaskLayer"))
        zf.writestr("Gerber_BottomSolderMaskLayer.GBS", _gerber_text("BottomSolderMaskLayer", body="G54D10*\n"))
        zf.writestr("Gerber_TopSilkscreenLayer.GTO", _gerber_text("TopSilkscreenLayer"))
        zf.writestr("Gerber_BottomSilkscreenLayer.GBO", _gerber_text("BottomSilkscreenLayer", body="G54D10*\n"))
        zf.writestr("Gerber_TopPasteMaskLayer.GTP", _gerber_text("TopPasteMaskLayer"))
        if has_bottom:
            zf.writestr("Gerber_BottomPasteMaskLayer.GBP", _gerber_text("BottomPasteMaskLayer"))
        zf.writestr("Gerber_BoardOutlineLayer.GKO", _outline_gerber())
        if has_via and not omit_pth_drill:
            zf.writestr("Drill_PTH_Through.DRL", _excellon_text(hits=["X27.94Y25.4"]))
            zf.writestr("Drill_PTH_Through_Via.DRL", _excellon_text(layer="PTH_Through_Via", hits=["X27.94Y25.4"]))
        if has_npth:
            zf.writestr("Drill_NPTH_Through.DRL", _excellon_text(plating="NON_PLATED", layer="NPTH_Through", tool="T01C2.03200", hits=["X20.32Y20.32"]))
        zf.writestr("PCB下单必读.txt", "https://prodocs.lceda.cn/cn/pcb/order-order-pcb/index.html")

    if bom_override is not None:
        bom_path.write_bytes(bom_override)
    else:
        pop = [c["designator"] for c in snap["components"] if c.get("addIntoBom", True)]
        bom_rows = [["No.", "Quantity", "Comment", "Designator", "Footprint", "Value", "Manufacturer Part", "Supplier Part"]]
        if pop:
            bom_rows.append(["1", str(len(pop)), "10k", ",".join(pop), "R0402", "10k", "0402WGF1002TCE", "C25744"])
        bom_path.write_bytes(_utf16_tsv(bom_rows))

    if cpl_override is not None:
        cpl_path.write_bytes(cpl_override)
    else:
        cpl_rows = [["Designator", "Device", "Footprint", "Mid X", "Mid Y", "Ref X", "Ref Y", "Layer", "Rotation", "SMD"]]
        for c in snap["components"]:
            xmm = f"{c['x'] * 0.0254:.3f}mm"
            ymm = f"{c['y'] * 0.0254:.3f}mm"
            side = "T" if c["layer"] == 1 else "B"
            cpl_rows.append([c["designator"], "0402WGF1002TCE", "R0402", xmm, ymm, xmm, ymm, side, str(c["rotation"]), "Yes"])
        cpl_path.write_bytes(_utf16_tsv(cpl_rows))

    if step_path is not None:
        step_path.write_text("ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\nENDSEC;\nEND-ISO-10303-21;\n", encoding="utf-8")


# ---------------------------------------------------------------------------
# Operation effect & settings tests
# ---------------------------------------------------------------------------

def test_fabrication_effect_and_read_only_permission():
    op = OPERATIONS["build_fabrication_package"]
    assert op.effect is Effect.ARTIFACT_WRITE
    assert op.effect.value == "artifact_write"
    # Allowed in read_only because it never mutates design source files
    assert guard("build_fabrication_package", mode="read_only") == op
    assert guard("build_fabrication_package", mode="controlled_write") == op


# ---------------------------------------------------------------------------
# Gerber RS-274X validation tests
# ---------------------------------------------------------------------------

def test_gerber_validation_valid_and_legitimate_empty_layers(tmp_path):
    snap = _sample_pcb_snapshot(with_bottom=False, with_via=False)
    files = {
        "Gerber_TopLayer.GTL": _gerber_text("TopLayer"),
        "Gerber_BottomLayer.GBL": _gerber_text("BottomLayer", body="G54D10*\n"),
        "Gerber_TopSolderMaskLayer.GTS": _gerber_text("TopSolderMaskLayer"),
        "Gerber_BottomSolderMaskLayer.GBS": _gerber_text("BottomSolderMaskLayer", body="G54D10*\n"),
        "Gerber_TopSilkscreenLayer.GTO": _gerber_text("TopSilkscreenLayer"),
        "Gerber_BottomSilkscreenLayer.GBO": _gerber_text("BottomSilkscreenLayer", body="G54D10*\n"),
        "Gerber_TopPasteMaskLayer.GTP": _gerber_text("TopPasteMaskLayer"),
        "Gerber_BoardOutlineLayer.GKO": _outline_gerber(),
    }
    paths = []
    for name, content in files.items():
        p = tmp_path / name
        p.write_text(content, encoding="utf-8")
        paths.append(p)

    report = validate_gerber_set(paths, pcb_snapshot=snap)
    assert report["passed"] is True, report
    assert report["units"] == "mm"
    assert report["board_outline_bbox_mm"]["width_mm"] == pytest.approx(40.64, abs=0.05)
    assert report["board_outline_bbox_mm"]["height_mm"] == pytest.approx(30.48, abs=0.05)
    # Empty bottom layers on top-only SMD board must be classified cleanly, not errored
    assert any("Gerber_BottomLayer.GBL" in item for item in report["legitimate_empty_layers"])


def test_gerber_validation_rejects_truncated_missing_eof_and_bad_syntax(tmp_path):
    truncated = tmp_path / "Gerber_TopLayer.GTL"
    truncated.write_text(_gerber_text("TopLayer", include_eof=False), encoding="utf-8")
    rep = validate_gerber_file(truncated)
    assert rep["valid"] is False
    assert any("M02*" in e for e in rep["errors"])

    missing_units = tmp_path / "Gerber_BottomLayer.GBL"
    missing_units.write_text(_gerber_text("BottomLayer", units="", fmt=""), encoding="utf-8")
    rep2 = validate_gerber_file(missing_units)
    assert rep2["valid"] is False
    assert any("%FS" in e for e in rep2["errors"])
    assert any("%MO" in e for e in rep2["errors"])

    unclosed_region = tmp_path / "Gerber_TopSolderMaskLayer.GTS"
    unclosed_region.write_text(_gerber_text("TopSolderMaskLayer", body="G36*\nX100000Y100000D02*\n"), encoding="utf-8")
    rep3 = validate_gerber_file(unclosed_region)
    assert rep3["valid"] is False
    assert any("G36*" in e for e in rep3["errors"])

    inch_file = tmp_path / "Gerber_TopSilkscreenLayer.GTO"
    inch_file.write_text(_gerber_text("TopSilkscreenLayer", units="IN", fmt="LAX24Y24", body="G54D10*\nX10000Y20000D03*\n"), encoding="utf-8")
    rep4 = validate_gerber_file(inch_file)
    assert rep4["valid"] is True
    assert rep4["units"] == "inch"
    assert rep4["bbox_mm"]["min_x_mm"] == pytest.approx(25.4, abs=0.01)


def test_gerber_validation_rejects_empty_outline_or_missing_core_layer(tmp_path):
    snap = _sample_pcb_snapshot(with_bottom=True, with_via=False)
    p_top = tmp_path / "Gerber_TopLayer.GTL"
    p_top.write_text(_gerber_text("TopLayer"), encoding="utf-8")
    p_outline = tmp_path / "Gerber_BoardOutlineLayer.GKO"
    p_outline.write_text(_gerber_text("BoardOutlineLayer", body="G54D10*\n"), encoding="utf-8")
    rep = validate_gerber_set([p_top, p_outline], pcb_snapshot=snap)
    assert rep["passed"] is False
    assert any("Board outline Gerber layer is empty" in e for e in rep["errors"])
    assert any("bottom_copper" in e for e in rep["errors"])


# ---------------------------------------------------------------------------
# Excellon drill validation tests
# ---------------------------------------------------------------------------

def test_excellon_pth_npth_via_dedup_and_pure_smd(tmp_path):
    bbox = {"min_x_mm": 12.7, "max_x_mm": 53.34, "min_y_mm": 12.7, "max_y_mm": 43.18}
    pth = tmp_path / "Drill_PTH_Through.DRL"
    pth_via = tmp_path / "Drill_PTH_Through_Via.DRL"
    npth = tmp_path / "Drill_NPTH_Through.DRL"
    pth.write_text(_excellon_text(hits=["X27.94Y25.4"]), encoding="utf-8")
    pth_via.write_text(_excellon_text(layer="PTH_Through_Via", hits=["X27.94Y25.4"]), encoding="utf-8")
    npth.write_text(_excellon_text(plating="NON_PLATED", layer="NPTH_Through", tool="T01C2.03200", hits=["X20.32Y20.32"]), encoding="utf-8")

    snap_holes = _sample_pcb_snapshot(with_via=True, with_npth=True)
    rep = validate_drill_set([pth, pth_via, npth], pcb_snapshot=snap_holes, outline_bbox_mm=bbox)
    assert rep["passed"] is True, rep
    assert rep["pth_hole_count"] == 1  # via subset not double-counted
    assert rep["npth_hole_count"] == 1
    assert rep["total_hole_count"] == 2

    # Missing drill file on a board with vias -> fail
    rep_missing = validate_drill_set([], pcb_snapshot=snap_holes, outline_bbox_mm=bbox)
    assert rep_missing["passed"] is False
    assert any("via" in e.lower() for e in rep_missing["errors"])

    # Pure SMD board with zero vias and zero through-pads -> 0 drill files is valid
    snap_smd = _sample_pcb_snapshot(with_via=False, with_npth=False)
    rep_smd = validate_drill_set([], pcb_snapshot=snap_smd, outline_bbox_mm=bbox)
    assert rep_smd["passed"] is True
    assert rep_smd["note"] == "no_drills_expected_pure_smd"


def test_excellon_rejects_out_of_bounds_bad_coords_and_missing_m30(tmp_path):
    bbox = {"min_x_mm": 12.7, "max_x_mm": 53.34, "min_y_mm": 12.7, "max_y_mm": 43.18}
    bad_drl = tmp_path / "Drill_PTH_Through.DRL"
    bad_drl.write_text(_excellon_text(hits=["X500.0Y500.0", "XbadY12.0"], include_eof=False), encoding="utf-8")
    rep = validate_excellon_file(bad_drl, outline_bbox_mm=bbox)
    assert rep["valid"] is False
    assert any("outside the board outline" in e for e in rep["errors"])
    assert any("malformed Excellon coordinate" in e for e in rep["errors"])
    assert any("M30" in e for e in rep["errors"])


# ---------------------------------------------------------------------------
# BOM validation tests
# ---------------------------------------------------------------------------

def test_bom_utf16_tsv_grouped_dnp_and_error_cases(tmp_path):
    snap_dnp = _sample_pcb_snapshot(with_dnp=True)
    bom_ok = tmp_path / "bom_ok.csv"
    bom_ok.write_bytes(_utf16_tsv([
        ["No.", "Quantity", "Comment", "Designator", "Footprint", "Value", "Manufacturer Part"],
        ["1", "1", "10k", "R1", "R0402", "10k", "0402WGF1002TCE"],
    ]))
    rep = validate_bom_file(bom_ok, pcb_snapshot=snap_dnp)
    assert rep["passed"] is True, rep
    assert rep["designators"] == ["R1"]
    assert rep["dnp_designators"] == ["R2"]

    # Missing designator R1 -> error
    bom_miss = tmp_path / "bom_miss.csv"
    bom_miss.write_bytes(_utf16_tsv([
        ["No.", "Quantity", "Comment", "Designator", "Footprint", "Value"],
        ["1", "1", "10k", "R99", "R0402", "10k"],
    ]))
    rep_miss = validate_bom_file(bom_miss, pcb_snapshot=snap_dnp)
    assert rep_miss["passed"] is False
    assert rep_miss["missing_from_bom"] == ["R1"]
    assert rep_miss["extra_in_bom"] == ["R99"]

    # DNP component R2 mistakenly populated in BOM -> error
    bom_dnp_err = tmp_path / "bom_dnp_err.csv"
    bom_dnp_err.write_bytes(_utf16_tsv([
        ["No.", "Quantity", "Comment", "Designator", "Footprint", "Value"],
        ["1", "2", "10k", "R1,R2", "R0402", "10k"],
    ]))
    rep_dnp = validate_bom_file(bom_dnp_err, pcb_snapshot=snap_dnp)
    assert rep_dnp["passed"] is False
    assert rep_dnp["dnp_present_in_bom"] == ["R2"]

    # Corrupted / garbled binary bytes -> error
    bom_garbled = tmp_path / "bom_garbled.csv"
    bom_garbled.write_bytes(b"\x80\x81\x00\xff\xfe")
    rep_garbled = validate_bom_file(bom_garbled, pcb_snapshot=snap_dnp)
    assert rep_garbled["passed"] is False

    # Empty table -> error
    bom_empty = tmp_path / "bom_empty.csv"
    bom_empty.write_bytes(b"")
    rep_empty = validate_bom_file(bom_empty, pcb_snapshot=snap_dnp)
    assert rep_empty["passed"] is False


# ---------------------------------------------------------------------------
# CPL validation tests
# ---------------------------------------------------------------------------

def test_cpl_validation_valid_out_of_bounds_layer_and_missing(tmp_path):
    snap = _sample_pcb_snapshot(with_bottom=True)
    bbox = {"min_x_mm": 12.7, "max_x_mm": 53.34, "min_y_mm": 12.7, "max_y_mm": 43.18}
    cpl_ok = tmp_path / "cpl_ok.csv"
    cpl_ok.write_bytes(_utf16_tsv([
        ["Designator", "Footprint", "Mid X", "Mid Y", "Ref X", "Ref Y", "Layer", "Rotation"],
        ["R1", "R0402", "25.4mm", "25.4mm", "25.4mm", "25.4mm", "T", "0"],
        ["R2", "R0402", "30.48mm", "25.4mm", "30.48mm", "25.4mm", "B", "90"],
    ]))
    rep = validate_cpl_file(cpl_ok, pcb_snapshot=snap, outline_bbox_mm=bbox)
    assert rep["passed"] is True, rep

    # Out-of-bounds + layer mismatch + missing R2 -> errors
    cpl_bad = tmp_path / "cpl_bad.csv"
    cpl_bad.write_bytes(_utf16_tsv([
        ["Designator", "Footprint", "Mid X", "Mid Y", "Ref X", "Ref Y", "Layer", "Rotation"],
        ["R1", "R0402", "200.0mm", "25.4mm", "200.0mm", "25.4mm", "B", "45"],
    ]))
    rep_bad = validate_cpl_file(cpl_bad, pcb_snapshot=snap, outline_bbox_mm=bbox)
    assert rep_bad["passed"] is False
    assert any("outside board outline" in e for e in rep_bad["errors"])
    assert any("side 'bottom' does not match PCB layer 'top'" in e for e in rep_bad["errors"])
    assert any("rotation" in e for e in rep_bad["errors"])
    assert rep_bad["missing_from_cpl"] == ["R2"]


# ---------------------------------------------------------------------------
# Security boundary tests: Zip-Slip, Zip-Bomb, Artifact Root Sandbox
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("bad_entry", [
    "../evil.gtl",
    "sub/../../evil.gtl",
    "/etc/passwd",
    "\\Windows\\evil.gtl",
    "C:/evil.gtl",
    "C:\\evil.gtl",
    "Gerber_TopLayer.GTL:ads",
])
def test_zip_slip_and_illegal_paths_rejected(tmp_path, bad_entry):
    zpath = tmp_path / "evil.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr(bad_entry, "evil")
    dest = tmp_path / "extract"
    dest.mkdir()
    with pytest.raises(EdaError) as exc:
        safe_extract_zip(zpath, dest)
    assert exc.value.code == "PATH_ESCAPE"


def test_zip_symlink_entry_rejected(tmp_path):
    zpath = tmp_path / "symlink.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zi = zipfile.ZipInfo("link.gtl")
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, "/etc/passwd")
    dest = tmp_path / "extract"
    dest.mkdir()
    with pytest.raises(EdaError) as exc:
        safe_extract_zip(zpath, dest)
    assert exc.value.code == "PATH_ESCAPE"


def test_zip_bomb_limits_rejected(tmp_path):
    # 1. Excessive entry count
    z_many = tmp_path / "many.zip"
    with zipfile.ZipFile(z_many, "w") as zf:
        for i in range(5):
            zf.writestr(f"f{i}.gtl", "abc")
    dest = tmp_path / "extract1"
    dest.mkdir()
    with pytest.raises(EdaError) as exc:
        safe_extract_zip(z_many, dest, max_entries=3)
    assert exc.value.code == "RESULT_TOO_LARGE"

    # 2. Excessive compression ratio / total decompressed bytes
    z_bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(z_bomb, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("Gerber_TopLayer.GTL", b"A" * (512 * 1024))
    dest2 = tmp_path / "extract2"
    dest2.mkdir()
    with pytest.raises(EdaError) as exc2:
        safe_extract_zip(z_bomb, dest2, max_total_bytes=200_000)
    assert exc2.value.code == "RESULT_TOO_LARGE"

    dest3 = tmp_path / "extract3"
    dest3.mkdir()
    with pytest.raises(EdaError) as exc3:
        safe_extract_zip(z_bomb, dest3, max_ratio=10.0)
    assert exc3.value.code == "RESULT_TOO_LARGE"


def test_artifact_root_sandbox_rejects_escape_and_source_project(tmp_path):
    workspace = tmp_path / "ws"
    workspace.mkdir()
    artifact_root = tmp_path / "artifacts"
    artifact_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    proj = workspace / "board.eprj3"
    proj.mkdir()

    cfg = Settings(workspace=workspace, artifact_root=artifact_root)
    assert resolve_artifact_base_dir(cfg, proj) == artifact_root.resolve()
    assert resolve_artifact_base_dir(cfg, proj, "release1") == (artifact_root / "release1").resolve()

    # Outside configured artifact root -> rejected
    with pytest.raises(EdaError) as exc:
        resolve_artifact_base_dir(cfg, proj, str(outside))
    assert exc.value.code == "PATH_ESCAPE"

    with pytest.raises(EdaError) as exc2:
        resolve_artifact_base_dir(cfg, proj, "../outside")
    assert exc2.value.code == "PATH_ESCAPE"

    # Inside source project directory -> rejected even without artifact_root
    cfg_ws = Settings(workspace=workspace)
    with pytest.raises(EdaError) as exc3:
        resolve_artifact_base_dir(cfg_ws, proj, str(proj / "fab_out"))
    assert exc3.value.code == "PATH_ESCAPE"


# ---------------------------------------------------------------------------
# End-to-end mocked orchestrator tests (gates, drift, dirty, atomic publish)
# ---------------------------------------------------------------------------

class _FakeNative:
    def __init__(self, snap: dict, *, drc_report: dict, parity: dict, pending_docs=None,
                 corrupt_gerber_eof=False, omit_pth_drill=False, mutate_source_during_export: Path | None = None):
        self.snap = snap
        self.drc_report = drc_report
        self.parity = parity
        self.pending_docs = pending_docs if pending_docs is not None else []
        self.corrupt_gerber_eof = corrupt_gerber_eof
        self.omit_pth_drill = omit_pth_drill
        self.mutate_source_during_export = mutate_source_during_export
        self.epoch = "epoch-1"

    async def fabrication_preflight(self, target: Target) -> dict:
        if self.pending_docs:
            raise EdaError("UNSAVED_CHANGES", "Project has unsaved/pending disk writes")
        return {
            "methods": {"gerber": "function", "bom": "function", "cpl": "function",
                        "step": "function", "saveToFs": "function", "drc": "function"},
            "persist": {"isFolder": True, "pendingDocs": [], "pendingManifest": False},
            "client_build": "4.1.128.eafc08c8",
        }

    async def export_fabrication_files(self, target, *, gerber_path, bom_path, cpl_path, step_path=None, board_stem="Board"):
        _write_valid_bundle(
            gerber_path, bom_path, cpl_path, snap=self.snap, step_path=step_path,
            corrupt_gerber_eof=self.corrupt_gerber_eof, omit_pth_drill=self.omit_pth_drill,
        )
        if self.mutate_source_during_export is not None:
            (self.mutate_source_during_export / "drift.tmp").write_text("tampered", encoding="utf-8")
        return {
            "gerber": {"name": f"{board_stem}_Gerber", "type": "application/zip", "size": gerber_path.stat().st_size, "saved": True},
            "bom": {"name": f"{board_stem}_BOM.csv", "type": "text/csv", "size": bom_path.stat().st_size, "saved": True},
            "cpl": {"name": f"{board_stem}_CPL.csv", "type": "text/csv", "size": cpl_path.stat().st_size, "saved": True},
            "step": {"name": f"{board_stem}_3D", "type": "text/plain", "size": step_path.stat().st_size, "saved": True} if step_path else None,
        }


class _FakeSessions:
    def __init__(self, settings: Settings, target: Target, native: _FakeNative):
        self.settings = settings
        self._target = target
        self.native = native

    def target(self, binding_id: str) -> Target:
        assert binding_id == "b1"
        return self._target

    async def read(self, binding_id: str, operation: str, parameters: dict | None = None) -> dict:
        if operation == "inspect_document":
            return {
                "target": self._target.model_dump(),
                "revision": "live-rev-1",
                "complete": True,
                "snapshot": self.native.snap,
                "schematic_parity": self.native.parity,
            }
        if operation == "check_design":
            return self.native.drc_report
        raise AssertionError(f"Unexpected read: {operation}")


def test_build_fabrication_package_verified_manifest_and_step(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    art = tmp_path / "artifacts"
    art.mkdir()
    snap = _sample_pcb_snapshot(with_bottom=True, with_via=True, with_npth=True)
    proj, target = _make_fake_project(ws, snap)
    cfg = Settings(workspace=ws, artifact_root=art, mode="read_only")
    before = manifest(proj, cfg)

    native = _FakeNative(
        snap,
        drc_report={"status": "passed", "complete": True, "total_count": 0, "failed_items": 0, "findings": []},
        parity={"status": "matched", "summary": {"matched_component_count": 2}},
    )
    sessions = _FakeSessions(cfg, target, native)

    res = asyncio.run(build_fabrication_package(sessions, None, "b1", package_name="rev1_release", include_step=True))
    assert res["ok"] is True
    assert res["status"] == "verified"
    assert res["package_status"] == "verified"
    assert res["fabrication_ready"] is True
    assert res["effect"] == "artifact_write"
    assert res["source_unchanged"] is True
    assert manifest(proj, cfg) == before  # zero source project change

    pkg_dir = Path(res["package_dir"])
    assert pkg_dir == (art / "rev1_release").resolve()
    assert not list(art.glob(".staging-*"))  # zero staging residue

    mf_path = Path(res["manifest_path"])
    assert hashlib.sha256(mf_path.read_bytes()).hexdigest() == res["manifest_sha256"]
    mf = json.loads(mf_path.read_text(encoding="utf-8"))
    assert mf["package_status"] == "verified"
    assert mf["fabrication_ready"] is True
    assert mf["disclaimer"] == FABRICATION_DISCLAIMER
    assert "3d/board.step" in mf["files"]
    assert "assembly/bom.csv" in mf["files"]
    assert "assembly/cpl.csv" in mf["files"]
    assert "archives/gerber_raw.zip" in mf["files"]
    for rel, meta in mf["files"].items():
        fp = pkg_dir / rel
        assert fp.is_file(), f"Missing file in manifest: {rel}"
        assert fp.stat().st_size == meta["bytes"]
        assert hashlib.sha256(fp.read_bytes()).hexdigest() == meta["sha256"]


def test_drc_failure_and_incomplete_block_verified_and_isolate_diagnostic(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    art = tmp_path / "artifacts"
    art.mkdir()
    snap = _sample_pcb_snapshot(with_bottom=False, with_via=True)
    proj, target = _make_fake_project(ws, snap)
    cfg = Settings(workspace=ws, artifact_root=art, mode="read_only")

    for bad_drc in (
        {"status": "findings", "complete": True, "total_count": 1, "failed_items": 0, "findings": [{"errorType": "Clearance"}]},
        {"status": "incomplete", "complete": False, "total_count": 0, "failed_items": 2, "findings": []},
    ):
        native = _FakeNative(snap, drc_report=bad_drc, parity={"status": "matched"})
        sessions = _FakeSessions(cfg, target, native)
        blocked = asyncio.run(build_fabrication_package(sessions, None, "b1", package_name="prod_pkg"))
        assert blocked["status"] == "blocked"
        assert blocked["fabrication_ready"] is False
        assert blocked["package_dir"] is None
        assert not (art / "prod_pkg").exists()
        assert not list(art.glob(".staging-*"))

    # Diagnostic mode publishes ONLY under distinct __diagnostic_only name with fabrication_ready=False
    native_fail = _FakeNative(
        snap,
        drc_report={"status": "findings", "complete": True, "total_count": 1, "failed_items": 0, "findings": [{"errorType": "Clearance"}]},
        parity={"status": "matched"},
    )
    sessions_fail = _FakeSessions(cfg, target, native_fail)
    diag = asyncio.run(build_fabrication_package(
        sessions_fail, None, "b1", package_name="prod_pkg", allow_diagnostic_on_check_failure=True
    ))
    assert diag["status"] == "diagnostic_only"
    assert diag["package_status"] == "diagnostic_only"
    assert diag["fabrication_ready"] is False
    assert Path(diag["package_dir"]).name == "prod_pkg__diagnostic_only"
    assert not (art / "prod_pkg").exists()
    mf = json.loads(Path(diag["manifest_path"]).read_text(encoding="utf-8"))
    assert mf["package_status"] == "diagnostic_only"
    assert mf["fabrication_ready"] is False
    assert mf["blocking_reasons"]


def test_validator_failure_cleans_staging_without_partial_package(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    art = tmp_path / "artifacts"
    art.mkdir()
    snap = _sample_pcb_snapshot(with_via=True)
    proj, target = _make_fake_project(ws, snap)
    cfg = Settings(workspace=ws, artifact_root=art, mode="read_only")

    native = _FakeNative(
        snap,
        drc_report={"status": "passed", "complete": True, "total_count": 0, "failed_items": 0, "findings": []},
        parity={"status": "matched"},
        corrupt_gerber_eof=True,
    )
    sessions = _FakeSessions(cfg, target, native)
    res = asyncio.run(build_fabrication_package(sessions, None, "b1", package_name="broken_pkg"))
    assert res["status"] == "blocked"
    assert res["fabrication_ready"] is False
    assert res["package_dir"] is None
    assert not (art / "broken_pkg").exists()
    assert not list(art.glob(".staging-*"))


def test_source_drift_during_export_rejected_and_staging_cleaned(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    art = tmp_path / "artifacts"
    art.mkdir()
    snap = _sample_pcb_snapshot(with_via=True)
    proj, target = _make_fake_project(ws, snap)
    cfg = Settings(workspace=ws, artifact_root=art, mode="read_only")

    native = _FakeNative(
        snap,
        drc_report={"status": "passed", "complete": True, "total_count": 0, "failed_items": 0, "findings": []},
        parity={"status": "matched"},
        mutate_source_during_export=proj,
    )
    sessions = _FakeSessions(cfg, target, native)
    with pytest.raises(EdaError) as exc:
        asyncio.run(build_fabrication_package(sessions, None, "b1", package_name="drift_pkg"))
    assert exc.value.code == "SOURCE_CHANGED"
    assert not (art / "drift_pkg").exists()
    assert not list(art.glob(".staging-*"))


def test_unsaved_dirty_state_rejected_both_persist_and_disk_diff(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    art = tmp_path / "artifacts"
    art.mkdir()
    snap = _sample_pcb_snapshot(with_via=True)
    proj, target = _make_fake_project(ws, snap)
    cfg = Settings(workspace=ws, artifact_root=art, mode="read_only")

    # 1. Pending disk writes from getPersistState
    native_pending = _FakeNative(
        snap,
        drc_report={"status": "passed", "complete": True, "total_count": 0, "failed_items": 0, "findings": []},
        parity={"status": "matched"},
        pending_docs=["pcb1"],
    )
    with pytest.raises(EdaError) as exc1:
        asyncio.run(build_fabrication_package(_FakeSessions(cfg, target, native_pending), None, "b1"))
    assert exc1.value.code == "UNSAVED_CHANGES"

    # 2. Live memory component coordinate differs from saved .epcb2 on disk
    dirty_snap = json.loads(json.dumps(snap))
    dirty_snap["components"][0]["x"] = 1450.0
    with pytest.raises(EdaError) as exc2:
        verify_pcb_disk_synced(proj, cfg, target, dirty_snap)
    assert exc2.value.code == "UNSAVED_CHANGES"

    native_dirty = _FakeNative(
        dirty_snap,
        drc_report={"status": "passed", "complete": True, "total_count": 0, "failed_items": 0, "findings": []},
        parity={"status": "matched"},
    )
    with pytest.raises(EdaError) as exc3:
        asyncio.run(build_fabrication_package(_FakeSessions(cfg, target, native_dirty), None, "b1"))
    assert exc3.value.code == "UNSAVED_CHANGES"
    assert not list(art.glob(".staging-*"))
