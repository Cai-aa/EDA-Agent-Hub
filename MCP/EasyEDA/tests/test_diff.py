import json
import shutil
from unittest.mock import patch
import pytest
from easyeda_agent_mcp.diff import compare_designs
from easyeda_agent_mcp.models import EdaError


def duplicate(workspace):
    path = workspace / "after.eprj3"
    shutil.copytree(workspace / "minimal.eprj3", path)
    return path


def edit_lines(path, callback):
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    callback(lines)
    path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")


def test_reorder_no_semantic_noise(settings, workspace):
    path = duplicate(workspace)
    def reorder(lines):
        lines[1:5] = list(reversed(lines[1:5]))
        lines[6:] = list(reversed(lines[6:]))
    edit_lines(path / "main.esch2", reorder)
    result = compare_designs("minimal.eprj3", "after.eprj3", settings)
    assert result["before_revision"] != result["after_revision"]
    assert result["changes"] == []
    assert result["authoritative"] is False


def test_property_geometry_and_declared_network(settings, workspace):
    path = duplicate(workspace)
    def mutate(lines):
        lines[1][1]["properties"]["value"] = "22k"
        lines[1][1]["x"] = "30.4"
        lines[2][1]["net"] = "WRONG"
    edit_lines(path / "main.esch2", mutate)
    result = compare_designs("minimal.eprj3", "after.eprj3", settings)
    assert {c["change"] for c in result["changes"]} == {"properties", "geometry", "static_declared_network"}


def test_units_equivalent(settings, workspace):
    path = duplicate(workspace)
    def convert(lines):
        lines[1][1].update(x="1000", unit="mil")
    edit_lines(path / "main.esch2", convert)
    assert compare_designs("minimal.eprj3", "after.eprj3", settings)["changes"] == []


def test_entity_add_remove(settings, workspace):
    path = duplicate(workspace)
    def mutate(lines):
        lines.pop(3)
        lines.append(["COMPONENT", {"id": "c-new", "reference": "C1"}])
    edit_lines(path / "main.esch2", mutate)
    result = compare_designs("minimal.eprj3", "after.eprj3", settings)
    assert {c["change"] for c in result["changes"]} == {"added", "removed"}


def test_fallback_identity_and_ambiguous(settings, workspace):
    path = duplicate(workspace)
    def mutate(lines):
        lines[1][1]["id"] = "different-stable-id"
    edit_lines(path / "main.esch2", mutate)
    assert compare_designs("minimal.eprj3", "after.eprj3", settings)["changes"] == []
    def ambiguous(lines):
        lines.insert(2, ["COMPONENT", {"id": "another", "reference": "R1", "unit_id": "1"}])
    edit_lines(path / "main.esch2", ambiguous)
    result = compare_designs("minimal.eprj3", "after.eprj3", settings)
    assert result["status"] == "ambiguous" and result["ambiguities"]
    assert not result["complete"]


def test_opaque_reorder_and_change(settings, workspace):
    with (workspace / "minimal.eprj3/main.esch2").open("a", encoding="utf-8") as stream:
        stream.write('["UNKNOWN",{"id":"u1","x":"a"}]\n["UNKNOWN",{"id":"u2","x":"b"}]\n')
    path = duplicate(workspace)
    def reorder(lines):
        lines[-2:] = list(reversed(lines[-2:]))
    edit_lines(path / "main.esch2", reorder)
    assert compare_designs("minimal.eprj3", "after.eprj3", settings)["changes"] == []
    def change(lines):
        lines[-1][1]["x"] = "changed"
    edit_lines(path / "main.esch2", change)
    result = compare_designs("minimal.eprj3", "after.eprj3", settings)
    assert result["changes"][0]["change"] == "opaque" and not result["complete"]


def test_compare_combined_revision_guard(settings, workspace):
    duplicate(workspace)
    from easyeda_agent_mcp.eprj3.index import load_project
    def mutate(value, options):
        snapshot = load_project(value, options)
        if value == "after.eprj3":
            with (workspace / "minimal.eprj3/main.esch2").open("a", encoding="utf-8") as stream:
                stream.write('["FUTURE",{}]\n')
        return snapshot
    with patch("easyeda_agent_mcp.diff.load_project", side_effect=mutate):
        with pytest.raises(EdaError) as error:
            compare_designs("minimal.eprj3", "after.eprj3", settings)
    assert error.value.code == "SOURCE_CHANGED"
