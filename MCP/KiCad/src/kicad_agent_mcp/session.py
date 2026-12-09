"""Discover, launch, and attach to local KiCad IPC editor sessions."""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import cli
from .project import Project

_TRUE_VALUES = {"1", "true", "yes", "on"}
_FALSE_VALUES = {"0", "false", "no", "off"}
_SOCKET_PATTERN = re.compile(r"(?i)[/\\]kicad[/\\]api(?:-\d+)?\.sock$")
_VERSION_SERIES = re.compile(r"^(\d+\.\d+)")
_KICAD_PROCESS_NAMES = {"kicad", "pcbnew", "eeschema", "kicad.exe", "pcbnew.exe", "eeschema.exe"}
_PROBE_TIMEOUT_MS = 1500
_OPERATION_TIMEOUT_MS = 5000
_POLL_INTERVAL_S = 0.4

# Remember the last working socket per (kind, normalized_document_path) inside this server process.
_session_sockets: dict[tuple[str, str], str] = {}
# Keep references to intentionally detached GUI editor processes until they exit.
_launched_processes: list[subprocess.Popen] = []


@dataclass(frozen=True)
class SessionConnection:
    connection: Any
    editor: Any
    document: Path
    socket: str
    launched: bool
    api_config_updated: bool


def auto_launch_enabled(override: bool | None = None) -> bool:
    if override is not None:
        return override
    raw = os.environ.get("KICAD_MCP_AUTO_LAUNCH", "true").strip().casefold()
    if raw in _TRUE_VALUES:
        return True
    if raw in _FALSE_VALUES:
        return False
    raise ValueError("KICAD_MCP_AUTO_LAUNCH must be a boolean value (true/false)")


def launch_timeout_seconds() -> float:
    raw = os.environ.get("KICAD_MCP_LAUNCH_TIMEOUT", "30").strip()
    try:
        timeout = float(raw)
    except ValueError as exc:
        raise ValueError("KICAD_MCP_LAUNCH_TIMEOUT must be a positive number of seconds") from exc
    if not math.isfinite(timeout) or timeout <= 0 or timeout > 300:
        raise ValueError("KICAD_MCP_LAUNCH_TIMEOUT must be between 0 and 300 seconds")
    return timeout


