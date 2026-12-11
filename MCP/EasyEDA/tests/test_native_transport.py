import asyncio
import json
from pathlib import Path
import sys
from unittest.mock import patch, AsyncMock
import pytest
from easyeda_agent_mcp.environment import detect_environment
from easyeda_agent_mcp.models import EdaError, Target
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports.native_cli import NativeCLI, run_bounded
from easyeda_agent_mcp.transports.child_mcp import ChildMCPTransport, checked_payload, PROFILE


@pytest.mark.parametrize("name", ["easyeda.exe", "node.exe", "cmd.exe", "lceda-pro.cmd"])
def test_third_party_cli_never_executed(tmp_path, name):
    path = tmp_path / name
    path.write_bytes(b"fake")
    with pytest.raises(EdaError) as error:
        detect_environment(Settings(cli=str(path)))
    assert error.value.code == "INVALID_CLI"


def test_missing_official_client(tmp_path):
    with patch("easyeda_agent_mcp.environment.candidates", return_value=[]):
        result = detect_environment(Settings(workspace=tmp_path))
    assert result["status"] == "not_installed" and result["installations"] == []


def test_explicit_priority_and_product_hash(tmp_path):
    path = tmp_path / "lceda-pro.exe"
    path.write_bytes(b"self-owned-test-only")
    with patch("easyeda_agent_mcp.environment.candidates", side_effect=AssertionError("must not search")):
        result = detect_environment(Settings(cli=str(path)))
    assert result["installations"][0]["product"] == "JLCEDA Pro"
    assert len(result["installations"][0]["exe_sha256"]) == 64


def test_three_stage_probe_no_mcp_or_write(tmp_path):
    path = tmp_path / "easyeda-pro.exe"
    path.write_bytes(b"self-owned-test-only")
    cli = NativeCLI(Settings(cli=str(path), cache_root=tmp_path / "cache"))
    cli._installation = {"exe": str(path), "product": "EasyEDA Pro", "build": "4.1.118", "exe_sha256": "self-owned"}
    calls = []
    def run(exe, args, **kwargs):
        calls.append(args)
        if args == ["--help"]:
            return "EasyEDA Pro V4.1.118\n --search <query>\n --mcp\n doc Documentation\n"
        if args == ["--mcp", "--help"]:
            return "Usage: lceda-pro --mcp stdio"
        if args == ["doc", "--help"]:
            return " api API docs\n format Format docs\n"
        if args[-1] == "--help":
            return f"Usage: doc {args[1]} <symbol>"
        return "bounded documentation"
    with patch("easyeda_agent_mcp.transports.native_cli.run_bounded", side_effect=run):
        report = cli.probe()
    assert report["build"] == "4.1.118"
    assert report["native_netlist"] == "unverified"
    assert all(stage["status"] == "available" for stage in report["stages"].values())
    assert ["--mcp"] not in calls
    assert list((tmp_path / "cache").glob("*/probe.json"))
    assert len(report["cache_partition"]) == 64


def test_unverified_command_syntax_fails_closed():
    cli = NativeCLI(Settings())
    cli._help = "--search maybe; doc maybe"
    with pytest.raises(EdaError) as error:
        cli.search("netlist")
    assert error.value.code == "UNSUPPORTED_CAPABILITY"


@pytest.mark.parametrize("payload", [{"isError": True}, {"structuredContent": {"ok": True, "nested": {"success": False}}},
                                     {"structuredContent": {"status": "pending", "task_id": "123"}},
                                     {"content": [{"type": "text", "text": "not json"}]}])
def test_nested_failure_and_pending_not_success(payload):
    with pytest.raises(EdaError) as error:
        checked_payload(payload)
    assert error.value.code == "CHECK_ERROR"


def test_bounded_subprocess_timeout_malformed_and_exit():
    assert run_bounded(sys.executable, ["-c", "print('ok')"], timeout=5, maximum=100).strip() == "ok"
    with pytest.raises(EdaError, match="deadline"):
        run_bounded(sys.executable, ["-c", "import time;time.sleep(3)"], timeout=0.1, maximum=100)
    with pytest.raises(EdaError) as error:
        run_bounded(sys.executable, ["-c", "print('x'*20000)"], timeout=5, maximum=100)
    assert error.value.code == "RESULT_TOO_LARGE"
    with pytest.raises(EdaError, match="nonzero"):
        run_bounded(sys.executable, ["-c", "raise SystemExit(2)"], timeout=5, maximum=100)


def test_no_native_launch_by_default():
    async def scenario():
        transport = ChildMCPTransport(Settings())
        with pytest.raises(EdaError, match="explicit"):
            await transport.connect()
        with pytest.raises(EdaError) as error:
            await transport.call("apply_change", {})
        assert error.value.code == "READ_ONLY_MODE"
        with pytest.raises(EdaError):
            await transport.call("eval", {"code": "malicious"})
    asyncio.run(scenario())


def test_native_target_readback_and_epoch():
    async def scenario():
        transport = ChildMCPTransport(Settings())
        target = Target(project_id="p", document_id="d", session_id="s", connection_epoch=transport.epoch, transport="native")
        async def wrong(*args):
            return {"target": {"document_id": "wrong"}, "revision": "1", "complete": True}
        transport.connect = AsyncMock()
        transport.vendor_profile = True
        transport._vendor_read = wrong
        with pytest.raises(EdaError) as error:
            await transport.read("inspect_document", target, {})
        assert error.value.code == "TARGET_MISMATCH"
        transport.epoch = "reconnected"
        with pytest.raises(EdaError) as error:
            await transport.read("inspect_document", target, {})
        assert error.value.code == "TARGET_MISMATCH"
    asyncio.run(scenario())


def test_child_real_jsonrpc_handshake_and_fixed_whitelist(tmp_path):
    # This is a self-owned fake upstream, not a live EDA compatibility claim.
    fixture = Path(__file__).parent / "fake_native.py"
    async def scenario():
        original = asyncio.create_subprocess_exec
        transport = ChildMCPTransport(Settings(native_mcp=True, timeout=5))
        transport.cli._installation = {"exe": str(tmp_path / "lceda-pro.exe"), "build": "4.1.128"}
        transport.cli._help = "--mcp"
        async def spawn(*args, **kwargs):
            assert args == (str(tmp_path / "lceda-pro.exe"), "--mcp", "stdio")
            return await original(sys.executable, str(fixture), **kwargs)
        with patch("asyncio.create_subprocess_exec", side_effect=spawn):
            try:
                result = await transport.list_sessions()
                assert result["sessions"][0]["session_id"] == "fake-session"
                assert transport.tools == PROFILE
                docs = await transport.list_documents("fake-session")
                assert docs["documents"][0]["document_id"] == "fake-page"
                assert docs["project_id"] == "fake-project"
            finally:
                await transport.close()
    asyncio.run(scenario())


def test_child_frame_limit(tmp_path):
    script = tmp_path / "oversize.py"
    script.write_text("import sys\nsys.stdin.readline()\nprint('x'*3000, flush=True)\n", encoding="utf-8")
    async def scenario():
        transport = ChildMCPTransport(Settings(max_result_bytes=500, timeout=5))
        transport.process = await asyncio.create_subprocess_exec(sys.executable, str(script),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, limit=501)
        try:
            with pytest.raises(EdaError) as error:
                await transport._request("initialize", {})
            assert error.value.code == "RESULT_TOO_LARGE"
        finally:
            await transport.close()
    asyncio.run(scenario())
