from __future__ import annotations

import csv
import io
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .settings import Settings


_ADS_LICENSE_VARIABLES = (
    "ADS_LICENSE_FILE",
    "HPEESOF_LM_LICENSE_FILE",
    "AGILEESOFD_LICENSE_FILE",
    "LM_LICENSE_FILE",
)


def discover_local_license_file() -> Path | None:
    """Find a local Keysight license file without parsing or exposing its contents."""
    candidates = (
        Path(r"C:\Program Files\Keysight\EEsof_License_Tools\bin\agileesofd.lic"),
        Path(r"C:\Program Files\Agilent\EEsof_License_Tools\bin\agileesofd.lic"),
    )
    return next((path for path in candidates if path.is_file()), None)


def _registry_installations() -> list[dict[str, str]]:
    if os.name != "nt":
        return []
    import winreg

    found: list[dict[str, str]] = []
    roots = [
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, key_path in roots:
        try:
            key = winreg.OpenKey(hive, key_path)
        except OSError:
            continue
        with key:
            for index in range(winreg.QueryInfoKey(key)[0]):
                try:
                    child_name = winreg.EnumKey(key, index)
                    child = winreg.OpenKey(key, child_name)
                except OSError:
                    continue
                with child:
                    values: dict[str, str] = {}
                    for name in ("DisplayName", "DisplayVersion", "InstallLocation", "Publisher"):
                        try:
                            values[name] = str(winreg.QueryValueEx(child, name)[0])
                        except OSError:
                            values[name] = ""
                    if "Advanced Design System" in values["DisplayName"] and "Keysight" in values["Publisher"]:
                        found.append(values)
    return found


def find_ads_installation(configured: Path | None = None) -> tuple[Path | None, dict[str, str] | None]:
    if configured and configured.is_dir():
        return configured, None
    installations = _registry_installations()
    for entry in installations:
        location = Path(entry.get("InstallLocation", ""))
        if location.is_dir():
            return location.resolve(), entry
    candidates = [
        Path(r"G:\Program Files\Keysight\ADS2026_Update1"),
        Path(r"C:\Program Files\Keysight\ADS2026_Update1"),
        Path(r"C:\Program Files\Keysight\ADS2026"),
    ]
    for candidate in candidates:
        if candidate.is_dir():
            return candidate.resolve(), None
    return None, installations[0] if installations else None


def _run_python_probe(python_exe: Path, install_root: Path) -> dict[str, Any]:
    code = (
        "import importlib.util,json,sys;"
        "names=['keysight.edatoolbox','keysight.ads.de','keysight.ads.dds','keysight.ads.dataset','keysight.ads.emtools'];"
        "print(json.dumps({'python':sys.version.split()[0],'modules':{n:bool(importlib.util.find_spec(n)) for n in names}}))"
    )
    env = dict(os.environ)
    env["HPEESOF_DIR"] = str(install_root)
    env["PATH"] = str(install_root / "bin") + os.pathsep + env.get("PATH", "")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            [str(python_exe), "-c", code],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
            env=env,
            creationflags=creationflags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"ok": False, "error": str(exc)}
    payload: dict[str, Any] = {"ok": result.returncode == 0, "return_code": result.returncode}
    if result.stdout.strip():
        try:
            payload.update(json.loads(result.stdout.strip().splitlines()[-1]))
        except json.JSONDecodeError:
            payload["stdout"] = result.stdout[-2000:]
    if result.stderr.strip():
        payload["stderr"] = result.stderr[-2000:]
    return payload


