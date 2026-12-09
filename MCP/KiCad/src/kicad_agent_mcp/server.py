from __future__ import annotations

import hashlib
import os
from functools import wraps
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from pydantic import BaseModel, ConfigDict, Field

from . import cli, ipc, live_schematic, session
from .fabrication import audit_bom as run_bom_audit
from .fabrication import build_fabrication_package as create_fabrication_package
from .project import Project, footprint_rows, patch_footprint, patch_value, revision, write_candidate
from .review import PinExpectation, ReviewScope, compare_connectivity
from .review import review_design as run_design_review
from .sexpr import parse

server = MCPServer(
    "EDA Agent Hub KiCad",
    version="0.4.0",
    instructions=(
        "For a live walkthrough, use the bound editor tools sequentially and send one visible "
        "edit per call. Live editor tools attach to a matching running KiCad session or "
        "automatically launch the local KiCad editor when auto-launch is enabled. "
        "Save explicitly when the resulting design is ready for native checks."
    ),
)
Limit = Annotated[int, Field(ge=1, le=100)]
Offset = Annotated[int, Field(ge=0)]
BomProperty = Annotated[str, Field(min_length=1, max_length=128)]
SourceRevision = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PinExpectations = Annotated[list[PinExpectation], Field(max_length=32)]


class LivePoint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    x_mm: str
    y_mm: str


LivePath = Annotated[list[LivePoint], Field(min_length=2, max_length=33)]


