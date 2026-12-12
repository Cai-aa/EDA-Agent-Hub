"""Unit and real-Node-Bridge protocol tests for the EasyEDA V2 Gateway track.

All tests run without a real EasyEDA desktop or web client. The real-bridge
tests spawn `MCP/EasyEDA/bridge/server.mjs` and connect a self-owned RFC 6455
simulator (`tests/fake_gateway_ext.mjs`) of `easyeda/eext-run-api-gateway`.
These tests verify our loopback bridge protocol, security boundaries, and
read-only domain semantics; they are NOT a live real-host V3.2+/web claim.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from unittest.mock import patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import pytest

from easyeda_agent_mcp import server
from easyeda_agent_mcp.models import EdaError, PinExpectation, Target
from easyeda_agent_mcp.persistence import ApplyRequest, ChangeManager, ChangeOperation
from easyeda_agent_mcp.review import review_delta, review_pcb_delta
from easyeda_agent_mcp.session import Sessions
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports import gateway as gw
from easyeda_agent_mcp.transports import gateway_templates as tpl

EASYEDA_ROOT = Path(__file__).resolve().parents[1]
BRIDGE_SCRIPT = EASYEDA_ROOT / "bridge" / "server.mjs"
FAKE_EXT_SCRIPT = Path(__file__).resolve().parent / "fake_gateway_ext.mjs"


def _node_available() -> bool:
    found = shutil.which("node")
    if not found:
        return False
    try:
        res = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=5, check=False)
        m = gw.NODE_VERSION_RE.match((res.stdout or "").strip())
        return res.returncode == 0 and m is not None and int(m.group(1)) >= 20
    except OSError:
        return False


HAS_NODE_20 = _node_available()


def _find_free_gateway_port(start: int = 49620, end: int = 49629) -> int | None:
    for port in range(start, end + 1):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    return None


def _ws_masked_frame(opcode: int, payload: bytes, *, masked: bool = True) -> bytes:
    length = len(payload)
    mask_bit = 0x80 if masked else 0x00
    if length < 126:
        header = bytes([0x80 | opcode, mask_bit | length])
    elif length <= 0xFFFF:
        header = struct.pack("!BBH", 0x80 | opcode, mask_bit | 126, length)
    else:
        header = struct.pack("!BBQ", 0x80 | opcode, mask_bit | 127, length)
    if not masked:
        return header + payload
    key = os.urandom(4)
    masked_bytes = bytes(b ^ key[i & 3] for i, b in enumerate(payload))
    return header + key + masked_bytes


def _ws_read_frame(sock: socket.socket) -> tuple[int, bytes]:
    hdr = b""
    while len(hdr) < 2:
        chunk = sock.recv(2 - len(hdr))
        if not chunk:
            return 0x8, b""
        hdr += chunk
    opcode = hdr[0] & 0x0F
    length = hdr[1] & 0x7F
    if length == 126:
        length = struct.unpack("!H", sock.recv(2))[0]
    elif length == 127:
        length = struct.unpack("!Q", sock.recv(8))[0]
    body = b""
    while len(body) < length:
        chunk = sock.recv(length - len(body))
        if not chunk:
            break
        body += chunk
    return opcode, body


def _ws_raw_connect(port: int, path: str = "/eda", *, origin: str | None = None, host: str | None = None) -> tuple[socket.socket, str]:
    sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host or f'127.0.0.1:{port}'}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Version: 13",
    ]
    if origin is not None:
        lines.append(f"Origin: {origin}")
    sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
    resp = b""
    while b"\r\n\r\n" not in resp:
        chunk = sock.recv(4096)
        if not chunk:
            break
        resp += chunk
    header_text = resp.split(b"\r\n\r\n", 1)[0].decode("utf-8", errors="replace")
    return sock, header_text


def _tool_payload(result):
    assert not result.is_error, result
    value = result.structured_content
    if value is None:
        value = json.loads(result.content[0].text)
    if set(value) == {"result"} and isinstance(value["result"], dict):
        value = value["result"]
    return value


def _start_real_bridge(*, token: str, port: int | None = None, extra_env: dict[str, str] | None = None) -> tuple[subprocess.Popen, dict]:
    env = dict(os.environ)
    env["EASYEDA_MCP_GATEWAY_TOKEN"] = token
    env["EASYEDA_MCP_GATEWAY_HOST"] = "127.0.0.1"
    if port is not None:
        env["EASYEDA_MCP_GATEWAY_PORT"] = str(port)
    else:
        env.pop("EASYEDA_MCP_GATEWAY_PORT", None)
    if extra_env:
        env.update(extra_env)
    proc = subprocess.Popen(
        [shutil.which("node"), str(BRIDGE_SCRIPT), "--exit-on-stdin-eof"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
        text=True,
    )
    line = proc.stdout.readline()
    if not line:
        err = proc.stderr.read()
        proc.kill()
        raise AssertionError(f"Bridge failed to start: {err}")
    ready = json.loads(line)
    assert ready["event"] == "ready"
    assert ready["service"] == "easyeda-bridge"
    assert ready["host"] == "127.0.0.1"
    return proc, ready


def _start_fake_ext(port: int, window_id: str, active_kind: str = "SCH_PAGE", mode: str = "v4", project_id: str = "gw-project-1") -> subprocess.Popen:
    proc = subprocess.Popen(
        [shutil.which("node"), str(FAKE_EXT_SCRIPT), str(port), window_id, active_kind, mode, project_id],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    line = proc.stdout.readline()
    if not line:
        err = proc.stderr.read()
        proc.kill()
        raise AssertionError(f"Fake extension failed to connect: {err}")
    info = json.loads(line)
    assert info["event"] == "connected"
    assert info["windowId"] == window_id
    return proc


def _stop_proc(proc: subprocess.Popen | None) -> None:
    if proc is None:
        return
    try:
        if proc.stdin:
            proc.stdin.close()
    except Exception:
        pass
    try:
        proc.wait(timeout=3.0)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2.0)


# ---------------------------------------------------------------------------
# 1. Configuration, SSRF, Launcher Security & Template Compilation Unit Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://127.0.0.1:49620",
        "http://0.0.0.0:49620",
        "http://127.0.0.2:49620",
        "http://192.168.1.10:49620",
        "http://169.254.169.254:80",
        "http://evil.example:49620",
        "http://[::1]:49620",
        "http://user:pass@127.0.0.1:49620",
        "http://127.0.0.1:49620/execute",
        "http://127.0.0.1:49620?x=1",
        "http://127.0.0.1",
        "ws://127.0.0.1:49620/eda",
        "file:///etc/passwd",
        "",
    ],
)
def test_gateway_url_rejects_non_loopback_ssrf(bad_url):
    with pytest.raises(EdaError) as exc:
        gw.validate_gateway_url(bad_url)
    assert exc.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "good_url,expected",
    [
        ("http://127.0.0.1:49620", ("127.0.0.1", 49620, "http://127.0.0.1:49620")),
        ("http://localhost:49625/", ("localhost", 49625, "http://localhost:49625")),
    ],
)
def test_gateway_url_accepts_strict_loopback(good_url, expected):
    assert gw.validate_gateway_url(good_url) == expected


def test_settings_gateway_env_and_port_bounds(monkeypatch):
    monkeypatch.setenv("EASYEDA_MCP_TRANSPORT", "gateway")
    monkeypatch.setenv("EASYEDA_MCP_GATEWAY_PORT", "49623")
    monkeypatch.setenv("EASYEDA_MCP_GATEWAY_SPAWN", "1")
    monkeypatch.setenv("EASYEDA_MCP_GATEWAY_URL", "http://127.0.0.1:49623")
    s = Settings.from_environment()
    assert s.transport == "gateway"
    assert s.gateway_port == 49623
    assert s.gateway_spawn is True
    assert s.gateway_url == "http://127.0.0.1:49623"

    monkeypatch.setenv("EASYEDA_MCP_GATEWAY_PORT", "8080")
    with pytest.raises(EdaError) as exc:
        Settings.from_environment()
    assert exc.value.code == "INVALID_ARGUMENT"


@pytest.mark.parametrize("bad_name", ["npx.exe", "npx.cmd", "cmd.exe", "powershell.exe", "node.cmd", "sh"])
def test_launcher_rejects_non_node_or_npx_binaries(tmp_path, bad_name):
    fake = tmp_path / bad_name
    fake.write_bytes(b"fake")
    with pytest.raises(EdaError) as exc:
        gw.validate_node_executable(str(fake))
    assert exc.value.code == "INVALID_ARGUMENT"


def test_launcher_reports_clear_error_when_node_missing():
    with patch("easyeda_agent_mcp.transports.gateway.shutil.which", return_value=None):
        with pytest.raises(EdaError) as exc:
            gw.validate_node_executable(None)
    assert exc.value.code == "UNSUPPORTED_CAPABILITY"
    assert "Node.js >= 20" in str(exc.value)


def test_launcher_rejects_old_node_version(tmp_path):
    node_name = "node.exe" if os.name == "nt" else "node"
    fake = tmp_path / node_name
    fake.write_bytes(b"fake")
    completed = subprocess.CompletedProcess([str(fake), "--version"], 0, stdout="v18.19.0\n", stderr="")
    with patch("easyeda_agent_mcp.transports.gateway.subprocess.run", return_value=completed) as mock_run:
        with pytest.raises(EdaError) as exc:
            gw.validate_node_executable(str(fake))
    assert exc.value.code == "UNSUPPORTED_CAPABILITY"
    assert "v18.19.0" in str(exc.value)
    assert mock_run.call_args.kwargs["shell"] is False


def test_launcher_rejects_untrusted_external_bridge_script(tmp_path):
    rogue = tmp_path / "server.mjs"
    rogue.write_text("console.log('rogue')", encoding="utf-8")
    with pytest.raises(EdaError) as exc:
        gw.validate_bridge_script(rogue)
    assert exc.value.code == "INVALID_ARGUMENT"
    assert gw.validate_bridge_script(None) == BRIDGE_SCRIPT.resolve()
    assert gw.validate_bridge_script(BRIDGE_SCRIPT) == BRIDGE_SCRIPT.resolve()


def test_spawn_refused_unless_transport_explicitly_gateway():
    async def scenario():
        transport = gw.GatewayTransport(Settings(transport="auto", gateway_spawn=True))
        with pytest.raises(EdaError) as exc:
            await transport.connect()
        assert exc.value.code == "UNSUPPORTED_CAPABILITY"
    asyncio.run(scenario())


def test_template_compiler_neutralizes_js_injection_payloads():
    payload = '"); process.exit(1); /* ${1+1} `\u2028\u2029</script> \\" */'
    compiled = tpl.compile_template("return { echoed: a.query, cid: a.component_id };", {"query": payload, "component_id": "R1\n'\"`"})
    assert "JSON.parse(" in compiled
    assert "Object.freeze(" in compiled
    if HAS_NODE_20:
        # Execute compiled code inside real V8 AsyncFunction to prove payload is strictly inert data.
        harness = (
            "const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;\n"
            f"const code = {json.dumps(compiled)};\n"
            "const fn = new AsyncFunction('eda', code);\n"
            "fn({}).then((res) => process.stdout.write(JSON.stringify(res)));\n"
        )
        res = subprocess.run([shutil.which("node"), "-e", harness], capture_output=True, text=True, encoding="utf-8", timeout=5, check=True)
        out = json.loads(res.stdout)
        assert out["echoed"] == payload
        assert out["cid"] == "R1\n'\"`"


def test_cross_track_isolation_no_silent_fallback(settings):
    async def scenario():
        # Configured transport=native must refuse gateway enumeration
        native_only = Sessions(Settings(workspace=settings.workspace, transport="native"))
        with pytest.raises(EdaError) as exc:
            await native_only.list_sessions(transport="gateway")
        assert exc.value.code == "UNSUPPORTED_CAPABILITY"

        # Configured transport=gateway must refuse native and offline enumeration
        gw_only = Sessions(Settings(workspace=settings.workspace, transport="gateway"))
        with pytest.raises(EdaError) as exc2:
            await gw_only.list_sessions(transport="native")
        assert exc2.value.code == "UNSUPPORTED_CAPABILITY"
        with pytest.raises(EdaError) as exc3:
            await gw_only.list_sessions(project="minimal.eprj3", transport="offline")
        assert exc3.value.code == "UNSUPPORTED_CAPABILITY"

        # A native binding must never fall back to gateway, and a gateway binding must never fall back to native/offline
        auto_sessions = Sessions(Settings(workspace=settings.workspace, transport="auto"))
        auto_sessions.bindings["b-native"] = Target(
            project_id="p1", document_id="d1", document_kind="SCH_PAGE",
            session_id="s1", connection_epoch=auto_sessions.native.epoch, transport="native",
        )
        auto_sessions.gateway.window_epochs["w1"] = "br:ep1"
        auto_sessions.bindings["b-gw"] = Target(
            project_id="p1", document_id="d1", document_kind="SCH_PAGE",
            session_id="w1", connection_epoch="br:ep1", transport="gateway",
        )
        with patch.object(auto_sessions.gateway, "read", side_effect=AssertionError("must not fall back to gateway")), \
                patch.object(auto_sessions.native, "read", side_effect=EdaError("CHECK_ERROR", "native failed")):
            with pytest.raises(EdaError) as exc_n:
                await auto_sessions.read("b-native", "inspect_project")
            assert exc_n.value.code == "CHECK_ERROR"

        # Disconnect gateway window -> must return BRIDGE_DISCONNECTED, never fall back to native or offline
        auto_sessions.gateway.window_epochs.clear()
        with patch.object(auto_sessions.native, "read", side_effect=AssertionError("must not fall back to native")), \
                patch.object(auto_sessions.offline, "read", side_effect=AssertionError("must not fall back to offline")):
            with pytest.raises(EdaError) as exc_g:
                await auto_sessions.read("b-gw", "inspect_project")
            assert exc_g.value.code == "BRIDGE_DISCONNECTED"

        # Cross-track Delta comparison (native baseline vs gateway current) must be incomplete
        base_rep = {
            "source": "authoritative_netlist", "api": "eda.sch_Netlist", "authoritative": True,
            "revision": "rev-1", "complete": True, "status": "passed", "engineering_check_status": "passed",
            "target": {"project_id": "p1", "document_id": "d1", "transport": "native"},
            "results": [], "native_findings": [],
        }
        curr_rep = {**base_rep, "target": {"project_id": "p1", "document_id": "d1", "transport": "gateway"}}
        delta_res = review_delta(curr_rep, base_rep)
        assert delta_res["delta"]["status"] == "incomplete"

        pcb_base = {
            "source": "pcb_review", "revision": "r1", "complete": True, "status": "passed",
            "engineering_check_status": "passed",
            "target": {"project_id": "p1", "document_id": "pcb1", "transport": "native"},
            "results": [], "native_findings": [],
        }
        pcb_curr = {**pcb_base, "target": {"project_id": "p1", "document_id": "pcb1", "transport": "gateway"}}
        pcb_delta_res = review_pcb_delta(pcb_curr, pcb_base)
        assert pcb_delta_res["delta"]["status"] == "incomplete"
    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# 2. Real Local Node Bridge Protocol & Security Tests (no real EasyEDA needed)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(not HAS_NODE_20, reason="Node.js >= 20 required for real bridge tests")
def test_bridge_refuses_non_loopback_host_and_missing_token():
    env = dict(os.environ)
    env["EASYEDA_MCP_GATEWAY_HOST"] = "0.0.0.0"
    env["EASYEDA_MCP_GATEWAY_TOKEN"] = "a" * 24
    res = subprocess.run([shutil.which("node"), str(BRIDGE_SCRIPT)], env=env, capture_output=True, text=True, timeout=5, check=False)
    assert res.returncode != 0
    assert "127.0.0.1" in res.stderr

    env2 = dict(os.environ)
    env2.pop("EASYEDA_MCP_GATEWAY_HOST", None)
    env2.pop("EASYEDA_MCP_GATEWAY_TOKEN", None)
    res2 = subprocess.run([shutil.which("node"), str(BRIDGE_SCRIPT)], env=env2, capture_output=True, text=True, timeout=5, check=False)
    assert res2.returncode != 0
    assert "EASYEDA_MCP_GATEWAY_TOKEN" in res2.stderr


@pytest.mark.skipif(not HAS_NODE_20, reason="Node.js >= 20 required for real bridge tests")
def test_bridge_port_contention_fallback_and_http_ws_hardening():
    token = secrets.token_hex(24)
    # Occupy port 49620 intentionally so bridge must fall back cleanly to 49621+ without preempting.
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    occupied_49620 = False
    try:
        try:
            blocker.bind(("127.0.0.1", 49620))
            blocker.listen(1)
            occupied_49620 = True
        except OSError:
            pass

        proc, ready = _start_real_bridge(
            token=token,
            extra_env={
                "EASYEDA_MCP_GATEWAY_MAX_FRAME_BYTES": "4096",
                "EASYEDA_MCP_GATEWAY_ZOMBIE_MS": "1500",
            },
        )
        port = ready["port"]
        try:
            assert 49620 <= port <= 49629
            if occupied_49620:
                assert port != 49620

            # 1. Missing Bearer token -> 401
            st, data = gw._http_json_request("127.0.0.1", port, "GET", "/health")
            assert st == 401 and data["error"]["code"] == "UNAUTHORIZED"

            # 2. Wrong Bearer token -> 401
            st, data = gw._http_json_request("127.0.0.1", port, "GET", "/health", token="wrong-token-value-0000")
            assert st == 401 and data["error"]["code"] == "UNAUTHORIZED"

            # 3. Browser Origin header on HTTP control plane -> 403 (anti-CSRF / no CORS wildcard)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/health", headers={
                "Host": f"127.0.0.1:{port}",
                "Authorization": f"Bearer {token}",
                "Origin": "https://evil.example",
            })
            resp = conn.getresponse()
            assert resp.status == 403
            conn.close()

            # 4. Bad Host header -> 403 (anti-DNS-rebinding)
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            conn.request("GET", "/health", headers={
                "Host": "evil.example:49620",
                "Authorization": f"Bearer {token}",
            })
            resp = conn.getresponse()
            assert resp.status == 403
            conn.close()

            # 5. Unknown control route (no file/shell endpoints) -> 404
            st, _ = gw._http_json_request("127.0.0.1", port, "GET", "/files", token=token)
            assert st == 404

            # 6. Disallowed WS Origin -> 403
            s_bad_origin, hdr = _ws_raw_connect(port, "/eda", origin="https://evil.example")
            assert "403" in hdr
            s_bad_origin.close()

            # 7. Disallowed WS path (/agent removed) -> 404
            s_agent, hdr = _ws_raw_connect(port, "/agent")
            assert "404" in hdr
            s_agent.close()

            # 8. Unmasked client frame -> closed with 1002 Protocol Error
            s_unmasked, hdr = _ws_raw_connect(port, "/eda", origin="https://pro.lceda.cn")
            assert "101" in hdr
            op, handshake_bytes = _ws_read_frame(s_unmasked)
            assert op == 0x1 and json.loads(handshake_bytes)["service"] == "easyeda-bridge"
            s_unmasked.sendall(_ws_masked_frame(0x1, b'{"type":"register","windowId":"bad"}', masked=False))
            close_op, close_payload = _ws_read_frame(s_unmasked)
            assert close_op == 0x8 and struct.unpack("!H", close_payload[:2])[0] == 1002
            s_unmasked.close()

            # 9. Oversized WS frame (> 4096 bytes) -> closed with 1009 Message Too Big
            s_big, hdr = _ws_raw_connect(port, "/eda", origin="https://pro.lceda.cn")
            assert "101" in hdr
            _ws_read_frame(s_big)  # handshake
            s_big.sendall(_ws_masked_frame(0x1, b"x" * 5000, masked=True))
            close_op, close_payload = _ws_read_frame(s_big)
            assert close_op == 0x8 and struct.unpack("!H", close_payload[:2])[0] == 1009
            s_big.close()

            # 10. Heartbeat ping/pong + out-of-order/spoofed reply ignored + execution timeout + zombie cleanup
            s_live, hdr = _ws_raw_connect(port, "/eda", origin="https://pro.lceda.cn")
            assert "101" in hdr
            hs = json.loads(_ws_read_frame(s_live)[1])
            assert hs["type"] == "handshake" and hs["service"] == "easyeda-bridge"
            s_live.sendall(_ws_masked_frame(0x1, json.dumps({"type": "register", "windowId": "win-proto"}).encode()))
            time.sleep(0.05)

            # Heartbeat ping -> pong
            s_live.sendall(_ws_masked_frame(0x1, json.dumps({"type": "ping", "id": "hb-42", "timestamp": 1}).encode()))
            pong = json.loads(_ws_read_frame(s_live)[1])
            assert pong["type"] == "pong" and pong["id"] == "hb-42"

            # Send bogus out-of-order result with unknown id -> ignored, then real request times out cleanly
            s_live.sendall(_ws_masked_frame(0x1, json.dumps({"type": "result", "id": "wrong-id", "result": 123}).encode()))
            st_to, data_to = gw._http_json_request(
                "127.0.0.1", port, "POST", "/execute", token=token,
                body={"windowId": "win-proto", "code": "return 1;", "timeoutMs": 200},
                timeout=3.0,
            )
            assert st_to == 504 and data_to["error"]["code"] == "TIMEOUT"

            # Wait > zombie timeout (1.5s) with silence -> bridge cleans up zombie window
            time.sleep(2.1)
            st_w, data_w = gw._http_json_request("127.0.0.1", port, "GET", "/windows", token=token)
            assert st_w == 200 and data_w["count"] == 0
            s_live.close()
        finally:
            _stop_proc(proc)
    finally:
        blocker.close()


@pytest.mark.skipif(not HAS_NODE_20, reason="Node.js >= 20 required for real bridge tests")
def test_gateway_discovery_multi_window_epoch_invalidation_and_v3_v4_parity():
    token = secrets.token_hex(24)
    proc, ready = _start_real_bridge(token=token)
    port = ready["port"]
    ext_sch_v4 = None
    ext_sch_v3 = None
    ext_pcb = None
    try:
        # Wrong token during 49620-49629 port discovery fails clearly with BRIDGE_DISCONNECTED
        async def check_bad_token_discovery():
            t = gw.GatewayTransport(Settings(transport="gateway", gateway_token="wrong-token-1234567890"))
            with pytest.raises(EdaError) as exc:
                await t.connect()
            assert exc.value.code == "BRIDGE_DISCONNECTED"
        asyncio.run(check_bad_token_discovery())

        # Connect 2 windows: V4 schematic window and PCB window (same projectId for parity!)
        ext_sch_v4 = _start_fake_ext(port, "win-sch-v4", "SCH_PAGE", "v4", "gw-project-1")
        ext_pcb = _start_fake_ext(port, "win-pcb-1", "PCB", "v4", "gw-project-1")
        time.sleep(0.1)

        async def scenario():
            # Discover automatically on 49620-49629 without setting gateway_url!
            s = Settings(transport="gateway", mode="controlled_write", gateway_token=token)
            sess = Sessions(s)
            mgr = ChangeManager(sess)
            try:
                listing = await sess.list_sessions(transport="gateway")
                assert listing["transport"] == "gateway"
                assert {item["session_id"] for item in listing["sessions"]} == {"win-sch-v4", "win-pcb-1"}

                # Multi-window ambiguity intercepted when session_id omitted
                with pytest.raises(EdaError) as exc_amb:
                    await sess.bind(None, None)
                assert exc_amb.value.code == "AMBIGUOUS_SESSION"

                # Exact bind to schematic window
                docs = await sess.list_documents("win-sch-v4")
                sch_doc = next(d for d in docs["documents"] if d["kind"] == "SCH_PAGE")
                sch_bind = await sess.bind("win-sch-v4", sch_doc["document_id"])
                sch_bid = sch_bind["binding_id"]
                assert sch_bind["target"]["transport"] == "gateway"

                # Run ALL schematic read-only domain operations
                proj = await sess.read(sch_bid, "inspect_project")
                assert proj["project_id"] == "gw-project-1" and proj["confidence"]["writes_enabled"] is False
                doc = await sess.read(sch_bid, "inspect_document")
                assert len(doc["entities"]) == 2
                pins = await sess.read(sch_bid, "inspect_pins", {"component_id": "c1"})
                assert len(pins["pins"]) == 2
                nets = await sess.read(sch_bid, "query_schematic_nets")
                assert nets["authoritative"] is True and nets["api"] == "eda.sch_Netlist"
                assert any(e["component"] == "c1" and e["pin"] == "2" and e["net"] == "SIG_A" for e in nets["endpoints"])

                # Library search with JS injection payload -> returned cleanly as data!
                evil_query = '10k"); throw new Error("INJECTED"); //'
                lib_res = await sess.read(sch_bid, "search_library", {"query": evil_query, "limit": 5})
                assert lib_res["devices"][0]["echoQuery"] == evil_query
                dev_res = await sess.read(sch_bid, "inspect_library_device", {"device_id": "dev-c25744"})
                assert dev_res["placement_eligibility"]["eligible"] is True

                # Schematic DRC + review + Baseline Delta
                chk = await sess.read(sch_bid, "check_design")
                assert chk["status"] == "findings" and chk["source"] == "native_check"
                with patch.object(server, "settings", s), patch.object(server, "sessions", sess), patch.object(server, "changes", mgr):
                    exps = [
                        PinExpectation(page="gw-page-1", component="c1", pin="1", unit="1", net="VCC"),
                        PinExpectation(page="gw-page-1", component="c1", pin="2", unit="1", net="SIG_A"),
                    ]
                    rev1 = await server.easyeda_review_design(sch_bid, exps)
                    assert rev1["authoritative"] is True and rev1["status"] == "findings"
                    rev2 = await server.easyeda_review_design(sch_bid, exps, baseline=rev1)
                    assert rev2["delta"]["status"] == "complete"
                    assert rev2["delta"]["introduced"] == [] and len(rev2["delta"]["historical"]) == 1

                # Bind PCB window and verify ALL PCB read-only domain operations + Schematic-PCB Parity
                pcb_docs = await sess.list_documents("win-pcb-1")
                pcb_doc = next(d for d in pcb_docs["documents"] if d["kind"] == "PCB")
                pcb_bind = await sess.bind("win-pcb-1", pcb_doc["document_id"])
                pcb_bid = pcb_bind["binding_id"]

                pcb_proj = await sess.read(pcb_bid, "inspect_project")
                assert pcb_proj["schematic_parity"]["status"] == "matched"
                pcb_doc_view = await sess.read(pcb_bid, "inspect_document")
                assert len(pcb_doc_view["entities"]) == 2
                pcb_pins = await sess.read(pcb_bid, "inspect_pins", {"component_id": "pc1"})
                assert len(pcb_pins["pins"]) == 2
                hood = await sess.read(pcb_bid, "inspect_pcb_pad_neighborhood", {"component_id": "pc1", "pad_number": "2", "radius_mm": 12.0})
                assert hood["target_pad"]["pad_number"] == "2" and len(hood["neighbor_pads"]) >= 1
                open_conn = await sess.read(pcb_bid, "inspect_pcb_open_connections", {"include_drc_cross_check": True})
                assert open_conn["open_connection_count"] >= 1
                pcb_chk = await sess.read(pcb_bid, "check_design")
                assert pcb_chk["status"] == "findings" and pcb_chk["source"] == "native_check"
                with patch.object(server, "settings", s), patch.object(server, "sessions", sess), patch.object(server, "changes", mgr):
                    pcb_rev1 = await server.easyeda_review_design(pcb_bid)
                    assert pcb_rev1["parity"]["status"] == "matched"
                    assert pcb_rev1["status"] == "findings"
                    pcb_rev2 = await server.easyeda_review_design(pcb_bid, baseline=pcb_rev1)
                    assert pcb_rev2["delta"]["status"] == "complete" and pcb_rev2["delta"]["introduced"] == []

                    # Conservative write gate: ALL write / save / fabrication / routing-history calls
                    # MUST return UNSUPPORTED_CAPABILITY even in controlled_write + confirm=True!
                    p_res = await server.easyeda_preview_change(
                        sch_bid, ChangeOperation(action="set_component_properties", component_id="c1", properties={"Value": "22k"})
                    )
                    assert p_res["error"]["code"] == "UNSUPPORTED_CAPABILITY"
                    a_res = await server.easyeda_apply_change(sch_bid, "p1", "d1", "r1", confirm=True)
                    assert a_res["error"]["code"] == "UNSUPPORTED_CAPABILITY"
                    s_res = await server.easyeda_save_and_verify(sch_bid, "p1", "d1", "r1", confirm=True)
                    assert s_res["error"]["code"] == "UNSUPPORTED_CAPABILITY"
                    f_res = await server.easyeda_build_fabrication_package(pcb_bid)
                    assert f_res["error"]["code"] == "UNSUPPORTED_CAPABILITY"
                    h_res = await server.easyeda_get_pcb_routing_history(pcb_bid)
                    assert h_res["error"]["code"] == "UNSUPPORTED_CAPABILITY"

                # Reconnect same windowId -> new connectionEpoch -> old binding MUST fail with BRIDGE_DISCONNECTED!
                ext_sch_v3 = _start_fake_ext(port, "win-sch-v4", "SCH_PAGE", "v3", "gw-project-1")
                time.sleep(0.15)
                with pytest.raises(EdaError) as exc_disc:
                    await sess.read(sch_bid, "inspect_project")
                assert exc_disc.value.code == "BRIDGE_DISCONNECTED"

                # Re-enumerate and bind V3.2-mode schematic window -> V3.2 fallback template produces identical netlist/pins!
                await sess.list_sessions(transport="gateway")
                v3_bind = await sess.bind("win-sch-v4", sch_doc["document_id"])
                v3_bid = v3_bind["binding_id"]
                v3_nets = await sess.read(v3_bid, "query_schematic_nets")
                assert v3_nets["authoritative"] is True
                assert v3_nets["confidence"]["component_api"] == "eda.sch_PrimitiveComponent.getAll"
                assert sorted(v3_nets["endpoints"], key=lambda x: (x["component"], x["pin"])) == sorted(
                    nets["endpoints"], key=lambda x: (x["component"], x["pin"])
                )
                v3_pins = await sess.read(v3_bid, "inspect_pins", {"component_id": "c1"})
                assert len(v3_pins["pins"]) == 2
                assert v3_pins["api"] == "eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId"
            finally:
                await sess.gateway.close()

        asyncio.run(scenario())
    finally:
        _stop_proc(ext_sch_v3)
        _stop_proc(ext_sch_v4)
        _stop_proc(ext_pcb)
        _stop_proc(proc)


@pytest.mark.skipif(not HAS_NODE_20, reason="Node.js >= 20 required for real stdio MCP + bridge e2e test")
def test_outer_stdio_mcp_client_spawns_real_node_bridge_and_cleans_up():
    """End-to-end outer Python stdio MCP ClientSession -> spawned pinned Node Bridge -> simulated Run API Gateway."""
    free_port = _find_free_gateway_port()
    if free_port is None:
        pytest.skip("No free port in 49620-49629")

    async def scenario():
        ext_sch = None
        ext_pcb = None
        bridge_pid: int | None = None
        with tempfile.TemporaryDirectory(prefix="easyeda-gw-stdio-") as workspace:
            env = dict(os.environ)
            env.update(
                EASYEDA_MCP_WORKSPACE=workspace,
                EASYEDA_MCP_MODE="controlled_write",
                EASYEDA_MCP_TRANSPORT="gateway",
                EASYEDA_MCP_GATEWAY_SPAWN="1",
                EASYEDA_MCP_GATEWAY_PORT=str(free_port),
                EASYEDA_MCP_NATIVE_MCP="0",
                PYTHONUTF8="1",
            )
            env.pop("EASYEDA_MCP_GATEWAY_URL", None)
            env.pop("EASYEDA_MCP_GATEWAY_TOKEN", None)
            env.pop("EASYEDA_MCP_CLI", None)

            params = StdioServerParameters(
                command=sys.executable,
                args=["-m", "easyeda_agent_mcp"],
                cwd=str(EASYEDA_ROOT),
                env=env,
            )
            try:
                async with stdio_client(params) as (read, write):
                    async with ClientSession(read, write) as client:
                        await client.initialize()
                        caps = _tool_payload(await client.call_tool("easyeda_get_capabilities", {}))
                        assert caps["gateway_track"]["design_writes"] == "unsupported_capability"
                        assert caps["gateway_track"]["live_host_status"] == "unverified"

                        # First list_sessions spawns the real pinned Node Bridge on free_port with 0 windows yet.
                        first = _tool_payload(await client.call_tool("easyeda_list_sessions", {"transport": "gateway"}))
                        assert first["transport"] == "gateway"
                        assert first["bridge_url"] == f"http://127.0.0.1:{free_port}"
                        assert first["sessions"] == []

                        # Connect simulated official Run API Gateway extension windows to the spawned bridge!
                        ext_sch = _start_fake_ext(free_port, "stdio-win-sch", "SCH_PAGE", "v4", "gw-project-1")
                        ext_pcb = _start_fake_ext(free_port, "stdio-win-pcb", "PCB", "v4", "gw-project-1")
                        time.sleep(0.1)

                        listing = _tool_payload(await client.call_tool("easyeda_list_sessions", {"transport": "gateway"}))
                        assert {s["session_id"] for s in listing["sessions"]} == {"stdio-win-sch", "stdio-win-pcb"}

                        # Ambiguous bind rejected
                        amb = _tool_payload(await client.call_tool("easyeda_bind_target", {}))
                        assert amb["error"]["code"] == "AMBIGUOUS_SESSION"

                        # Schematic full read-only workflow through outer stdio MCP
                        sch_docs = _tool_payload(await client.call_tool("easyeda_list_documents", {"session_id": "stdio-win-sch"}))
                        sch_id = next(d["document_id"] for d in sch_docs["documents"] if d["kind"] == "SCH_PAGE")
                        sch_bid = _tool_payload(await client.call_tool(
                            "easyeda_bind_target", {"session_id": "stdio-win-sch", "document_id": sch_id}
                        ))["binding_id"]

                        proj = _tool_payload(await client.call_tool("easyeda_inspect_project", {"binding_id": sch_bid}))
                        assert proj["project_id"] == "gw-project-1"
                        doc = _tool_payload(await client.call_tool("easyeda_inspect_document", {"binding_id": sch_bid}))
                        assert len(doc["entities"]) == 2
                        pins = _tool_payload(await client.call_tool("easyeda_inspect_pins", {"binding_id": sch_bid, "component_id": "c1"}))
                        assert len(pins["pins"]) == 2
                        nets = _tool_payload(await client.call_tool("easyeda_query_schematic_nets", {"binding_id": sch_bid}))
                        assert nets["authoritative"] is True and len(nets["endpoints"]) == 4
                        lib = _tool_payload(await client.call_tool("easyeda_search_library", {"binding_id": sch_bid, "query": "C25744"}))
                        assert lib["devices"][0]["uuid"] == "dev-c25744"
                        dev = _tool_payload(await client.call_tool("easyeda_inspect_library_device", {"binding_id": sch_bid, "device_id": "dev-c25744"}))
                        assert dev["placement_eligibility"]["eligible"] is True
                        drc = _tool_payload(await client.call_tool("easyeda_check_design", {"binding_id": sch_bid}))
                        assert drc["status"] == "findings"
                        review = _tool_payload(await client.call_tool("easyeda_review_design", {
                            "binding_id": sch_bid,
                            "expectations": [{"page": sch_id, "component": "c1", "pin": "1", "unit": "1", "net": "VCC"}],
                        }))
                        assert review["authoritative"] is True and review["status"] == "findings"

                        # PCB full read-only workflow + Parity + Pad Neighborhood + Open Connections + Delta
                        pcb_docs = _tool_payload(await client.call_tool("easyeda_list_documents", {"session_id": "stdio-win-pcb"}))
                        pcb_id = next(d["document_id"] for d in pcb_docs["documents"] if d["kind"] == "PCB")
                        pcb_bid = _tool_payload(await client.call_tool(
                            "easyeda_bind_target", {"session_id": "stdio-win-pcb", "document_id": pcb_id}
                        ))["binding_id"]

                        pcb_doc = _tool_payload(await client.call_tool("easyeda_inspect_document", {"binding_id": pcb_bid}))
                        assert pcb_doc["schematic_parity"]["status"] == "matched"
                        hood = _tool_payload(await client.call_tool("easyeda_inspect_pcb_pad_neighborhood", {
                            "binding_id": pcb_bid, "component_id": "pc1", "pad_number": "2", "radius_mm": 12.0,
                        }))
                        assert hood["target_pad"]["pad_number"] == "2" and len(hood["neighbor_pads"]) >= 1
                        open_c = _tool_payload(await client.call_tool("easyeda_inspect_pcb_open_connections", {
                            "binding_id": pcb_bid, "include_drc_cross_check": True,
                        }))
                        assert open_c["open_connection_count"] >= 1
                        pcb_rev = _tool_payload(await client.call_tool("easyeda_review_design", {"binding_id": pcb_bid}))
                        assert pcb_rev["parity"]["status"] == "matched"
                        pcb_rev_delta = _tool_payload(await client.call_tool("easyeda_review_design", {
                            "binding_id": pcb_bid, "baseline": pcb_rev,
                        }))
                        assert pcb_rev_delta["delta"]["status"] == "complete" and pcb_rev_delta["delta"]["introduced"] == []

                        # All writes & fabrication export safely denied with UNSUPPORTED_CAPABILITY even in controlled_write + confirm=true
                        for tool_name, args in (
                            ("easyeda_preview_change", {"binding_id": sch_bid, "operation": {"action": "set_component_properties", "component_id": "c1", "properties": {"Value": "1k"}}}),
                            ("easyeda_apply_change", {"binding_id": sch_bid, "preview_id": "p", "target_digest": "t", "base_revision": "r", "confirm": True}),
                            ("easyeda_save_and_verify", {"binding_id": sch_bid, "preview_id": "p", "target_digest": "t", "base_revision": "r", "confirm": True}),
                            ("easyeda_build_fabrication_package", {"binding_id": pcb_bid}),
                        ):
                            denied = _tool_payload(await client.call_tool(tool_name, args))
                            assert denied["error"]["code"] == "UNSUPPORTED_CAPABILITY", (tool_name, denied)
            finally:
                _stop_proc(ext_sch)
                _stop_proc(ext_pcb)

            # After MCP stdio lifespan exits, the spawned Node bridge MUST be closed cleanly (port released)!
            released = False
            for _ in range(30):
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe_sock:
                    try:
                        probe_sock.bind(("127.0.0.1", free_port))
                        released = True
                        break
                    except OSError:
                        time.sleep(0.1)
            assert released, f"Spawned Node bridge on port {free_port} was not cleaned up after MCP lifespan exit"

    asyncio.run(scenario())


def test_gateway_rejects_wrong_service_handshake():
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    class WrongServiceHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({"service": "impostor-bridge", "status": "ok"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    httpd = HTTPServer(("127.0.0.1", 0), WrongServiceHandler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        async def scenario():
            t = gw.GatewayTransport(Settings(transport="gateway", gateway_url=f"http://127.0.0.1:{port}"))
            with pytest.raises(EdaError) as exc:
                await t.connect()
            assert exc.value.code == "BRIDGE_DISCONNECTED"
            assert "handshake" in str(exc.value).lower()
        asyncio.run(scenario())
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_gateway_boolean_only_drc_never_passes():
    target_pcb = Target(
        project_id="p1", document_id="pcb1", document_kind="PCB",
        session_id="w1", connection_epoch="b:e", transport="gateway",
    )
    from easyeda_agent_mcp.pcb import normalize_pcb_drc_check
    res = gw.GatewayTransport._normalize_pcb_check(
        {"ok": True, "detailed": False, "api": "eda.pcb_Drc.check", "raw": True},
        target_pcb,
        "rev-1",
        normalize_pcb_drc_check,
    )
    assert res["status"] == "incomplete" and res["complete"] is False

    async def sch_scenario():
        t = gw.GatewayTransport(Settings(transport="gateway"))
        t._host, t._port = "127.0.0.1", 49620
        t.bridge_epoch = "b"
        t.window_epochs["w1"] = "b:e"
        target_sch = Target(
            project_id="p1", document_id="sch1", document_kind="SCH_PAGE",
            session_id="w1", connection_epoch="b:e", transport="gateway",
        )
        fake_snap = {"current": {}, "identity": {}, "components": [], "netlist": "", "readinessMode": "none", "componentApi": "test"}

        async def fake_exec(win_id, body, args, **kwargs):
            if body is tpl.SCH_SNAPSHOT:
                return fake_snap
            if body is tpl.SCH_CHECK:
                return {"api": "eda.sch_Drc.check", "raw": True}
            raise AssertionError("unexpected template")

        with patch.object(t, "_execute", side_effect=fake_exec):
            out = await t.read("check_design", target_sch, {})
        assert out["status"] == "incomplete" and out["complete"] is False

    asyncio.run(sch_scenario())