def _normalize_socket(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    return text if text.startswith("ipc://") else f"ipc://{text}"


def _socket_key(socket: str) -> str:
    if platform.system() == "Windows":
        return socket.replace("/", "\\").casefold()
    return socket


def _path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def _same_path(left: Path, right: Path) -> bool:
    try:
        if left.exists() and right.exists():
            return os.path.samefile(left, right)
    except OSError:
        pass
    try:
        return _path_key(left) == _path_key(right)
    except OSError:
        return os.path.normcase(str(left)) == os.path.normcase(str(right))


def explicit_socket(kind: str) -> str | None:
    kind_var = f"KICAD_MCP_{'PCB' if kind == 'pcb' else 'SCH'}_SOCKET"
    return _normalize_socket(os.environ.get(kind_var)) or _normalize_socket(os.environ.get("KICAD_API_SOCKET"))


def _default_socket_path() -> str:
    if platform.system() == "Windows":
        return f"ipc://{tempfile.gettempdir()}\\kicad\\api.sock"
    home = os.environ.get("HOME")
    if home:
        flatpak = Path(home) / ".var/app/org.kicad.KiCad/cache/tmp/kicad/api.sock"
        if flatpak.exists():
            return f"ipc://{flatpak}"
    return "ipc:///tmp/kicad/api.sock"


def _scan_active_sockets() -> list[str]:
    found: list[str] = []
    if platform.system() == "Windows":
        try:
            for name in os.listdir(r"\\.\pipe\\"):
                if _SOCKET_PATTERN.search(name):
                    found.append(f"ipc://{name}")
        except OSError:
            pass
        return found

    directories = [Path("/tmp/kicad"), Path(tempfile.gettempdir()) / "kicad"]
    home = os.environ.get("HOME")
    if home:
        directories.append(Path(home) / ".var/app/org.kicad.KiCad/cache/tmp/kicad")
    sessions_root = Path(tempfile.gettempdir()) / "kicad-mcp-sessions"
    if sessions_root.is_dir():
        for entry in sorted(sessions_root.iterdir()):
            candidate_dir = entry / "kicad"
            if candidate_dir.is_dir():
                directories.append(candidate_dir)
    for directory in directories:
        if not directory.is_dir():
            continue
        for pattern in ("api.sock", "api-*.sock"):
            for sock in sorted(directory.glob(pattern)):
                found.append(f"ipc://{sock}")
    return found


def active_sockets() -> list[str]:
    return _scan_active_sockets()


def discover_sockets(kind: str, expected: Path | None = None) -> tuple[list[str], bool]:
    pinned = explicit_socket(kind)
    if pinned is not None:
        return [pinned], True

    ordered: list[str] = []
    seen: set[str] = set()

    def add(candidate: str | None) -> None:
        if not candidate:
            return
        key = _socket_key(candidate)
        if key not in seen:
            seen.add(key)
            ordered.append(candidate)

    if expected is not None:
        add(_session_sockets.get((kind, _path_key(expected))))
    add(_default_socket_path())
    for scanned in _scan_active_sockets():
        add(scanned)
    return ordered, False


def _version_sort_key(path: Path) -> tuple[int, ...]:
    version_name = path.parents[1].name
    parts: list[int] = []
    for chunk in version_name.split("."):
        digits = "".join(ch for ch in chunk if ch.isdigit())
        parts.append(int(digits) if digits else -1)
    return tuple(parts)


def editor_executable(kind: str) -> Path:
    if kind not in ("pcb", "schematic"):
        raise ValueError(f"Unsupported KiCad editor kind: {kind}")
    env_var = "KICAD_MCP_PCB_EDITOR" if kind == "pcb" else "KICAD_MCP_SCH_EDITOR"
    stem = "pcbnew" if kind == "pcb" else "eeschema"
    configured = os.environ.get(env_var)
    if configured:
        path = Path(configured)
        if path.is_absolute() and path.is_file():
            return path
        raise ValueError(f"{env_var} must point to an existing executable by absolute path")

    system = platform.system()
    binary_name = f"{stem}.exe" if system == "Windows" else stem

    try:
        cli_path = Path(cli.executable())
    except ValueError:
        cli_path = None

    if cli_path is not None:
        sibling = cli_path.parent / binary_name
        if sibling.is_file():
            return sibling
        if system == "Darwin":
            app_bin = cli_path.parent.parent / "Applications" / f"{stem}.app" / "Contents" / "MacOS" / stem
            if app_bin.is_file():
                return app_bin

    found = shutil.which(binary_name) or shutil.which(stem)
    if found:
        return Path(found)

    if system == "Windows":
        candidates: list[Path] = []
        for root_env in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
            root_val = os.environ.get(root_env)
            if not root_val:
                continue
            base = Path(root_val) / ("Programs/KiCad" if root_env == "LOCALAPPDATA" else "KiCad")
            if base.is_dir():
                candidates.extend(base.glob(f"*/bin/{binary_name}"))
        candidates.sort(key=_version_sort_key, reverse=True)
        for candidate in candidates:
            if candidate.is_file():
                return candidate
    elif system == "Darwin":
        for candidate in (
            Path(f"/Applications/KiCad/KiCad.app/Contents/Applications/{stem}.app/Contents/MacOS/{stem}"),
            Path(f"/Applications/KiCad/KiCad.app/Contents/MacOS/{stem}"),
        ):
            if candidate.is_file():
                return candidate

    raise ValueError(
        f"Could not locate KiCad {kind} editor executable ({binary_name}). "
        f"Set KICAD_MCP_CLI or {env_var}."
    )


def kicad_config_series(workspace: Path | None = None, editor_path: Path | None = None) -> str | None:
    if editor_path is not None and len(editor_path.parents) >= 2:
        match = _VERSION_SERIES.fullmatch(editor_path.parents[1].name)
        if match:
            return match.group(1)
    if editor_path is not None:
        cli_name = "kicad-cli.exe" if platform.system() == "Windows" else "kicad-cli"
        sibling_cli = editor_path.parent / cli_name
        if sibling_cli.is_file():
            try:
                result = subprocess.run(
                    [str(sibling_cli), "version"], cwd=workspace or Path.cwd(),
                    stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                    errors="replace", timeout=15, check=False, shell=False,
                )
                match = _VERSION_SERIES.match(result.stdout.strip())
                if result.returncode == 0 and match:
                    return match.group(1)
            except OSError:
                pass
    try:
        raw = cli.version(workspace or Path.cwd())
        match = _VERSION_SERIES.match(raw.strip())
        if match:
            return match.group(1)
    except (OSError, ValueError):
        pass
    return None


def kicad_common_config_path(series: str) -> Path:
    custom = os.environ.get("KICAD_CONFIG_HOME")
    if custom:
        return Path(custom) / series / "kicad_common.json"
    system = platform.system()
    if system == "Windows":
        appdata = os.environ.get("APPDATA")
        root = Path(appdata) if appdata else (Path.home() / "AppData" / "Roaming")
        return root / "kicad" / series / "kicad_common.json"
    if system == "Darwin":
        return Path.home() / "Library" / "Preferences" / "kicad" / series / "kicad_common.json"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    root = Path(xdg) if xdg else (Path.home() / ".config")
    return root / "kicad" / series / "kicad_common.json"


def ensure_api_server_enabled(workspace: Path, editor_path: Path) -> tuple[Path | None, bool]:
    series = kicad_config_series(workspace, editor_path)
    if not series:
        return None, False
    config_path = kicad_common_config_path(series)
    if config_path.is_file():
        try:
            data = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ValueError(f"Could not read KiCad config file {config_path}: {exc}") from exc
        if not isinstance(data, dict):
            raise ValueError(f"Unexpected KiCad config format in {config_path}")
        api = data.get("api")
        if isinstance(api, dict) and api.get("enable_server") is True:
            return config_path, False
        updated_api = dict(api) if isinstance(api, dict) else {}
        updated_api["enable_server"] = True
        data["api"] = updated_api
    else:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        data = {"api": {"enable_server": True}}

    payload = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=config_path.parent,
            prefix=".kicad_common-", suffix=".tmp", delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(payload)
        os.replace(tmp_path, config_path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
    return config_path, True


def _windows_running_kicad_processes() -> list[dict[str, Any]]:
    from ctypes import wintypes

    th32cs_snapprocess = 0x00000002
    ulong_ptr = getattr(
        wintypes, "ULONG_PTR",
        ctypes.c_ulonglong if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_ulong,
    )

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ulong_ptr),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * wintypes.MAX_PATH),
        ]

    kernel32 = ctypes.windll.kernel32
    snapshot = kernel32.CreateToolhelp32Snapshot(th32cs_snapprocess, 0)
    if snapshot == wintypes.HANDLE(-1).value:
        return []
    found: list[dict[str, Any]] = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
            while True:
                name = entry.szExeFile
                if name.casefold() in _KICAD_PROCESS_NAMES:
                    found.append({"pid": int(entry.th32ProcessID), "name": name})
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snapshot)
    return found


