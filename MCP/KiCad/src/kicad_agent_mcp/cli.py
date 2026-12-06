from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

from .project import Project


def executable() -> str:
    configured = os.environ.get("KICAD_MCP_CLI")
    path = Path(configured) if configured else None
    if path is not None:
        if path.is_absolute() and path.is_file():
            return str(path)
        raise ValueError("KICAD_MCP_CLI must point to an existing executable by absolute path")
    found = shutil.which("kicad-cli")
    if found is None:
        raise ValueError("Set KICAD_MCP_CLI to the installed kicad-cli executable")
    return found


def invoke(arguments: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            [executable(), *arguments], cwd=cwd, stdin=subprocess.DEVNULL,
            capture_output=True, encoding="utf-8", errors="replace", timeout=120,
            check=False, shell=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError("KiCad CLI timed out after 120 seconds") from exc


def version(workspace: Path) -> str:
    result = invoke(["version"], workspace)
    if result.returncode != 0 or not result.stdout.strip():
        raise ValueError("KiCad CLI could not report its version")
    return result.stdout.strip()


def check(project: Project, kind: str, max_findings: int | None, output_dir: Path | None = None) -> dict:
    is_erc = kind == "erc"
    document = project.document("schematic" if is_erc else "pcb")
    if kind == "parity":
        project.document("schematic")
    arguments = ["sch", "erc"] if is_erc else ["pcb", "drc"]
    if kind == "parity":
        arguments.append("--schematic-parity")
    arguments.extend(["--format", "json", "--severity-all", "--exit-code-violations"])
    before_hash = hashlib.sha256(document.read_bytes()).hexdigest()
    with tempfile.TemporaryDirectory(prefix="kicad-mcp-") as directory:
        output = Path(directory) / "report.json"
        result = invoke([*arguments, "--output", str(output), str(document)], document.parent)
        if result.returncode not in (0, 5) or not output.is_file():
            raise ValueError(f"KiCad {kind} did not produce a report (exit {result.returncode}): "
                             f"{(result.stderr or result.stdout).strip()[-1200:]}")
        raw = output.read_bytes()
    if hashlib.sha256(document.read_bytes()).hexdigest() != before_hash:
        raise ValueError("Saved design file changed during the rule check")
    report = json.loads(raw)
    if not isinstance(report, dict) or not isinstance(report.get("sheets" if is_erc else "violations"), list):
        raise ValueError(f"Unexpected KiCad {kind} JSON report")
    if kind == "parity" and not any(isinstance(report.get(key), list) for key in (
        "schematic_parity", "schematic_parity_violations",
    )):
        raise ValueError("KiCad DRC report does not include schematic parity results")
    findings = []
    for entry in report.get("sheets", []):
        findings.extend(("erc", item, entry.get("path")) for item in entry.get("violations", []))
    for category in ("violations", "unconnected_items", "schematic_parity", "schematic_parity_violations"):
        findings.extend((category, item, None) for item in report.get(category, []))
    counts: dict[str, int] = {}
    for _, item, _ in findings:
        severity = str(item.get("severity", "unknown"))
        counts[severity] = counts.get(severity, 0) + 1
    response = {
        "check": kind,
        "source": "saved_files",
        "file": str(document),
        "file_sha256": before_hash,
        "report_sha256": hashlib.sha256(raw).hexdigest(),
        "kicad_version": report.get("kicad_version"),
        "status": "passed" if result.returncode == 0 and not findings else "findings",
        "exit_code": result.returncode,
        "counts_by_severity": counts,
        "total_findings": len(findings),
        "findings": [
            {"category": category, "sheet": sheet, **item}
            for category, item, sheet in findings[:max_findings]
        ],
        "truncated": max_findings is not None and len(findings) > max_findings,
    }
    if output_dir is not None:
        report_file = output_dir / f"{kind}.json"
        with report_file.open("xb") as output:
            output.write(raw)
        response["report_file"] = str(report_file)
    return response


def export_netlist(project: Project) -> ET.Element:
    schematic = project.document("schematic")
    with tempfile.TemporaryDirectory(prefix="kicad-mcp-") as directory:
        output = Path(directory) / "netlist.xml"
        result = invoke(["sch", "export", "netlist", "--format", "kicadxml",
                         "--output", str(output), str(schematic)], schematic.parent)
        if result.returncode != 0 or not output.is_file():
            raise ValueError(f"KiCad netlist export failed (exit {result.returncode}): "
                             f"{(result.stderr or result.stdout).strip()[-1200:]}")
        try:
            root = ET.parse(output).getroot()
        except ET.ParseError as exc:
            raise ValueError("KiCad produced an invalid XML netlist") from exc
    if root.tag != "export" or root.find("nets") is None:
        raise ValueError("Unexpected KiCad XML netlist format")
    return root


def netlist(project: Project, query: str, limit: int) -> dict:
    root = export_netlist(project)
    nets = root.findall("./nets/net")
    components = root.findall("./components/comp")
    matches = [net for net in nets if query == net.get("name") or any(
        query == node.get("ref") for node in net.findall("node")
    )] if query else nets
    return {
        "source": "saved_schematic_netlist",
        "schematic": str(project.document("schematic")),
        "component_count": len(components),
        "net_count": len(nets),
        "matched_nets": len(matches),
        "nets": [
            {"name": net.get("name"), "endpoint_count": len(nodes),
             "endpoints": [dict(node.attrib) for node in nodes[:limit]]}
            for net in matches[:limit] for nodes in [net.findall("node")]
        ],
    }
