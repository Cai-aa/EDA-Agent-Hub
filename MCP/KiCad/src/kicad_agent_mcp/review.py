"""Review saved designs using native KiCad checks and exported pin memberships."""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from . import cli
from .project import Project, revision
from .sexpr import parse

Endpoint = tuple[str, str]
PinNets = dict[Endpoint, tuple[str, ...]]
ReviewScope = Literal["project", "schematic"]


class PinExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reference: str = Field(min_length=1, max_length=128)
    pin: str = Field(min_length=1, max_length=128)
    expected_net: str = Field(min_length=1, max_length=512)


def saved_inputs(project: Project, scope: ReviewScope) -> dict[str, bytes]:
    # Use KiCad sheet paths to track every local sheet involved in the native checks.
    root = project.file.parent
    tracked: dict[str, bytes] = {project.file.name: project.file.read_bytes()}
    rule_paths = [root / "sym-lib-table"]
    if scope == "project":
        board = project.document("pcb")
        tracked[board.name] = board.read_bytes()
        rule_paths.extend([project.file.with_suffix(".kicad_dru"), root / "fp-lib-table"])
    for path in rule_paths:
        if os.path.lexists(path):
            if not path.is_file() or not path.resolve().is_relative_to(project.workspace):
                raise ValueError(f"Project input is not a file inside the workspace: {path.name}")
            tracked[path.name] = path.read_bytes()

    pending = [project.document("schematic")]
    while pending:
        path = pending.pop().resolve(strict=True)
        if not path.is_relative_to(project.workspace) or path.suffix.lower() != ".kicad_sch":
            raise ValueError("A schematic sheet is not a .kicad_sch file inside the workspace")
        name = Path(os.path.relpath(path, root)).as_posix()
        if name in tracked:
            continue
        data = path.read_bytes()
        tracked[name] = data
        schematic = parse(data.decode("utf-8"), "kicad_sch")
        for sheet in schematic.forms("sheet"):
            files = [field.atom(2).value for field in sheet.forms("property")
                     if field.atom(1).value.casefold().replace(" ", "") == "sheetfile"]
            if len(files) != 1 or not files[0]:
                raise ValueError(f"Cannot identify a child sheet filename in {name}")
            filename = files[0].replace("${KIPRJMOD}", str(root))
            if "${" in filename:
                raise ValueError(f"Cannot track child sheet path containing a variable in {name}")
            pending.append(path.parent / filename)
    return tracked


def _pin_nets(root: ET.Element) -> PinNets:
    memberships: dict[Endpoint, set[str]] = defaultdict(set)
    for net in root.findall("./nets/net"):
        name = net.get("name")
        for node in net.findall("node"):
            reference, pin = node.get("ref"), node.get("pin")
            if not name or not reference or not pin:
                raise ValueError("KiCad XML netlist contains an incomplete pin membership")
            memberships[(reference, pin)].add(name)
    return {endpoint: tuple(sorted(names)) for endpoint, names in memberships.items()}


def _pin_review(root: ET.Element, expectations: list[PinExpectation]) -> list[dict]:
    memberships = _pin_nets(root)
    references = Counter(item.get("ref") for item in root.findall("./components/comp"))
    outcomes = []
    for expectation in expectations:
        nets = list(memberships.get((expectation.reference, expectation.pin), ()))
        if len(nets) > 1 or references[expectation.reference] > 1:
            status = "ambiguous_endpoint"
        elif not nets:
            status = "missing_endpoint"
        else:
            status = "matched" if nets[0] == expectation.expected_net else "wrong_net"
        outcomes.append({**expectation.model_dump(), "actual_nets": nets, "status": status})
    return outcomes


def review_design(
    project: Project, scope: ReviewScope, expectations: list[PinExpectation], finding_limit: int,
) -> dict:
    if len({(item.reference, item.pin) for item in expectations}) != len(expectations):
        raise ValueError("Provide one expected net per reference and pin")
    before = saved_inputs(project, scope)
    native_checks = []
    for kind in ("erc", "parity") if scope == "project" else ("erc",):
        try:
            native_checks.append(cli.check(project, kind, finding_limit))
        except (OSError, ValueError) as exc:
            native_checks.append({"check": kind, "status": "check_error", "error": str(exc)})

    outcomes = []
    netlist_error = None
    if expectations:
        try:
            outcomes = _pin_review(cli.export_netlist(project), expectations)
        except (OSError, ValueError) as exc:
            netlist_error = str(exc)
    if saved_inputs(project, scope) != before:
        raise ValueError("Saved project inputs changed during review. Review the latest revision again.")

    status = "passed"
    if netlist_error is not None or any(check["status"] == "check_error" for check in native_checks):
        status = "check_error"
    elif any(check["status"] != "passed" for check in native_checks) or any(
            item["status"] != "matched" for item in outcomes):
        status = "findings"
    return {
        "project": str(project.file),
        "source": "saved_files",
        "scope": scope,
        "source_revision": revision(before),
        "tracked_file_count": len(before),
        "status": status,
        "native_checks": native_checks,
        "pin_expectation_count": len(expectations),
        "pin_checks": outcomes,
        "netlist_error": netlist_error,
    }


def compare_connectivity(base: Project, candidate: Project, offset: int, limit: int) -> dict:
    base_inputs = saved_inputs(base, "schematic")
    candidate_inputs = saved_inputs(candidate, "schematic")
    old = _pin_nets(cli.export_netlist(base))
    new = _pin_nets(cli.export_netlist(candidate))
    if saved_inputs(base, "schematic") != base_inputs or saved_inputs(candidate, "schematic") != candidate_inputs:
        raise ValueError("Saved schematic inputs changed during comparison. Compare again.")

    changes = []
    counts: Counter[str] = Counter()
    for endpoint in sorted(old.keys() | new.keys()):
        before, after = old.get(endpoint, ()), new.get(endpoint, ())
        if before == after:
            continue
        if not before:
            kind = "added_endpoint"
        elif not after:
            kind = "removed_endpoint"
        else:
            kind = "changed_nets"
        reference, pin = endpoint
        changes.append({
            "reference": reference, "pin": pin, "kind": kind,
            "before_nets": list(before), "after_nets": list(after),
        })
        counts[kind] += 1
    return {
        "source": "saved_schematic_netlists",
        "baseline_project": str(base.file),
        "candidate_project": str(candidate.file),
        "baseline_revision": revision(base_inputs),
        "candidate_revision": revision(candidate_inputs),
        "total_changes": len(changes),
        "counts_by_kind": dict(counts),
        "changes": changes[offset:offset + limit],
        "next_offset": offset + limit if offset + limit < len(changes) else None,
    }