def running_kicad_processes() -> list[dict[str, Any]]:
    system = platform.system()
    if system == "Windows":
        try:
            return _windows_running_kicad_processes()
        except Exception:
            return []
    try:
        result = subprocess.run(
            ["ps", "-eo", "pid=,comm="], stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=5, check=False,
        )
    except OSError:
        return []
    if result.returncode != 0:
        return []
    found: list[dict[str, Any]] = []
    for line in result.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        comm = Path(parts[1].strip()).name
        if comm.casefold() in _KICAD_PROCESS_NAMES:
            found.append({"pid": int(parts[0]), "name": comm})
    return found


def _document_lock_files(expected: Path) -> list[Path]:
    candidates = [
        expected.parent / f"~{expected.name}.lck",
        expected.parent / f".{expected.name}.lck",
    ]
    return [path for path in candidates if path.is_file()]


def close_connection(connection: Any) -> None:
    if connection is None:
        return
    try:
        if hasattr(connection, "close"):
            connection.close()
            return
        client = getattr(connection, "_client", None)
        if client is not None and getattr(client, "_connected", False):
            conn = getattr(client, "_conn", None)
            if conn is not None:
                conn.close()
            client._connected = False
    except Exception:
        pass


def _upgrade_timeout(connection: Any, timeout_ms: int) -> None:
    try:
        client = getattr(connection, "_client", None)
        if client is None:
            return
        client._timeout_ms = timeout_ms
        conn = getattr(client, "_conn", None)
        if conn is not None:
            conn.send_timeout = timeout_ms
            conn.recv_timeout = timeout_ms
    except Exception:
        pass


def _resolve_editor_path(connection: Any, editor: Any) -> Path | None:
    live_path = Path(editor.name)
    if not live_path.is_absolute():
        live_path = Path(connection.get_project(editor.document).path) / live_path
    if not live_path.is_absolute():
        return None
    try:
        return live_path.resolve()
    except OSError:
        return live_path


