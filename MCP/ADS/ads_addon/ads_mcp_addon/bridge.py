from __future__ import annotations

import json
import os
import platform
import queue
import socketserver
import tempfile
import threading
import time
import traceback
from pathlib import Path
from typing import Any


__version__ = "0.3.0"
PACKAGE_ROOT = Path(__file__).resolve().parents[2]
_CONFIG_ENV = os.environ.get("ADS_MCP_BRIDGE_CONFIG", "").strip()
CONFIG_PATH = Path(_CONFIG_ENV) if _CONFIG_ENV else PACKAGE_ROOT / ".runtime" / "bridge_config.json"


def _load_config() -> dict[str, Any]:
    if not CONFIG_PATH.is_file():
        return {}
    try:
        value = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


_CONFIG = _load_config()
HOST = os.environ.get("ADS_MCP_HOST", str(_CONFIG.get("host") or "127.0.0.1"))
PORT = int(os.environ.get("ADS_MCP_PORT", str(_CONFIG.get("port") or "48326")))
TOKEN = (os.environ.get("ADS_MCP_TOKEN") or str(_CONFIG.get("token") or "")).strip()
WORKSPACE_ROOT = os.environ.get("ADS_MCP_WORKSPACE", str(_CONFIG.get("workspace_root") or ""))
MAX_MESSAGE_BYTES = int(
    os.environ.get("ADS_MCP_MAX_MESSAGE_BYTES", str(_CONFIG.get("max_message_bytes") or 16 * 1024 * 1024))
)
REQUEST_TIMEOUT = float(os.environ.get("ADS_MCP_TIMEOUT", str(_CONFIG.get("timeout") or "60")))
LOG_PATH = os.environ.get("ADS_MCP_BRIDGE_LOG", str(Path(tempfile.gettempdir()) / "ads_mcp_bridge.log"))

_SERVER: socketserver.TCPServer | None = None
_SERVER_THREAD: threading.Thread | None = None
_TIMER: Any | None = None
_START_TIME = 0.0
_PROCESSED = 0
_QUEUE: queue.Queue["DispatchItem"] = queue.Queue()


def _log(message: str) -> None:
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except Exception:
        pass


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(item) for item in value]
    return repr(value)


def _within_workspace(path: str) -> Path:
    if not WORKSPACE_ROOT:
        raise RuntimeError("ADS_MCP_WORKSPACE must be configured before live workspace writes are allowed")
    root = Path(WORKSPACE_ROOT).expanduser().resolve(strict=False)
    candidate = Path(path).expanduser().resolve(strict=False)
    try:
        common = os.path.commonpath([os.path.normcase(str(root)), os.path.normcase(str(candidate))])
    except ValueError as exc:
        raise ValueError("path is outside ADS_MCP_WORKSPACE") from exc
    if common != os.path.normcase(str(root)):
        raise ValueError("path is outside ADS_MCP_WORKSPACE")
    return candidate


class DispatchItem:
    def __init__(self, method: str, params: dict[str, Any]):
        self.method = method
        self.params = params
        self.event = threading.Event()
        self.result: dict[str, Any] | None = None
        self.error: BaseException | None = None


def _workspace() -> Any | None:
    import keysight.ads.de as de

    if de.workspace_is_open():
        active_workspace = getattr(de, "active_workspace", None)
        if active_workspace is None:
            active_workspace = getattr(de, "get_active_workspace", None)
        if active_workspace is None:
            raise RuntimeError("The installed ADS Python API does not expose an active workspace accessor")
        return active_workspace()
    return None


def _workspace_info() -> dict[str, Any]:
    workspace = _workspace()
    if workspace is None:
        return {"workspace_open": False, "path": None, "libraries": [], "writable_libraries": []}
    library_names = sorted(str(name) for name in getattr(workspace, "library_names", set()))
    writable_names = sorted(str(name) for name in getattr(workspace, "writable_library_names", set()))
    return {
        "workspace_open": True,
        "path": str(getattr(workspace, "path", "")),
        "libraries": library_names,
        "writable_libraries": writable_names,
    }


