"""Read-only EasyEDA Run API Gateway transport (local loopback HTTP<->WS bridge).

Strict boundaries:
- Never executes arbitrary JavaScript or agent-supplied code; every query is
  compiled from audited read-only templates in `gateway_templates.py` with
  JSON-serialized arguments.
- Never silently falls back to native or offline transports.
- Loopback URLs ONLY (`http://127.0.0.1:<port>` or `http://localhost:<port>`),
  no HTTP_PROXY inheritance, no redirects, bounded response bytes.
- Controlled bridge subprocess launch requires explicit
  `EASYEDA_MCP_TRANSPORT=gateway` + `EASYEDA_MCP_GATEWAY_SPAWN=1`, `shell=False`,
  Node.js >= 20 verification, and strictly the trusted built-in
  `MCP/EasyEDA/bridge/server.mjs` entrypoint (never `npx` or arbitrary commands).
- All design writes, save/reload, and fabrication package export remain closed
  (`UNSUPPORTED_CAPABILITY`) on the Gateway compatibility track.
"""
from __future__ import annotations

import asyncio
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
from typing import Any
from urllib.parse import urlsplit
import uuid

from ..eprj3.records import check_depth
from ..models import EdaError, Target
from ..operations import guard
from ..security import bounded_result
from ..settings import Settings
from . import gateway_templates as tpl
from . import native128

PORT_START = 49620
PORT_END = 49629
SERVICE_ID = "easyeda-bridge"
ALLOWED_NODE_BASENAMES = {"node.exe"} if os.name == "nt" else {"node"}
TRUSTED_BRIDGE_SCRIPT = Path(__file__).resolve().parents[3] / "bridge" / "server.mjs"
NODE_VERSION_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)")

READ_OPERATIONS = frozenset({
    "inspect_project",
    "inspect_document",
    "inspect_pins",
    "inspect_pcb_pad_neighborhood",
    "inspect_pcb_open_connections",
    "search_library",
    "inspect_library_device",
    "query_schematic_nets",
    "check_design",
})


def validate_gateway_url(url: str) -> tuple[str, int, str]:
    """Validate strict loopback HTTP URL (anti-SSRF); returns (host, port, normalized_url)."""
    if not isinstance(url, str) or not url.strip() or len(url) > 256:
        raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_URL must be a loopback http://127.0.0.1:<port> or http://localhost:<port> URL")
    trimmed = url.strip()
    parsed = urlsplit(trimmed)
    if parsed.scheme != "http":
        raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_URL must use http:// loopback only")
    if parsed.username is not None or parsed.password is not None:
        raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_URL must not contain credentials")
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_URL must not contain a path, query, or fragment")
    host = (parsed.hostname or "").lower()
    if host not in {"127.0.0.1", "localhost"}:
        raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_URL must target 127.0.0.1 or localhost only")
    try:
        port = parsed.port
    except ValueError as exc:
        raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_URL has an invalid port") from exc
    if port is None or port < 1 or port > 65535:
        raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_URL requires an explicit TCP port")
    return host, port, f"http://{host}:{port}"


