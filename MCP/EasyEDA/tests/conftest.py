from pathlib import Path
import shutil
import pytest
from easyeda_agent_mcp.settings import Settings


@pytest.fixture
def workspace(tmp_path):
    target = tmp_path / "minimal.eprj3"
    shutil.copytree(Path(__file__).parent / "fixtures/minimal.eprj3", target)
    return tmp_path


@pytest.fixture
def settings(workspace):
    return Settings(workspace=workspace)