def _is_not_ready_error(exc: Exception) -> bool:
    return "not ready to reply" in str(exc).casefold()


def _probe_socket(
    kicad_cls: Any, socket: str, kind: str, expected: Path, timeout_ms: int,
) -> tuple[str, Any, Any, Path | None, str]:
    connection = None
    try:
        connection = kicad_cls(socket_path=socket, client_name="eda-agent-hub-kicad", timeout_ms=timeout_ms)
        connection.ping()
    except Exception as exc:
        close_connection(connection)
        if _is_not_ready_error(exc):
            return "starting", None, None, None, str(exc)
        return "unreachable", None, None, None, str(exc)

    if kind == "schematic" and not hasattr(connection, "get_schematic"):
        close_connection(connection)
        raise ValueError("Live schematic edits require the KiCad 11 development IPC binding")

    try:
        editor = connection.get_board() if kind == "pcb" else connection.get_schematic()
        live_path = _resolve_editor_path(connection, editor)
    except Exception as exc:
        close_connection(connection)
        if _is_not_ready_error(exc):
            return "starting", None, None, None, str(exc)
        return "occupied", None, None, None, str(exc)

    if live_path is not None and _same_path(live_path, expected):
        _upgrade_timeout(connection, _OPERATION_TIMEOUT_MS)
        return "matched", connection, editor, live_path, ""

    close_connection(connection)
    return "occupied", None, None, live_path, f"open {kind} does not match: {live_path}"


def _isolated_session_dir(kind: str, expected: Path) -> Path:
    digest = hashlib.sha256(f"{kind}:{_path_key(expected)}".encode("utf-8")).hexdigest()[:12]
    session_dir = Path(tempfile.gettempdir()) / "kicad-mcp-sessions" / f"{kind}-{digest}"
    (session_dir / "kicad").mkdir(parents=True, exist_ok=True)
    return session_dir


def _spawn_editor(editor_path: Path, expected: Path, isolated_temp: Path | None) -> subprocess.Popen:
    env = None
    if isolated_temp is not None:
        env = {
            **os.environ,
            "TEMP": str(isolated_temp),
            "TMP": str(isolated_temp),
            "TMPDIR": str(isolated_temp),
        }
    kwargs: dict[str, Any] = {
        "cwd": str(expected.parent),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
        "env": env,
    }
    if platform.system() == "Windows":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    process = subprocess.Popen([str(editor_path), str(expected)], **kwargs)
    _launched_processes[:] = [proc for proc in _launched_processes if proc.poll() is None]
    _launched_processes.append(process)
    return process


def _wait_schematic_libraries(connection: Any, deadline: float) -> None:
    if not hasattr(connection, "wait_for_libraries"):
        return
    remaining = min(max(deadline - time.monotonic(), 0.0), 10.0)
    if remaining < 0.5:
        return
    try:
        from kipy.proto.common.types.library_types_pb2 import LibraryType
        connection.wait_for_libraries(LibraryType.LT_SYMBOL, interval_ms=250, timeout_s=remaining)
    except Exception:
        # Library status polling is best-effort for freshly launched GUI sessions.
        pass


def _cache_socket(kind: str, expected: Path, socket: str) -> None:
    _session_sockets[(kind, _path_key(expected))] = socket


def _evict_cached_socket(kind: str, expected: Path, socket: str) -> None:
    key = (kind, _path_key(expected))
    cached = _session_sockets.get(key)
    if cached is not None and _socket_key(cached) == _socket_key(socket):
        _session_sockets.pop(key, None)