def _list_cells(library_name: str) -> dict[str, Any]:
    workspace = _workspace()
    if workspace is None:
        raise RuntimeError("No ADS workspace is open")
    library = workspace.libraries[library_name]
    cells = []
    for cell in library.cells:
        views = []
        for view in cell.views:
            views.append(
                {
                    "name": str(getattr(view, "view_name", "")),
                    "is_design": bool(getattr(view, "is_design_view", False)),
                    "is_schematic": bool(getattr(view, "is_schematic_view", False)),
                    "is_layout": bool(getattr(view, "is_layout_view", False)),
                }
            )
        cells.append({"name": str(getattr(cell, "cell_name", "")), "views": views})
    return {"library": library_name, "count": len(cells), "cells": cells}


def _handle(method: str, params: dict[str, Any]) -> dict[str, Any]:
    import keysight.ads.de as de

    if not TOKEN:
        raise RuntimeError("ADS MCP bridge token is not configured; restart ADS after generating bridge_config.json")
    if params.get("token") != TOKEN:
        raise RuntimeError("invalid ADS MCP token")
    if method == "ping":
        return {
            "bridge_version": __version__,
            "ads_python": platform.python_version(),
            "is_pde_app": bool(de.is_pde_app()),
            "hpeesof_dir": str(de.hpeesof_path()),
            "workspace_open": bool(de.workspace_is_open()),
            "token_configured": True,
            "processed": _PROCESSED,
            "uptime_seconds": int(time.time() - _START_TIME),
            "log_path": LOG_PATH,
            "config_path": str(CONFIG_PATH),
        }
    if method == "session_info":
        return {"bridge": _handle("ping", params), "workspace": _workspace_info()}
    if method == "workspace_info":
        return _workspace_info()
    if method == "list_cells":
        name = str(params.get("library_name") or "").strip()
        if not name:
            raise ValueError("library_name must be non-empty")
        return _list_cells(name)
    if method == "design_info":
        from .design_ops import design_info

        return design_info(params)
    if method == "open_design_window":
        from .design_ops import open_design_window

        return open_design_window(params)
    if method == "create_design":
        from .design_ops import create_design

        return create_design(params)
    if method == "edit_design":
        from .design_ops import edit_design

        return edit_design(params)
    if method == "add_simulation_controller":
        from .design_ops import add_simulation_controller

        return add_simulation_controller(params)
    if method == "ui_list_windows":
        from .ui_ops import list_windows

        return list_windows(params)
    if method == "ui_list_actions":
        from .ui_ops import list_actions

        return list_actions(params)
    if method == "ui_trigger_action":
        from .ui_ops import trigger_action

        return trigger_action(params)
    if method == "ui_click_button":
        from .ui_ops import click_button

        return click_button(params)
    if method == "ui_manage_window":
        from .ui_ops import manage_window

        return manage_window(params)
    if method == "generate_layout":
        from .ui_ops import generate_layout

        return generate_layout(params)
    if method == "run_em":
        from .ui_ops import run_em

        return run_em(params)
    if method == "dds_info":
        from .dds_ops import info

        if params.get("file_path"):
            params = {**params, "file_path": str(_within_workspace(str(params["file_path"])))}
        return info(params)
    if method == "dds_save":
        from .dds_ops import save

        params = {**params, "file_path": str(_within_workspace(str(params.get("file_path") or "")))}
        return save(params)
    if method == "dds_export_image":
        from .dds_ops import export_image

        params = {
            **params,
            "file_path": str(_within_workspace(str(params.get("file_path") or ""))),
            "output_path": str(_within_workspace(str(params.get("output_path") or ""))),
        }
        Path(params["output_path"]).parent.mkdir(parents=True, exist_ok=True)
        return export_image(params)
    if method == "close_workspace":
        if params.get("confirmation") != "CLOSE_CURRENT_WORKSPACE":
            raise RuntimeError("confirmation must equal CLOSE_CURRENT_WORKSPACE")
        if not de.workspace_is_open():
            return {"closed": False, "reason": "no workspace is open"}
        previous = _workspace_info()
        de.close_workspace()
        return {"closed": True, "previous": previous, "workspace": _workspace_info()}
    if method in {"create_workspace", "open_workspace"}:
        if not TOKEN:
            raise RuntimeError("ADS_MCP_TOKEN must be configured before live workspace writes are allowed")
        path = _within_workspace(str(params.get("path") or ""))
        if de.workspace_is_open():
            if not bool(params.get("force", False)):
                raise RuntimeError("An ADS workspace is already open; set force=true with the confirmation phrase to replace it")
            if params.get("confirmation") != "CLOSE_CURRENT_WORKSPACE":
                raise RuntimeError("confirmation must equal CLOSE_CURRENT_WORKSPACE when force=true")
            de.close_workspace()
        if method == "create_workspace":
            workspace = de.create_workspace(str(path))
        else:
            if not path.is_dir():
                raise FileNotFoundError(str(path))
            workspace = de.open_workspace(str(path))
        workspace.open()
        return _workspace_info()
    raise ValueError(f"unknown ADS MCP bridge method: {method}")