class MoveFootprint(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["move_footprint"]
    uuid: str = Field(min_length=1)
    x_mm: str
    y_mm: str


class SetSymbolValue(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation: Literal["set_symbol_value"]
    uuid: str = Field(min_length=1)
    value: str


Change = Annotated[MoveFootprint | SetSymbolValue, Field(discriminator="operation")]


def _open(project_file: str) -> Project:
    workspace = os.environ.get("KICAD_MCP_WORKSPACE")
    if not workspace:
        raise ValueError("Set KICAD_MCP_WORKSPACE to an existing project workspace")
    return Project.open(Path(workspace), project_file)


def _tool(function):
    @wraps(function)
    def call(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (OSError, ValueError) as exc:
            raise ToolError(str(exc)) from exc

    return server.tool()(call)


@_tool
def get_kicad_environment(project_file: str) -> dict[str, Any]:
    """Check the configured CLI, Python IPC binding, and local editor discovery without opening the GUI."""
    project = _open(project_file)
    try:
        binding = version("kicad-python")
    except PackageNotFoundError:
        binding = None
    try:
        from kipy import KiCad
        supports_live_schematic = hasattr(KiCad, "get_schematic")
    except ImportError:
        supports_live_schematic = False
    editors: dict[str, str | None] = {}
    for kind in ("pcb", "schematic"):
        try:
            editors[kind] = str(session.editor_executable(kind))
        except ValueError:
            editors[kind] = None
    return {
        "project": str(project.file), "cli": cli.executable(),
        "cli_version": cli.version(project.workspace), "ipc_binding_version": binding,
        "binding_supports_live_schematic": supports_live_schematic,
        "auto_launch_enabled": session.auto_launch_enabled(),
        "pcb_editor": editors["pcb"],
        "schematic_editor": editors["schematic"],
        "running_kicad_processes": len(session.running_kicad_processes()),
        "active_ipc_sockets": session.active_sockets(),
    }


@_tool
def inspect_project(project_file: str, limit: Limit = 25) -> dict[str, Any]:
    """Inspect a saved KiCad project. Returns PCB footprint and root schematic symbol UUIDs."""
    project = _open(project_file)
    pcb = project.file.with_suffix(".kicad_pcb")
    schematic = project.file.with_suffix(".kicad_sch")
    summary = {"project": str(project.file), "source": "saved_files"}
    if pcb.exists():
        data = project.document("pcb").read_bytes()
        footprints = footprint_rows(parse(data.decode("utf-8"), "kicad_pcb"))
        summary["pcb"] = {"path": str(pcb), "count": len(footprints), "footprints": footprints[:limit]}
    if schematic.exists():
        data = project.document("schematic").read_bytes()
        root = parse(data.decode("utf-8"), "kicad_sch")
        symbols = root.forms("symbol")
        summary["schematic"] = {
            "path": str(schematic),
            "root_symbol_count": len(symbols),
            "child_sheet_count": len(root.forms("sheet")),
            "symbols": [{
                "uuid": symbol.one("uuid").atom(1).value,
                "reference": symbol.property("Reference").value,
                "value": symbol.property("Value").value,
            } for symbol in symbols[:limit]],
        }
    return summary


@_tool
def query_schematic_nets(project_file: str, query: str = "", limit: Limit = 25) -> dict[str, Any]:
    """Read native KiCad schematic connectivity by exact net name or component reference."""
    return cli.netlist(_open(project_file), query, limit)


@_tool
def check_design(project_file: str, check: Literal["erc", "drc", "parity"], limit: Limit = 25) -> dict[str, Any]:
    """Run native KiCad ERC, DRC, or DRC with schematic parity on saved project files."""
    return cli.check(_open(project_file), check, limit)


@_tool
def review_saved_design(
    project_file: str, scope: ReviewScope = "project",
    pin_expectations: PinExpectations | None = None, limit: Limit = 25,
) -> dict[str, Any]:
    """Review saved files with native ERC, PCB DRC/parity for project scope, and optional exact pin-net expectations."""
    return run_design_review(_open(project_file), scope, pin_expectations or [], limit)


@_tool
def compare_schematic_connectivity(
    baseline_project_file: str, candidate_project_file: str, offset: Offset = 0, limit: Limit = 25,
) -> dict[str, Any]:
    """Compare schematic pin memberships by reference and pin using native netlists from two saved projects."""
    return compare_connectivity(_open(baseline_project_file), _open(candidate_project_file), offset, limit)


@_tool
def audit_bom(
    project_file: str, manufacturer_field: BomProperty = "Manufacturer", mpn_field: BomProperty = "MPN",
    offset: Offset = 0, limit: Limit = 25,
) -> dict[str, Any]:
    """Audit the native BOM of a saved schematic. Returns populated parts and sourcing-field findings."""
    return run_bom_audit(_open(project_file), manufacturer_field, mpn_field, offset, limit)


@_tool
def build_fabrication_package(
    project_file: str, manufacturer_field: BomProperty = "Manufacturer", mpn_field: BomProperty = "MPN",
    limit: Limit = 25, source_revision: SourceRevision | None = None,
) -> dict[str, Any]:
    """Check saved ERC/DRC and parity, then create a local manufacturing ZIP if the checks allow it."""
    return create_fabrication_package(_open(project_file), manufacturer_field, mpn_field, limit, source_revision)


@_tool
def connect_live_editor(
    project_file: str,
    document: Literal["pcb", "schematic"] = "pcb",
    auto_launch: bool | None = None,
) -> dict[str, Any]:
    """Connect to the open KiCad editor for this project, automatically launching KiCad if needed."""
    return ipc.connect_editor(_open(project_file), document, auto_launch=auto_launch)


@_tool
def inspect_live_board(project_file: str, reference: str = "", limit: Limit = 25) -> dict[str, Any]:
    """Read footprints of the matching open KiCad PCB, including unsaved positions."""
    return ipc.live_board(_open(project_file), reference, limit)


@_tool
def select_live_footprint(project_file: str, uuid: str) -> dict[str, Any]:
    """Add a footprint to the open KiCad PCB Editor selection and confirm it by reading back."""
    return ipc.live_board(_open(project_file), "", 0, select_uuid=uuid)


@_tool
def inspect_live_pcb_pads(project_file: str, reference: str, limit: Limit = 25) -> dict[str, Any]:
    """Read a footprint's pads, nets, and absolute coordinates from the matching open board."""
    return ipc.inspect_pads(_open(project_file), reference, limit)


@_tool
def move_live_footprint(project_file: str, uuid: str, destination: LivePoint) -> dict[str, Any]:
    """Move one unlocked footprint in the open PCB as an undoable KiCad step."""
    return ipc.move_footprint(_open(project_file), uuid, destination.x_mm, destination.y_mm)


@_tool
def add_live_pcb_tracks(
    project_file: str, net_name: str, points: LivePath, width_mm: str, layer: str = "F.Cu",
) -> dict[str, Any]:
    """Draw explicit copper segments on an existing net in the open PCB. Follow up with native DRC."""
    return ipc.route_tracks(_open(project_file), net_name,
                            [(point.x_mm, point.y_mm) for point in points], layer, width_mm)


@_tool
def inspect_live_schematic(project_file: str, limit: Limit = 25, reference: str = "") -> dict[str, Any]:
    """Read the open root sheet, or provide a reference to read that symbol's pin locations."""
    return live_schematic.inspect_schematic(_open(project_file), limit, reference)


@_tool
def place_live_schematic_symbol(
    project_file: str, library_id: str,
    reference: Annotated[str, Field(pattern=r"^#?[A-Za-z][A-Za-z0-9_+-]*[0-9]+$")],
    at: LivePoint,
) -> dict[str, Any]:
    """Place and annotate one library symbol on the open root sheet as an undoable KiCad step."""
    return live_schematic.place_symbol(_open(project_file), library_id, reference, at.x_mm, at.y_mm)


@_tool
def set_live_schematic_fields(
    project_file: str, uuid: str, value: str | None = None, footprint: str | None = None,
) -> dict[str, Any]:
    """Set the value or footprint association of an existing live root-sheet symbol."""
    return live_schematic.set_symbol_fields(_open(project_file), uuid, value, footprint)


@_tool
def add_live_schematic_wires(project_file: str, points: LivePath) -> dict[str, Any]:
    """Draw electrical wire segments in the open KiCad 11 root sheet at exact coordinates."""
    return live_schematic.wire_points(_open(project_file), [(point.x_mm, point.y_mm) for point in points])


@_tool
def save_live_document(project_file: str, document: Literal["pcb", "schematic"]) -> dict[str, Any]:
    """Save the matching open document, including any pending edits in that editor."""
    return ipc.save_document(_open(project_file), document)


def _preview(project: Project, files: dict[str, bytes], change: Change) -> tuple[str, bytes, dict]:
    is_move = isinstance(change, MoveFootprint)
    path = project.document("pcb" if is_move else "schematic")
    source = files[path.name].decode("utf-8")
    if is_move:
        edited, summary = patch_footprint(source, change.uuid, change.x_mm, change.y_mm)
    else:
        edited, summary = patch_value(source, change.uuid, change.value)
    return path.name, edited.encode("utf-8"), {"operation": change.operation, **summary}


def _preview_id(project: Project, source_revision: str, change: Change) -> str:
    payload = f"{project.file}\n{source_revision}\n{change.model_dump_json()}"
    return hashlib.sha256(payload.encode()).hexdigest()


@_tool
def preview_project_change(project_file: str, change: Change) -> dict[str, Any]:
    """Preview one footprint translation or schematic symbol value change on saved files."""
    project = _open(project_file)
    files = project.stage_inputs()
    target, _, summary = _preview(project, files, change)
    source_revision = revision(files)
    return {
        "project": str(project.file), "target": target, "source_revision": source_revision,
        "preview_id": _preview_id(project, source_revision, change),
        "change": summary,
    }


@_tool
def stage_project_change(
    project_file: str, change: Change, source_revision: str, preview_id: str,
) -> dict[str, Any]:
    """Stage the previewed change in a separate project folder and run applicable KiCad checks."""
    original = _open(project_file)
    files = original.stage_inputs()
    if revision(files) != source_revision:
        raise ValueError("The source revision changed. Preview the change again.")
    if _preview_id(original, source_revision, change) != preview_id:
        raise ValueError("The change does not match the preview")
    target, edited, summary = _preview(original, files, change)
    if original.stage_inputs() != files:
        raise ValueError("Source files changed while preparing the candidate. Preview again.")
    files[target] = edited
    candidate_path = write_candidate(original, files)
    candidate = Project.open(original.workspace, str(candidate_path))
    schematic_exists = candidate_path.with_suffix(".kicad_sch").is_file()
    pcb_exists = candidate_path.with_suffix(".kicad_pcb").is_file()
    checks = ["erc"] if schematic_exists else []
    if pcb_exists:
        checks.append("parity" if schematic_exists else "drc")
    evidence = []
    for check in checks:
        try:
            evidence.append(cli.check(candidate, check, 10, candidate_path.parent))
        except (OSError, ValueError) as exc:
            evidence.append({"check": check, "status": "check_error", "error": str(exc)})
    return {
        "candidate_project": str(candidate_path),
        "source_revision": source_revision,
        "candidate_revision": revision(files),
        "change": summary,
        "checks": evidence,
    }


def main() -> None:
    server.run()


if __name__ == "__main__":
    main()
