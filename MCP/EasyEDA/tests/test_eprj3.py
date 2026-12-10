from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch
import pytest
from easyeda_agent_mcp.eprj3.index import load_project
from easyeda_agent_mcp.models import EdaError


def test_legal_segments_and_units(settings):
    snapshot = load_project("minimal.eprj3", settings)
    assert len(snapshot.documents) == 4
    assert snapshot.complete
    assert snapshot.summary()["authoritative"] is False
    assert snapshot.summary()["native_check"] == "unavailable"
    pad = next(e for e in snapshot.entities if e["kind"] == "PAD")
    assert pad["geometry"]["x"] == "25.4"
    assert pad["geometry"]["unit"] == "mm"
    c1 = [e for e in snapshot.entities if e["kind"] == "COMPONENT"]
    assert len(c1) == 2 and c1[0]["scope"] != c1[1]["scope"]


def test_unknown_and_positional_preserved(settings, workspace):
    path = workspace / "minimal.eprj3/main.esch2"
    with path.open("a", encoding="utf-8") as stream:
        stream.write('["FUTURE", {"id":"unknown", "data":[1,2,3]}]\n')
        stream.write('["COMPONENT", "positional-id", 0, 1, 2]\n')
    snapshot = load_project("minimal.eprj3", settings)
    assert not snapshot.complete
    opaque = [r for r in snapshot.records if r.opaque]
    assert opaque[0].raw[1]["data"] == [1, 2, 3]
    assert opaque[0].line and opaque[0].sha256
    assert opaque[1].raw[1] == "positional-id"


@pytest.mark.parametrize("line", ['["PIN", {', 'not json', '["PIN",{"id":"p1","id":"p2"}]',
                                 '["PIN",{"id":2}]', '["PIN",{"x":NaN}]', '{}'])
def test_malformed_records(settings, workspace, line):
    with (workspace / "minimal.eprj3/main.esch2").open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
    with pytest.raises(EdaError) as error:
        load_project("minimal.eprj3", settings)
    assert error.value.code == "CHECK_ERROR"


def test_duplicate_id_same_scope(settings, workspace):
    path = workspace / "minimal.eprj3/main.esch2"
    with path.open("a", encoding="utf-8") as stream:
        stream.write('["PIN",{"id":"p1","component":"c2","pin":"2"}]\n')
    with pytest.raises(EdaError, match="Duplicate entity ID"):
        load_project("minimal.eprj3", settings)


@pytest.mark.parametrize("setting,value", [("max_line_bytes", 30), ("max_file_bytes", 30),
                                           ("max_records", 2), ("max_files", 1),
                                           ("max_depth", 1), ("max_total_bytes", 10)])
def test_limits(settings, setting, value):
    with pytest.raises(EdaError) as error:
        load_project("minimal.eprj3", replace(settings, **{setting: value}))
    assert error.value.code == "RESULT_TOO_LARGE"


def test_source_change_during_read(settings, workspace):
    from easyeda_agent_mcp.eprj3.records import read_records
    def mutate(path, root, options):
        yield from read_records(path, root, options)
        if path.name == "main.esch2":
            with path.open("a", encoding="utf-8") as stream:
                stream.write('["FUTURE",{}]\n')
    with patch("easyeda_agent_mcp.eprj3.index.read_records", side_effect=mutate):
        with pytest.raises(EdaError) as error:
            load_project("minimal.eprj3", settings)
    assert error.value.code == "SOURCE_CHANGED"


def test_manifest_addition_during_read(settings, workspace):
    from easyeda_agent_mcp.eprj3.records import read_records
    def mutate(path, root, options):
        yield from read_records(path, root, options)
        (root / "added.txt").write_text("new", encoding="utf-8")
    with patch("easyeda_agent_mcp.eprj3.index.read_records", side_effect=mutate):
        with pytest.raises(EdaError) as error:
            load_project("minimal.eprj3", settings)
    assert error.value.code == "SOURCE_CHANGED"


def test_header_required(settings, workspace):
    (workspace / "minimal.eprj3/main.esch2").write_text('["PIN",{"id":"p1"}]\n', encoding="utf-8")
    with pytest.raises(EdaError, match="before DOCHEAD"):
        load_project("minimal.eprj3", settings)


def test_unknown_coordinate_unit_not_guessed(settings, workspace):
    path = workspace / "minimal.eprj3/board.epcb2"
    path.write_text(path.read_text(encoding="utf-8").replace('"mil"', '"raw"'), encoding="utf-8")
    snapshot = load_project("minimal.eprj3", settings)
    assert not snapshot.complete
    pad = next(e for e in snapshot.entities if e["kind"] == "PAD")
    assert pad["geometry"]["x"] == "1000"


@pytest.mark.parametrize("coordinate", ["1e999999999", "1e-99999999", "NaN", "Infinity", "1" * 60])
def test_coordinate_expansion_is_bounded(settings, workspace, coordinate):
    path = workspace / "minimal.eprj3/board.epcb2"
    path.write_text(path.read_text(encoding="utf-8").replace('"1000"', json.dumps(coordinate)), encoding="utf-8")
    with pytest.raises(EdaError) as error:
        load_project("minimal.eprj3", settings)
    assert error.value.code == "CHECK_ERROR"


def test_extreme_nesting_is_bounded_before_semantics(settings, workspace):
    path = workspace / "minimal.eprj3/main.esch2"
    with path.open("a", encoding="utf-8") as stream:
        stream.write('["FUTURE",' + '[' * 2000 + '0' + ']' * 2000 + ']\n')
    with pytest.raises(EdaError) as error:
        load_project("minimal.eprj3", settings)
    assert error.value.code == "RESULT_TOO_LARGE"


def test_unknown_origin_is_incomplete(settings, workspace):
    path = workspace / "minimal.eprj3/board.epcb2"
    lines = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    del lines[1][1]["origin"]
    path.write_text("\n".join(json.dumps(line) for line in lines), encoding="utf-8")
    assert load_project("minimal.eprj3", settings).complete is False


def test_project_bytes_unchanged(settings, workspace):
    from easyeda_agent_mcp.project import manifest
    before = manifest(workspace / "minimal.eprj3", settings)
    load_project("minimal.eprj3", settings)
    after = manifest(workspace / "minimal.eprj3", settings)
    assert before == after
