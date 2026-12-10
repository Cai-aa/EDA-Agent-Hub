from pathlib import Path
from unittest.mock import patch
import importlib.util
import pytest
from easyeda_agent_mcp.models import EdaError
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports.native_cli import NativeCLI


@pytest.mark.parametrize("build", ["3.2.186", "4.1.69", "unverified", "", "not-a-version"])
def test_legacy_or_unknown_build_never_executes_even_help(build):
    cli = NativeCLI(Settings())
    cli._installation = {"exe": "lceda-pro.exe", "build": build}
    with patch.object(cli, "_run", side_effect=AssertionError("must not launch")):
        with pytest.raises(EdaError) as error:
            cli.help()
    assert error.value.code == "UNSUPPORTED_CAPABILITY"
    assert "no process launched" in str(error.value)


@pytest.mark.parametrize("symbol", ["../../secret", "/etc/passwd", "eda/../../file", "x y", "--help"])
def test_doc_symbols_are_not_paths_or_options(symbol):
    with pytest.raises(EdaError) as error:
        NativeCLI(Settings()).doc(symbol)
    assert error.value.code == "INVALID_ARGUMENT"


def test_macos_bundle_identity_from_passive_metadata(tmp_path):
    import plistlib
    from easyeda_agent_mcp.environment import executable_product
    contents = tmp_path / "JLCEDA Pro.app/Contents"
    binary = contents / "MacOS/OfficialBundleBinary"
    binary.parent.mkdir(parents=True)
    binary.write_bytes(b"self-owned-metadata-test")
    (contents / "Info.plist").write_bytes(plistlib.dumps({"CFBundleExecutable": binary.name, "CFBundleShortVersionString": "4.1.118"}))
    with patch("easyeda_agent_mcp.environment.platform.system", return_value="Darwin"):
        assert executable_product(binary) == "JLCEDA Pro"
        assert executable_product(binary.parent / "UnknownBinary") is None


def test_not_installed_probe_is_honest():
    path = Path(__file__).parents[1] / "probe_environment.py"
    spec = importlib.util.spec_from_file_location("easyeda_probe_script", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    with patch.object(module, "detect_environment", return_value={"status": "not_installed", "installations": []}), \
            patch.object(module, "NativeCLI", side_effect=AssertionError("no client launch")):
        report = module.probe(Settings())
    assert report["status"] == "not_installed"
    assert report["probe"]["build"] == "unverified"
    assert report["native_live"] == "unverified"
    assert report["gateway"] == "unverified_v2"