def _drain_queue() -> None:
    global _PROCESSED
    for _ in range(20):
        try:
            item = _QUEUE.get_nowait()
        except queue.Empty:
            return
        try:
            item.result = _jsonable(_handle(item.method, item.params))
            _PROCESSED += 1
        except BaseException as exc:
            item.error = exc
            _log(f"request {item.method} failed: {exc}\n{traceback.format_exc()}")
        finally:
            item.event.set()


def _read_message(sock: Any) -> dict[str, Any]:
    chunks = []
    total = 0
    while True:
        chunk = sock.recv(4096)
        if not chunk:
            raise RuntimeError("socket closed before a complete message was received")
        newline = chunk.find(b"\n")
        if newline >= 0:
            chunks.append(chunk[:newline])
            break
        chunks.append(chunk)
        total += len(chunk)
        if total > MAX_MESSAGE_BYTES:
            raise RuntimeError("message exceeded ADS_MCP_MAX_MESSAGE_BYTES")
    message = json.loads(b"".join(chunks).decode("utf-8"))
    if not isinstance(message, dict):
        raise RuntimeError("protocol message must be a JSON object")
    return message


def _send_message(sock: Any, payload: dict[str, Any]) -> None:
    data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
    sock.sendall(data)


class RequestHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        request_id = None
        try:
            message = _read_message(self.request)
            request_id = message.get("id")
            method = message.get("method")
            params = message.get("params") or {}
            if not isinstance(method, str) or not isinstance(params, dict):
                raise ValueError("method must be a string and params must be an object")
            item = DispatchItem(method, params)
            _QUEUE.put(item)
            if not item.event.wait(REQUEST_TIMEOUT):
                raise TimeoutError("ADS main-thread dispatcher timed out")
            if item.error is not None:
                raise item.error
            _send_message(self.request, {"id": request_id, "ok": True, "result": item.result or {}})
        except Exception as exc:
            _send_message(
                self.request,
                {"id": request_id, "ok": False, "error": {"type": type(exc).__name__, "message": str(exc)}},
            )


class ThreadedServer(socketserver.ThreadingMixIn, socketserver.TCPServer):
    allow_reuse_address = True
    daemon_threads = True


def start_bridge() -> dict[str, Any]:
    global _SERVER, _SERVER_THREAD, _TIMER, _START_TIME
    if _SERVER is not None:
        return {"started": False, "message": "bridge is already running", "host": HOST, "port": PORT}
    if HOST not in {"127.0.0.1", "localhost", "::1"}:
        raise RuntimeError("ADS MCP bridge only supports loopback hosts")
    from PySide6.QtCore import QTimer

    _TIMER = QTimer()
    _TIMER.setInterval(50)
    _TIMER.timeout.connect(_drain_queue)
    _TIMER.start()
    _SERVER = ThreadedServer((HOST, PORT), RequestHandler)
    _SERVER_THREAD = threading.Thread(target=_SERVER.serve_forever, name="AdsMcpBridge", daemon=True)
    _SERVER_THREAD.start()
    _START_TIME = time.time()
    _log(f"bridge {__version__} started on {HOST}:{PORT}")
    return {"started": True, "host": HOST, "port": PORT, "log_path": LOG_PATH}


def stop_bridge() -> None:
    global _SERVER, _SERVER_THREAD, _TIMER
    server = _SERVER
    thread = _SERVER_THREAD
    _SERVER = None
    _SERVER_THREAD = None
    if _TIMER is not None:
        _TIMER.stop()
        _TIMER = None
    if server is not None:
        server.shutdown()
        server.server_close()
    if thread is not None and thread is not threading.current_thread():
        thread.join(timeout=2)
    _log("bridge stopped")