def _running_ads_processes() -> list[dict[str, Any]]:
    if os.name != "nt":
        return []
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    for image_name in ("hpeesofde.exe", "ads.exe"):
        try:
            result = subprocess.run(
                ["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {image_name}"],
                capture_output=True,
                text=True,
                encoding="mbcs",
                errors="replace",
                timeout=5,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        for row in csv.reader(io.StringIO(result.stdout)):
            if len(row) < 2 or row[0].lower() != image_name:
                continue
            pid = int(row[1].replace(",", ""))
            if pid not in seen:
                rows.append({"name": row[0], "pid": pid})
                seen.add(pid)
    if rows:
        return rows
    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                (
                    "Get-Process -Name hpeesofde,ads -ErrorAction SilentlyContinue | "
                    "Select-Object ProcessName,Id | ConvertTo-Json -Compress"
                ),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    if not result.stdout.strip():
        return []
    try:
        payload = json.loads(result.stdout.strip())
    except json.JSONDecodeError:
        return []
    items = payload if isinstance(payload, list) else [payload]
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("ProcessName") or "")
        pid = int(item.get("Id") or 0)
        if name.lower() in {"hpeesofde", "ads"} and pid > 0 and pid not in seen:
            rows.append({"name": f"{name}.exe", "pid": pid})
            seen.add(pid)
    return rows


def _process_running(image_name: str) -> bool | None:
    if os.name != "nt":
        return None
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH", "/FI", f"IMAGENAME eq {image_name}"],
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=5,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    rows = list(csv.reader(io.StringIO(result.stdout)))
    if result.returncode != 0:
        return None
    return any(
        len(row) >= 2 and row[0].lower() == image_name.lower()
        for row in rows
    )


def _license_registry_flags() -> dict[str, bool]:
    flags = {name: False for name in _ADS_LICENSE_VARIABLES}
    if os.name != "nt":
        return flags
    import winreg

    keys = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\FLEXlm License Manager"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\FLEXlm License Manager"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\FLEXlm License Manager"),
    )
    for hive, key_path in keys:
        try:
            key = winreg.OpenKey(hive, key_path)
        except OSError:
            continue
        with key:
            for name in flags:
                try:
                    value = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    continue
                flags[name] = flags[name] or bool(str(value).strip())
    return flags


def _license_configuration() -> dict[str, Any]:
    environment = {name: bool(os.environ.get(name, "").strip()) for name in _ADS_LICENSE_VARIABLES}
    registry = _license_registry_flags()
    local_license_file = discover_local_license_file()
    tools_root = local_license_file.parent if local_license_file else Path(
        r"C:\Program Files\Keysight\EEsof_License_Tools\bin"
    )
    client_path_configured = any(environment.values()) or any(registry.values())
    return {
        "verified": False,
        "client_path_configured": client_path_configured,
        "environment_variables": environment,
        "registry_values": registry,
        "local_license_tools": tools_root.is_dir(),
        "local_server_file": local_license_file is not None,
        "automatic_local_file_available": local_license_file is not None,
        "license_manager_running": _process_running("lmgrd.exe"),
        "vendor_daemon_running": _process_running("agileesofd.exe"),
        "note": (
            "Availability is verified only by a successful solver run; paths and running "
            "services alone do not prove that a requested feature is licensed."
        ),
    }


def detect_environment(settings: Settings) -> dict[str, Any]:
    root, registry = find_ads_installation(settings.install_root)
    info: dict[str, Any] = {
        "configured_install_root": str(settings.install_root) if settings.install_root else None,
        "install_root": str(root) if root else None,
        "registry": registry,
        "workspace_root": str(settings.workspace_root),
        "workspace_exists": settings.workspace_root.is_dir(),
        "bridge": {
            "host": settings.bridge_host,
            "port": settings.bridge_port,
            "token_configured": bool(settings.bridge_token),
        },
        "running_ads_processes": _running_ads_processes(),
        "license_verified": False,
        "license": _license_configuration(),
    }
    if root is None:
        info["available"] = False
        info["error"] = "Keysight ADS installation was not found"
        return info
    paths = {
        "ads_exe": root / "bin" / "ads.exe",
        "hpeesofsim_exe": root / "bin" / "hpeesofsim.exe",
        "ads_python": root / "tools" / "python" / "python.exe",
        "python_api_docs": root / "doc" / "python" / "de" / "html" / "index.html",
        "edatoolbox_docs": root / "doc" / "python" / "edatoolbox" / "html" / "index.html",
    }
    info["paths"] = {name: {"path": str(path), "exists": path.exists()} for name, path in paths.items()}
    info["available"] = paths["ads_exe"].is_file() and paths["hpeesofsim_exe"].is_file()
    if paths["ads_python"].is_file():
        info["python_probe"] = _run_python_probe(paths["ads_python"], root)
    return info
