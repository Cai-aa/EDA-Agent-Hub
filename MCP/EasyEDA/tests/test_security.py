from pathlib import Path
from dataclasses import replace
import asyncio
import os
import pytest
from easyeda_agent_mcp.models import EdaError, Endpoint
from easyeda_agent_mcp.operations import OPERATIONS, Effect, guard
from easyeda_agent_mcp.persistence import save_and_verify
from easyeda_agent_mcp.security import within, safe_text, redact, bounded_result
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.session import Sessions


@pytest.mark.parametrize("value", ["../outside", "x/../file", "\\\\server\\share\\test", "//server/share", "x:stream", "file\x00name"])
def test_escape_rejected(tmp_path, value):
    with pytest.raises(EdaError) as error:
        within(value, tmp_path)
    assert error.value.code == "PATH_ESCAPE"


def test_absolute_outside(tmp_path):
    with pytest.raises(EdaError):
        within(tmp_path.parent, tmp_path)


def test_links_rejected(tmp_path):
    outside = tmp_path / "real"
    outside.mkdir()
    link = tmp_path / "link"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except OSError:
        if os.name != "nt":
            pytest.skip("Host forbids symlinks")
        import subprocess
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, check=True)
    with pytest.raises(EdaError) as error:
        within(link, tmp_path)
    assert error.value.code == "PATH_ESCAPE"


@pytest.mark.parametrize("name", [name for name, operation in OPERATIONS.items()
                                  if operation.effect not in {Effect.READ, Effect.BIND, Effect.ARTIFACT_WRITE}])
def test_every_mutating_effect_refused_even_with_confirmation(name):
    with pytest.raises(EdaError) as error:
        guard(name, confirm=True)
    assert error.value.code == "READ_ONLY_MODE"


def test_artifact_write_effect_is_distinct_from_design_mutation():
    op = guard("build_fabrication_package", mode="read_only")
    assert op.effect is Effect.ARTIFACT_WRITE


def test_persistence_closed():
    with pytest.raises(EdaError) as error:
        save_and_verify(confirm=True)
    assert error.value.code == "READ_ONLY_MODE"


def test_no_unknown_operations():
    with pytest.raises(EdaError) as error:
        guard("eval")
    assert error.value.code == "UNSUPPORTED_CAPABILITY"


def test_no_implicit_workspace_and_mode(monkeypatch):
    monkeypatch.delenv("EASYEDA_MCP_WORKSPACE", raising=False)
    with pytest.raises(EdaError):
        Settings.from_environment().require_workspace()
    monkeypatch.setenv("EASYEDA_MCP_MODE", "controlled_write")
    assert Settings.from_environment().mode == "controlled_write"
    monkeypatch.setenv("EASYEDA_MCP_MODE", "arbitrary_write")
    with pytest.raises(EdaError) as error:
        Settings.from_environment()
    assert error.value.code == "READ_ONLY_MODE"


@pytest.mark.parametrize("text", ["--help", "; rm -rf /", "$(evil)", "x\n--eval", "x" * 129])
def test_docs_data_not_argv(text):
    with pytest.raises(EdaError):
        safe_text(text)


def test_redaction_and_size():
    assert "sensitive" not in redact('token=sensitive password=sensitive Authorization: Bearer sensitive "token": "sensitive"')
    with pytest.raises(EdaError) as error:
        bounded_result({"x": "a" * 100}, 20)
    assert error.value.code == "RESULT_TOO_LARGE"


def test_strict_endpoint():
    with pytest.raises(ValueError):
        Endpoint(page="a", component="c", pin="1", unit="1", js="evil")


def test_ambiguous_bind_and_epoch(settings):
    async def scenario():
        manager = Sessions(settings)
        listing = await manager.list_sessions()
        session_id = listing["sessions"][0]["session_id"]
        with pytest.raises(EdaError) as error:
            await manager.bind(None, None)
        assert error.value.code == "AMBIGUOUS_SESSION"
        docs = await manager.list_documents(session_id)
        binding = await manager.bind(session_id, docs["documents"][0]["document_id"])
        with pytest.raises(EdaError) as error:
            await manager.bind(session_id, docs["documents"][0]["document_id"], "wrong-project")
        assert error.value.code == "TARGET_MISMATCH"
        manager.epoch = "new-connection"
        with pytest.raises(EdaError) as error:
            manager.target(binding["binding_id"])
        assert error.value.code == "TARGET_MISMATCH"
    asyncio.run(scenario())