def validate_node_executable(explicit_node: str | None) -> tuple[Path, str]:
    """Resolve and verify Node.js >= 20 binary without shell expansion or npx."""
    if explicit_node is not None:
        raw = explicit_node.strip()
        path = Path(raw)
        if (
            not raw
            or raw.startswith(("\\\\", "//"))
            or ".." in path.parts
            or not path.is_absolute()
            or not path.is_file()
        ):
            raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_NODE must be an absolute path to a local node executable")
        candidate = path
    else:
        found = shutil.which("node")
        if not found:
            raise EdaError(
                "UNSUPPORTED_CAPABILITY",
                "Node.js >= 20 was not found on PATH; install Node.js >= 20 or connect to an existing loopback bridge via EASYEDA_MCP_GATEWAY_URL",
            )
        candidate = Path(found)

    canonical = candidate.resolve()
    if candidate.name.lower() not in ALLOWED_NODE_BASENAMES or canonical.name.lower() not in ALLOWED_NODE_BASENAMES:
        raise EdaError("INVALID_ARGUMENT", "Gateway bridge launcher only permits an official node executable (never npx or shell wrappers)")

    try:
        completed = subprocess.run(
            [str(canonical), "--version"],
            shell=False,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Failed to verify Node.js version for Gateway bridge") from exc

    version_text = (completed.stdout or "").strip()
    match = NODE_VERSION_RE.match(version_text)
    if completed.returncode != 0 or not match:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Could not parse Node.js version from node --version")
    major = int(match.group(1))
    if major < 20:
        raise EdaError("UNSUPPORTED_CAPABILITY", f"Node.js >= 20 is required for Gateway bridge (detected {version_text})")
    return canonical, version_text


def validate_bridge_script(explicit_script: Path | None) -> Path:
    """Only allow the package's trusted built-in MCP/EasyEDA/bridge/server.mjs."""
    trusted = TRUSTED_BRIDGE_SCRIPT.resolve()
    if not trusted.is_file():
        raise EdaError("UNSUPPORTED_CAPABILITY", "Pinned built-in EasyEDA Gateway bridge script (bridge/server.mjs) is missing")
    if explicit_script is not None:
        raw = str(explicit_script)
        if raw.startswith(("\\\\", "//")) or ".." in explicit_script.parts or not explicit_script.is_absolute():
            raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_BRIDGE_SCRIPT must be an absolute path to the built-in bridge/server.mjs")
        if not explicit_script.is_file() or explicit_script.resolve() != trusted:
            raise EdaError("INVALID_ARGUMENT", "Refusing untrusted external bridge script; only the pinned built-in bridge/server.mjs is permitted")
    return trusted


def _http_json_request(
    host: str,
    port: int,
    method: str,
    path: str,
    *,
    token: str | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 15.0,
    max_bytes: int = 512_000,
    max_depth: int = 32,
) -> tuple[int, dict[str, Any]]:
    """Direct loopback HTTP request: no proxy env inheritance, no redirects, no Origin header."""
    conn = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        headers: dict[str, str] = {
            "Host": f"{host}:{port}",
            "Accept": "application/json",
            "Connection": "close",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        payload_bytes: bytes | None = None
        if body is not None:
            payload_bytes = json.dumps(body, ensure_ascii=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
            headers["Content-Length"] = str(len(payload_bytes))
        conn.request(method, path, body=payload_bytes, headers=headers)
        response = conn.getresponse()
        raw = response.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise EdaError("RESULT_TOO_LARGE", "Gateway bridge HTTP response exceeds size bound")
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, ValueError) as exc:
            raise EdaError("CHECK_ERROR", "Gateway bridge returned invalid JSON") from exc
        check_depth(data, max_depth)
        if not isinstance(data, dict):
            raise EdaError("CHECK_ERROR", "Gateway bridge response must be a JSON object")
        return response.status, data
    except EdaError:
        raise
    except TimeoutError as exc:
        raise EdaError("CHECK_ERROR", "Gateway bridge request timed out; no automatic retry") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise EdaError("BRIDGE_DISCONNECTED", f"Gateway bridge unreachable on {host}:{port}") from exc
    finally:
        try:
            conn.close()
        except Exception:
            pass


def _map_eda_error_message(message: str) -> EdaError:
    text = str(message or "Gateway execution failed")
    if "TARGET_MISMATCH" in text:
        return EdaError("TARGET_MISMATCH", "Gateway project or active document changed; rebind target")
    if "SOURCE_CHANGED" in text:
        return EdaError("SOURCE_CHANGED", "Source changed during Gateway read")
    if "RESULT_TOO_LARGE" in text:
        return EdaError("RESULT_TOO_LARGE", "Gateway query exceeded bounded entity limit")
    if "UNSUPPORTED_CAPABILITY" in text:
        return EdaError("UNSUPPORTED_CAPABILITY", text)
    if "CANVAS_UNAVAILABLE" in text:
        return EdaError("CHECK_ERROR", "Gateway host document readiness check failed")
    if "LIBRARY_UNAVAILABLE" in text:
        return EdaError("CHECK_ERROR", "Gateway library device or symbol geometry is unavailable")
    return EdaError("CHECK_ERROR", "Gateway read failed on EDA host")


class GatewayTransport:
    """Read-only EdaTransport backed by the pinned local loopback Run API Gateway bridge."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.epoch = str(uuid.uuid4())
        self.bridge_epoch: str | None = None
        self._host: str | None = None
        self._port: int | None = None
        self._token: str | None = settings.gateway_token
        self._process: asyncio.subprocess.Process | None = None
        self._spawned: bool = False
        self._node_version: str | None = None
        self.window_epochs: dict[str, str] = {}
        self.window_meta: dict[str, dict[str, Any]] = {}
        self.library_ids: dict[tuple[str, str], str] = {}
        self.schematic_netlists: dict[str, dict[str, Any]] = {}
        self.lock = asyncio.Lock()

    @property
    def base_url(self) -> str | None:
        if self._host and self._port:
            return f"http://{self._host}:{self._port}"
        return None

    def current_epoch(self, window_id: str) -> str | None:
        if self._spawned and self._process is not None and self._process.returncode is not None:
            return None
        return self.window_epochs.get(window_id)

    async def _request_bridge(
        self,
        method: str,
        path: str,
        *,
        body: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if not self._host or not self._port:
            raise EdaError("BRIDGE_DISCONNECTED", "Gateway bridge is not connected")
        if self._spawned and self._process is not None and self._process.returncode is not None:
            self.window_epochs.clear()
            raise EdaError("BRIDGE_DISCONNECTED", "Spawned Gateway bridge exited unexpectedly; rebind target")
        return await asyncio.to_thread(
            _http_json_request,
            self._host,
            self._port,
            method,
            path,
            token=self._token,
            body=body,
            timeout=self.settings.timeout if timeout is None else timeout,
            max_bytes=self.settings.max_result_bytes + 8192,
            max_depth=self.settings.max_depth,
        )

    async def connect(self) -> None:
        if self._host and self._port:
            if self._spawned and self._process is not None and self._process.returncode is not None:
                self.window_epochs.clear()
                raise EdaError("BRIDGE_DISCONNECTED", "Spawned Gateway bridge disconnected; restart or reconnect cleanly")
            return

        if self.settings.gateway_url:
            host, port, _ = validate_gateway_url(self.settings.gateway_url)
            status, data = await asyncio.to_thread(
                _http_json_request,
                host,
                port,
                "GET",
                "/health",
                token=self._token,
                timeout=min(self.settings.timeout, 5.0),
                max_bytes=64_000,
                max_depth=self.settings.max_depth,
            )
            if status == 401:
                raise EdaError("BRIDGE_DISCONNECTED", "Gateway bridge rejected credentials; supply matching EASYEDA_MCP_GATEWAY_TOKEN")
            if status != 200 or data.get("service") != SERVICE_ID:
                raise EdaError("BRIDGE_DISCONNECTED", "Loopback endpoint did not pass easyeda-bridge handshake verification")
            self._host, self._port = host, port
            self.bridge_epoch = str(data.get("bridge_epoch") or self.epoch)
            return

        if self.settings.gateway_spawn:
            if self.settings.transport != "gateway":
                raise EdaError(
                    "UNSUPPORTED_CAPABILITY",
                    "Spawning the pinned Gateway bridge requires explicit EASYEDA_MCP_TRANSPORT=gateway and EASYEDA_MCP_GATEWAY_SPAWN=1",
                )
            await self._spawn_pinned_bridge()
            return

        # Discover an already-running local loopback bridge in 49620-49629.
        auth_rejected_port: int | None = None
        for port in range(PORT_START, PORT_END + 1):
            try:
                status, data = await asyncio.to_thread(
                    _http_json_request,
                    "127.0.0.1",
                    port,
                    "GET",
                    "/health",
                    token=self._token,
                    timeout=0.75,
                    max_bytes=64_000,
                    max_depth=self.settings.max_depth,
                )
            except EdaError:
                continue
            if status == 200 and data.get("service") == SERVICE_ID:
                self._host, self._port = "127.0.0.1", port
                self.bridge_epoch = str(data.get("bridge_epoch") or self.epoch)
                return
            if status == 401 and isinstance(data.get("error"), dict) and data["error"].get("code") == "UNAUTHORIZED":
                auth_rejected_port = port

        if auth_rejected_port is not None:
            raise EdaError(
                "BRIDGE_DISCONNECTED",
                f"Found authenticated EasyEDA bridge on 127.0.0.1:{auth_rejected_port} but EASYEDA_MCP_GATEWAY_TOKEN is missing or invalid",
            )
        raise EdaError(
            "BRIDGE_DISCONNECTED",
            "No running EasyEDA Gateway bridge found on 127.0.0.1:49620-49629; start bridge/server.mjs or configure EASYEDA_MCP_TRANSPORT=gateway with EASYEDA_MCP_GATEWAY_SPAWN=1",
        )

    async def _spawn_pinned_bridge(self) -> None:
        node_path, node_version = await asyncio.to_thread(validate_node_executable, self.settings.gateway_node)
        script_path = validate_bridge_script(self.settings.gateway_bridge_script)
        if self.settings.gateway_port is not None and not (PORT_START <= self.settings.gateway_port <= PORT_END):
            raise EdaError("INVALID_ARGUMENT", f"EASYEDA_MCP_GATEWAY_PORT must be in {PORT_START}-{PORT_END}")

        token = self.settings.gateway_token or secrets.token_urlsafe(32)
        env = dict(os.environ)
        env["EASYEDA_MCP_GATEWAY_HOST"] = "127.0.0.1"
        env["EASYEDA_MCP_GATEWAY_TOKEN"] = token
        if self.settings.gateway_port is not None:
            env["EASYEDA_MCP_GATEWAY_PORT"] = str(self.settings.gateway_port)
        else:
            env.pop("EASYEDA_MCP_GATEWAY_PORT", None)

        process = await asyncio.create_subprocess_exec(
            str(node_path),
            str(script_path),
            "--exit-on-stdin-eof",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            limit=64_000,
        )
        self._process = process
        self._spawned = True
        self._token = token
        self._node_version = node_version

        try:
            assert process.stdout is not None
            async with asyncio.timeout(min(self.settings.timeout, 10.0)):
                raw_line = await process.stdout.readline()
            if not raw_line:
                stderr_hint = ""
                if process.stderr is not None:
                    err_bytes = await process.stderr.read(2048)
                    stderr_hint = err_bytes.decode("utf-8", errors="replace").strip()
                raise EdaError("BRIDGE_DISCONNECTED", f"Pinned Gateway bridge exited before ready{': ' + stderr_hint if stderr_hint else ''}")
            ready = json.loads(raw_line.decode("utf-8"))
            if (
                not isinstance(ready, dict)
                or ready.get("event") != "ready"
                or ready.get("service") != SERVICE_ID
                or ready.get("host") != "127.0.0.1"
                or not isinstance(ready.get("port"), int)
                or not (PORT_START <= ready["port"] <= PORT_END)
            ):
                raise EdaError("BRIDGE_DISCONNECTED", "Pinned Gateway bridge emitted an invalid readiness frame")
            self._host = "127.0.0.1"
            self._port = int(ready["port"])
            self.bridge_epoch = str(ready.get("bridge_epoch") or self.epoch)
        except BaseException:
            await self.close()
            raise

    async def _fetch_windows(self) -> list[dict[str, Any]]:
        status, data = await self._request_bridge("GET", "/windows", timeout=min(self.settings.timeout, 5.0))
        if status == 404:
            # Compatibility fallback for an external official easyeda-api-skill bridge.
            status, data = await self._request_bridge("GET", "/eda-windows", timeout=min(self.settings.timeout, 5.0))
        if status == 401:
            raise EdaError("BRIDGE_DISCONNECTED", "Gateway bridge authentication failed")
        if status != 200:
            raise EdaError("BRIDGE_DISCONNECTED", "Failed to enumerate connected EasyEDA Gateway windows")
        raw_windows = data.get("windows")
        if not isinstance(raw_windows, list) or len(raw_windows) > 64:
            raise EdaError("CHECK_ERROR", "Gateway bridge returned an invalid window list")
        if isinstance(data.get("bridge_epoch"), str) and data["bridge_epoch"]:
            if self.bridge_epoch and data["bridge_epoch"] != self.bridge_epoch:
                self.window_epochs.clear()
                self.bridge_epoch = data["bridge_epoch"]
        return raw_windows

    async def list_sessions(self) -> dict:
        await self.connect()
        async with self.lock:
            raw_windows = await self._fetch_windows()
            bridge_tag = self.bridge_epoch or self.epoch
            sessions: list[dict[str, Any]] = []
            seen_ids: set[str] = set()
            next_epochs: dict[str, str] = {}
            next_meta: dict[str, dict[str, Any]] = {}
            for item in raw_windows:
                if not isinstance(item, dict):
                    raise EdaError("CHECK_ERROR", "Malformed Gateway window entry")
                wid = item.get("windowId")
                if not isinstance(wid, str) or not wid or len(wid) > 128 or wid in seen_ids:
                    raise EdaError("CHECK_ERROR", "Duplicate or invalid Gateway windowId")
                if item.get("connected") is False:
                    continue
                seen_ids.add(wid)
                win_epoch = item.get("connectionEpoch")
                if not isinstance(win_epoch, str) or not win_epoch:
                    win_epoch = "external"
                composite_epoch = f"{bridge_tag}:{win_epoch}"
                next_epochs[wid] = composite_epoch
                next_meta[wid] = {
                    "connectedAt": item.get("connectedAt"),
                    "lastSeenAt": item.get("lastSeenAt"),
                    "hostInfo": item.get("hostInfo"),
                }
                sessions.append({
                    "session_id": wid,
                    "window_id": wid,
                    "connection_epoch": composite_epoch,
                    "transport": "gateway",
                    "local_path": None,
                    "host_info": item.get("hostInfo"),
                })
            self.window_epochs = next_epochs
            self.window_meta = next_meta
            return {
                "sessions": sessions,
                "transport": "gateway",
                "bridge_url": self.base_url,
                "bridge_epoch": bridge_tag,
            }

    async def _execute(
        self,
        window_id: str,
        template_body: str,
        args: dict[str, Any],
        *,
        expected_composite_epoch: str | None = None,
        timeout: float | None = None,
    ) -> Any:
        await self.connect()
        code = tpl.compile_template(template_body, args)
        effective_timeout = self.settings.timeout if timeout is None else timeout
        raw_win_epoch: str | None = None
        if expected_composite_epoch and ":" in expected_composite_epoch:
            bridge_part, win_part = expected_composite_epoch.split(":", 1)
            if self.bridge_epoch and bridge_part != self.bridge_epoch:
                raise EdaError("BRIDGE_DISCONNECTED", "Gateway bridge restarted; rebind target")
            if win_part != "external":
                raw_win_epoch = win_part

        payload: dict[str, Any] = {
            "windowId": window_id,
            "code": code,
            "timeoutMs": max(200, min(60_000, int((effective_timeout - 0.5) * 1000))),
        }
        if raw_win_epoch is not None:
            payload["connectionEpoch"] = raw_win_epoch

        status, data = await self._request_bridge("POST", "/execute", body=payload, timeout=effective_timeout)
        if status == 401:
            raise EdaError("BRIDGE_DISCONNECTED", "Gateway bridge authentication failed")
        if status in {409, 503}:
            self.window_epochs.pop(window_id, None)
            err_msg = (data.get("error") or {}).get("message") if isinstance(data.get("error"), dict) else data.get("error")
            raise EdaError("BRIDGE_DISCONNECTED", str(err_msg or "Gateway EDA window disconnected or epoch changed"))
        if status == 504:
            raise EdaError("CHECK_ERROR", "Gateway execution timed out; no automatic retry")
        if status == 200 and (data.get("ok") is True or data.get("success") is True):
            returned_win = data.get("windowId")
            if returned_win is not None and returned_win != window_id:
                raise EdaError("TARGET_MISMATCH", "Gateway bridge response windowId did not match bound window")
            returned_epoch = data.get("connectionEpoch")
            if raw_win_epoch is not None and isinstance(returned_epoch, str) and returned_epoch != raw_win_epoch:
                self.window_epochs.pop(window_id, None)
                raise EdaError("BRIDGE_DISCONNECTED", "Gateway window connection epoch changed during read")
            return data.get("result")

        err_obj = data.get("error")
        err_code = err_obj.get("code") if isinstance(err_obj, dict) else None
        err_msg = err_obj.get("message") if isinstance(err_obj, dict) else str(err_obj or "Gateway execution error")
        if err_code == "BRIDGE_DISCONNECTED":
            self.window_epochs.pop(window_id, None)
            raise EdaError("BRIDGE_DISCONNECTED", str(err_msg))
        if err_code == "TIMEOUT":
            raise EdaError("CHECK_ERROR", "Gateway execution timed out; no automatic retry")
        raise _map_eda_error_message(str(err_msg))

    async def list_documents(self, session_id: str) -> dict:
        await self.connect()
        composite_epoch = self.window_epochs.get(session_id)
        if not composite_epoch:
            raise EdaError("TARGET_MISMATCH", "Gateway window must be freshly enumerated before listing documents")
        async with self.lock:
            data = await self._execute(session_id, tpl.ENUMERATE, {}, expected_composite_epoch=composite_epoch)
        if not isinstance(data, dict) or not isinstance(data.get("project"), dict) or not data["project"].get("uuid"):
            raise EdaError("CHECK_ERROR", "Gateway document enumeration returned an invalid project payload")
        project = data["project"]["uuid"]
        documents: list[dict[str, Any]] = []
        seen_docs: set[str] = set()
        for schematic in data.get("schematics") or []:
            for page in schematic.get("page") or []:
                doc_id = page.get("uuid")
                if not isinstance(doc_id, str) or not doc_id or doc_id in seen_docs:
                    continue
                seen_docs.add(doc_id)
                documents.append({
                    "document_id": doc_id,
                    "project_id": project,
                    "kind": "SCH_PAGE",
                    "schematic_name": schematic.get("name"),
                    "page_name": page.get("name"),
                })
        for item in data["project"].get("data") or []:
            pcb = item.get("pcb")
            if isinstance(pcb, dict) and isinstance(pcb.get("uuid"), str) and pcb["uuid"] not in seen_docs:
                seen_docs.add(pcb["uuid"])
                documents.append({"document_id": pcb["uuid"], "project_id": project, "kind": "PCB"})
            if item.get("itemType") == "Panel" and isinstance(item.get("uuid"), str) and item["uuid"] not in seen_docs:
                seen_docs.add(item["uuid"])
                documents.append({"document_id": item["uuid"], "project_id": project, "kind": "PANEL"})
        for pcb in data.get("pcbs") or []:
            if isinstance(pcb, dict) and isinstance(pcb.get("uuid"), str) and pcb["uuid"] not in seen_docs:
                seen_docs.add(pcb["uuid"])
                documents.append({"document_id": pcb["uuid"], "project_id": project, "kind": "PCB"})
        return {
            "session_id": session_id,
            "window_id": session_id,
            "documents": documents,
            "project_id": project,
            "connection_epoch": composite_epoch,
            "transport": "gateway",
        }

    def _record_schematic_netlist(self, target: Target, raw_netlist: str, revision: str) -> None:
        if not isinstance(raw_netlist, str) or not raw_netlist:
            return
        self.schematic_netlists[target.project_id] = {
            "project_id": target.project_id,
            "document_id": target.document_id,
            "revision": revision,
            "raw_netlist": raw_netlist,
        }

    def fresh_schematic_netlist(self, target: Target, explicit: dict | str | None = None) -> tuple[str | dict | None, str | None]:
        if explicit is not None:
            raw = explicit["raw_netlist"] if isinstance(explicit, dict) and "raw_netlist" in explicit else explicit
            return raw, None
        cached = self.schematic_netlists.get(target.project_id)
        if not cached:
            return None, "Run easyeda_query_schematic_nets on the schematic page first (or pass schematic_netlist) to capture the authoritative schematic netlist"
        return cached["raw_netlist"], None

    async def read(self, operation: str, target: Target, parameters: dict) -> dict:
        guard(operation)
        if target.transport != "gateway":
            raise EdaError("TARGET_MISMATCH", "Expected a gateway target; no cross-track fallback")
        live_epoch = self.current_epoch(target.session_id)
        if not live_epoch or target.connection_epoch != live_epoch:
            raise EdaError("BRIDGE_DISCONNECTED", "Gateway window disconnected or connection epoch changed; rebind target")
        if operation not in READ_OPERATIONS:
            raise EdaError("UNSUPPORTED_CAPABILITY", f"Operation {operation} is not supported on the read-only Gateway track")
        await self.connect()
        if target.document_kind == "PCB":
            result = await self._read_pcb(operation, target, parameters)
        elif target.document_kind == "SCH_PAGE":
            result = await self._read_schematic(operation, target, parameters)
        else:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Gateway read-only track supports SCH_PAGE and PCB bindings only")

        if result.get("target") != target.model_dump():
            raise EdaError("TARGET_MISMATCH", "Gateway readback did not echo the exact bound target")
        revision = result.get("revision")
        allow_incomplete_check = (
            operation == "check_design"
            and result.get("status") in {"incomplete", "unavailable", "check_error"}
        )
        if not isinstance(revision, str) or not revision or len(revision) > 512 or (
            not allow_incomplete_check and result.get("complete") is not True
        ):
            raise EdaError("CHECK_ERROR", "Gateway read lacks revision or complete readback evidence")
        bounded_result(result, self.settings.max_result_bytes)
        return result

    async def _read_schematic(self, operation: str, target: Target, parameters: dict) -> dict:
        args = {"project_id": target.project_id, "document_id": target.document_id, **parameters}
        async with self.lock:
            snapshot = await self._execute(
                target.session_id, tpl.SCH_SNAPSHOT, args, expected_composite_epoch=target.connection_epoch
            )
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("components"), list):
                raise EdaError("CHECK_ERROR", "Gateway schematic snapshot is malformed")
            revision = native128.digest(snapshot)
            self._record_schematic_netlist(target, snapshot.get("netlist", ""), revision)
            confidence = {
                "track": "gateway_read_only",
                "host_certified": False,
                "readiness_mode": snapshot.get("readinessMode", "none"),
                "component_api": snapshot.get("componentApi", "unknown"),
                "writes_enabled": False,
            }
            base = {
                "target": target.model_dump(),
                "revision": revision,
                "complete": True,
                "source": "live_api",
                "confidence": confidence,
            }
            if operation == "inspect_document":
                return {
                    **base,
                    "entities": snapshot["components"],
                    "snapshot": snapshot,
                    "coverage": "Gateway read-only schematic page components/pins and official eda.sch_Netlist; host persistence unverified",
                }
            if operation == "inspect_project":
                return {**base, "project_id": target.project_id, "snapshot": snapshot}
            if operation == "query_schematic_nets":
                return {
                    **base,
                    "source": "authoritative_netlist",
                    "api": "eda.sch_Netlist",
                    "authoritative": True,
                    "endpoints": native128.normalize_netlist(snapshot["netlist"], target, snapshot["components"]),
                }
            if operation == "inspect_pins":
                value = await self._execute(
                    target.session_id, tpl.SCH_PINS, args, expected_composite_epoch=target.connection_epoch
                )
                after = await self._execute(
                    target.session_id, tpl.SCH_SNAPSHOT, args, expected_composite_epoch=target.connection_epoch
                )
                if native128.digest(after) != revision:
                    raise EdaError("SOURCE_CHANGED", "Source revision changed during Gateway pin read")
                if not isinstance(value, dict):
                    raise EdaError("CHECK_ERROR", "Gateway pin response is invalid")
                pins = native128.envelope(value.get("raw")) if value.get("sourceEnvelope") else value.get("pins")
                if not isinstance(pins, list):
                    raise EdaError("CHECK_ERROR", "Gateway pin response did not contain a pin list")
                return {**base, "pins": pins, "api": str(value.get("api") or "eda.sch_PrimitiveComponent.getAllPinsByPrimitiveId")}
            if operation == "check_design":
                raw_check = await self._execute(
                    target.session_id, tpl.SCH_CHECK, args, expected_composite_epoch=target.connection_epoch
                )
                after = await self._execute(
                    target.session_id, tpl.SCH_SNAPSHOT, args, expected_composite_epoch=target.connection_epoch
                )
                if native128.digest(after) != revision:
                    raise EdaError("SOURCE_CHANGED", "Source revision changed during Gateway DRC check")
                findings = raw_check.get("raw") if isinstance(raw_check, dict) else raw_check
                if not isinstance(findings, list):
                    return {
                        **base,
                        "source": "native_check",
                        "complete": False,
                        "status": "incomplete",
                        "reason": "Gateway host sch_Drc.check did not return a detailed findings array; bare boolean cannot pass",
                        "findings": [],
                    }
                return {
                    **base,
                    "source": "native_check",
                    "status": "findings" if findings else "passed",
                    "findings": findings,
                }
            if operation == "search_library":
                devices = await self._execute(
                    target.session_id, tpl.LIBRARY_SEARCH, args, expected_composite_epoch=target.connection_epoch
                )
                if not isinstance(devices, list):
                    raise EdaError("CHECK_ERROR", "Gateway library search did not return a list")
                for item in devices:
                    if isinstance(item, dict) and item.get("uuid") and item.get("libraryUuid"):
                        self.library_ids[(target.session_id, item["uuid"])] = item["libraryUuid"]
                return {**base, "devices": devices}
            if operation == "inspect_library_device":
                library = self.library_ids.get((target.session_id, parameters["device_id"]))
                if not library:
                    raise EdaError("TARGET_MISMATCH", "Search the library in this Gateway session before inspecting its device")
                requested_library = parameters.get("library_id")
                if requested_library is not None and requested_library != library:
                    raise EdaError("TARGET_MISMATCH", "Requested library_uuid does not match searched library readback")
                value = await self._execute(
                    target.session_id,
                    tpl.LIBRARY_DEVICE,
                    {**args, "library_id": library},
                    expected_composite_epoch=target.connection_epoch,
                )
                if not isinstance(value, dict):
                    raise EdaError("CHECK_ERROR", "Gateway library device payload is invalid")
                eligibility = native128.placement_eligibility(value.get("device"), value.get("geometry"))
                return {
                    **base,
                    **value,
                    "placement_eligibility": eligibility,
                    "placement_pin_map": "symbol_geometry_verified" if eligibility["eligible"] else "unverified",
                }
        raise EdaError("UNSUPPORTED_CAPABILITY", "No Gateway schematic reader for this operation")

    async def _read_pcb(self, operation: str, target: Target, parameters: dict) -> dict:
        from ..pcb import (
            compare_schematic_pcb_parity,
            compute_pad_neighborhood,
            extract_pcb_component_pins,
            format_pcb_document_view,
            format_pcb_project_view,
            normalize_pcb_drc_check,
        )
        from ..routing import inspect_open_connections

        if operation not in {
            "inspect_project",
            "inspect_document",
            "inspect_pins",
            "inspect_pcb_pad_neighborhood",
            "inspect_pcb_open_connections",
            "check_design",
        }:
            raise EdaError("UNSUPPORTED_CAPABILITY", f"Operation {operation} is not supported on a Gateway PCB binding")

        args = {"project_id": target.project_id, "document_id": target.document_id}
        async with self.lock:
            snapshot = await self._execute(
                target.session_id, tpl.PCB_SNAPSHOT, args, expected_composite_epoch=target.connection_epoch
            )
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get("components"), list):
                raise EdaError("CHECK_ERROR", "Gateway PCB snapshot is malformed")
            revision = native128.pcb_snapshot_digest(snapshot)
            confidence = {
                "track": "gateway_read_only",
                "host_certified": False,
                "readiness_mode": snapshot.get("readinessMode", "none"),
                "writes_enabled": False,
            }
            base = {
                "target": target.model_dump(),
                "revision": revision,
                "complete": True,
                "source": "live_api",
                "confidence": confidence,
            }
            if operation in {"inspect_document", "inspect_project"}:
                raw_sch, reason = self.fresh_schematic_netlist(target, parameters.get("schematic_netlist"))
                parity = (
                    compare_schematic_pcb_parity(raw_sch, snapshot, project_id=target.project_id)
                    if raw_sch is not None
                    else {"status": "unavailable", "reason": reason}
                )
                if operation == "inspect_document":
                    return {**base, **format_pcb_document_view(snapshot, parity=parity), "snapshot": snapshot}
                return {**base, "project_id": target.project_id, **format_pcb_project_view(snapshot, parity=parity)}
            if operation == "inspect_pins":
                pins = extract_pcb_component_pins(snapshot, parameters["component_id"])
                return {
                    **base,
                    "pins": pins,
                    "api": "eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId",
                    "units": {"native": "mil", "reported": "mm_and_mil", "mm_per_mil": "0.0254"},
                }
            if operation == "inspect_pcb_pad_neighborhood":
                window = compute_pad_neighborhood(
                    snapshot,
                    component_id=parameters.get("component_id"),
                    pad_number=parameters.get("pad_number"),
                    pad_primitive_id=parameters.get("pad_primitive_id"),
                    radius_mm=parameters.get("radius_mm", 2.0),
                    offset=parameters.get("offset", 0),
                    limit=parameters.get("limit", 50),
                )
                return {**base, **window}
            if operation == "inspect_pcb_open_connections":
                drc_norm = None
                if parameters.get("include_drc_cross_check", True):
                    raw_check = await self._execute(
                        target.session_id, tpl.PCB_CHECK, args, expected_composite_epoch=target.connection_epoch
                    )
                    after = await self._execute(
                        target.session_id, tpl.PCB_SNAPSHOT, args, expected_composite_epoch=target.connection_epoch
                    )
                    if native128.pcb_snapshot_digest(after) != revision:
                        raise EdaError("SOURCE_CHANGED", "PCB revision changed during Gateway open-connection DRC cross-check")
                    drc_norm = self._normalize_pcb_check(raw_check, target, revision, normalize_pcb_drc_check)
                report = inspect_open_connections(
                    snapshot,
                    drc_check=drc_norm,
                    net=parameters.get("net"),
                    offset=parameters.get("offset", 0),
                    limit=parameters.get("limit", 100),
                )
                return {**base, **report}
            if operation == "check_design":
                raw_check = await self._execute(
                    target.session_id, tpl.PCB_CHECK, args, expected_composite_epoch=target.connection_epoch
                )
                after = await self._execute(
                    target.session_id, tpl.PCB_SNAPSHOT, args, expected_composite_epoch=target.connection_epoch
                )
                if native128.pcb_snapshot_digest(after) != revision:
                    raise EdaError("SOURCE_CHANGED", "PCB revision changed during Gateway DRC check")
                normalized = self._normalize_pcb_check(raw_check, target, revision, normalize_pcb_drc_check)
                return {**normalized, "confidence": confidence}
        raise EdaError("UNSUPPORTED_CAPABILITY", "No Gateway PCB reader for this operation")

    @staticmethod
    def _normalize_pcb_check(raw_check: Any, target: Target, revision: str, normalize_fn) -> dict:
        if isinstance(raw_check, dict) and raw_check.get("detailed") is False:
            raw = raw_check.get("raw")
            if isinstance(raw, list):
                return {
                    "target": target.model_dump(),
                    "revision": revision,
                    "source": "native_check",
                    "api": "eda.pcb_Drc.check",
                    "complete": True,
                    "status": "findings" if raw else "passed",
                    "findings": raw,
                    "groups": [],
                }
            return {
                "target": target.model_dump(),
                "revision": revision,
                "source": "native_check",
                "api": "eda.pcb_Drc.check",
                "complete": False,
                "status": "incomplete",
                "reason": "Gateway host pcb_Drc.check did not return detailed findings; bare boolean cannot pass",
                "findings": [],
                "groups": [],
            }
        return normalize_fn(raw_check, target, revision)

    async def close(self) -> None:
        proc = self._process
        self._process = None
        if proc is not None:
            try:
                if proc.stdin is not None and not proc.stdin.is_closing():
                    proc.stdin.close()
            except Exception:
                pass
            if proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (TimeoutError, ProcessLookupError, OSError):
                    try:
                        proc.kill()
                        await proc.wait()
                    except (ProcessLookupError, OSError):
                        pass
        self._spawned = False
        self._host = None
        self._port = None
        self.bridge_epoch = None
        self.window_epochs.clear()
        self.window_meta.clear()
        self.library_ids.clear()
        self.schematic_netlists.clear()
        self.epoch = str(uuid.uuid4())