def connect_session(
    project: Project, kind: str, auto_launch: bool | None = None,
) -> SessionConnection:
    if kind not in ("pcb", "schematic"):
        raise ValueError(f"Unsupported KiCad editor kind: {kind}")
    expected = project.document(kind)
    try:
        from kipy import KiCad
    except ImportError as exc:
        raise ValueError("Install the KiCad IPC Python binding") from exc

    if kind == "schematic" and not hasattr(KiCad, "get_schematic"):
        raise ValueError("Live schematic edits require the KiCad 11 development IPC binding")

    candidates, pinned = discover_sockets(kind, expected)
    probe_timeout = _OPERATION_TIMEOUT_MS if pinned else _PROBE_TIMEOUT_MS
    occupied_sockets: set[str] = set()
    starting_sockets: list[str] = []
    mismatched_paths: list[Path] = []
    last_error = ""

    for socket in candidates:
        status, connection, editor, live_path, detail = _probe_socket(
            KiCad, socket, kind, expected, probe_timeout,
        )
        if status == "matched":
            _cache_socket(kind, expected, socket)
            return SessionConnection(connection, editor, expected, socket, launched=False, api_config_updated=False)
        if status == "starting":
            starting_sockets.append(socket)
            last_error = detail
        elif status == "occupied":
            occupied_sockets.add(_socket_key(socket))
            if live_path is not None:
                mismatched_paths.append(live_path)
            last_error = detail
            _evict_cached_socket(kind, expected, socket)
        else:
            last_error = detail
            _evict_cached_socket(kind, expected, socket)

    timeout = launch_timeout_seconds()

    # If a KiCad instance is already starting up on a discovered socket, let it finish booting first.
    if starting_sockets:
        deadline = time.monotonic() + timeout
        pending = list(starting_sockets)
        while pending and time.monotonic() < deadline:
            time.sleep(_POLL_INTERVAL_S)
            still_starting: list[str] = []
            for socket in pending:
                status, connection, editor, live_path, detail = _probe_socket(
                    KiCad, socket, kind, expected, probe_timeout,
                )
                if status == "matched":
                    _cache_socket(kind, expected, socket)
                    return SessionConnection(
                        connection, editor, expected, socket, launched=False, api_config_updated=False,
                    )
                if status == "starting":
                    still_starting.append(socket)
                elif status == "occupied":
                    occupied_sockets.add(_socket_key(socket))
                    if live_path is not None:
                        mismatched_paths.append(live_path)
                last_error = detail
            pending = still_starting

    if pinned:
        if mismatched_paths:
            raise ValueError(f"KiCad's open {kind} does not match the requested project: {mismatched_paths[0]}")
        raise ValueError(f"KiCad {kind} IPC request failed: {last_error or 'unable to connect'}")

    if not auto_launch_enabled(auto_launch):
        if mismatched_paths:
            raise ValueError(f"KiCad's open {kind} does not match the requested project: {mismatched_paths[0]}")
        raise ValueError(
            f"KiCad {kind} IPC is not connected and auto-launch is disabled (KICAD_MCP_AUTO_LAUNCH=false): "
            f"{last_error or 'no running KiCad IPC server found'}"
        )

    running = running_kicad_processes()
    if not occupied_sockets and running and _document_lock_files(expected):
        raise ValueError(
            f"KiCad is already running with {expected.name} locked, but its IPC API server is not responding. "
            "Enable 'Enable KiCad API' in KiCad Preferences > Plugins and restart KiCad."
        )

    editor_path = editor_executable(kind)
    _, config_updated = ensure_api_server_enabled(project.workspace, editor_path)

    use_isolated = bool(occupied_sockets or running)
    isolated_dir = _isolated_session_dir(kind, expected) if use_isolated else None
    target_socket = (
        f"ipc://{isolated_dir / 'kicad' / 'api.sock'}"
        if isolated_dir is not None
        else _default_socket_path()
    )

    process = _spawn_editor(editor_path, expected, isolated_dir)
    deadline = time.monotonic() + timeout
    wait_error = ""

    while time.monotonic() < deadline:
        poll_sockets = [target_socket]
        for scanned in _scan_active_sockets():
            key = _socket_key(scanned)
            if key not in occupied_sockets and key != _socket_key(target_socket):
                poll_sockets.append(scanned)

        for socket in poll_sockets:
            status, connection, editor, _, detail = _probe_socket(
                KiCad, socket, kind, expected, _PROBE_TIMEOUT_MS,
            )
            if status == "matched":
                if kind == "schematic":
                    _wait_schematic_libraries(connection, deadline)
                _cache_socket(kind, expected, socket)
                return SessionConnection(
                    connection, editor, expected, socket,
                    launched=True, api_config_updated=config_updated,
                )
            if detail:
                wait_error = detail

        exit_code = process.poll()
        if exit_code not in (None, 0):
            raise ValueError(
                f"Launched KiCad {kind} editor ({editor_path}) exited with code {exit_code} "
                f"before IPC became ready: {wait_error or 'no IPC response'}"
            )
        time.sleep(_POLL_INTERVAL_S)

    raise ValueError(
        f"Timed out after {timeout:.0f}s waiting for launched KiCad {kind} editor ({editor_path}) "
        f"to open {expected.name} on {target_socket}: {wait_error or 'no IPC response'}"
    )
