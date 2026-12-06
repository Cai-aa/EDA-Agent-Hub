from __future__ import annotations

import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .environment import discover_local_license_file, find_ads_installation
from .settings import Settings


WORKER_SCRIPT = Path(__file__).with_name("worker.py")


def worker_runtime(settings: Settings) -> tuple[Path, Path, dict[str, str]]:
    install_root, _ = find_ads_installation(settings.install_root)
    if install_root is None:
        raise RuntimeError("Keysight ADS installation was not found")
    python_exe = install_root / "tools" / "python" / "python.exe"
    if not python_exe.is_file():
        raise RuntimeError(f"ADS bundled Python was not found: {python_exe}")
    env = dict(os.environ)
    env["HPEESOF_DIR"] = str(install_root)
    env["PATH"] = str(install_root / "bin") + os.pathsep + env.get("PATH", "")
    if not env.get("ADS_LICENSE_FILE"):
        local_license_file = discover_local_license_file()
        if local_license_file:
            env["ADS_LICENSE_FILE"] = str(local_license_file)
    env.setdefault("PYTHONUTF8", "1")
    return install_root, python_exe, env


def worker_command(python_exe: Path, action: str, request_path: Path, result_path: Path) -> list[str]:
    return [
        str(python_exe),
        str(WORKER_SCRIPT),
        "--action",
        action,
        "--request",
        str(request_path),
        "--result",
        str(result_path),
    ]


def run_worker(settings: Settings, action: str, payload: dict[str, Any], *, timeout: float = 120.0) -> dict[str, Any]:
    settings.ensure_workspace()
    install_root, python_exe, env = worker_runtime(settings)
    payload = {**payload, "install_root": str(install_root)}
    temp_root = settings.workspace_root / ".worker-tmp"
    temp_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="ads-worker-", dir=temp_root, ignore_cleanup_errors=True) as temporary:
        directory = Path(temporary)
        request_path = directory / "request.json"
        result_path = directory / "result.json"
        stdout_path = directory / "worker.stdout.log"
        stderr_path = directory / "worker.stderr.log"
        request_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0
        )
        with stdout_path.open("w", encoding="utf-8") as stdout_handle, stderr_path.open(
            "w", encoding="utf-8"
        ) as stderr_handle:
            process = subprocess.Popen(
                worker_command(python_exe, action, request_path, result_path),
                stdout=stdout_handle,
                stderr=stderr_handle,
                text=True,
                env=env,
                creationflags=creationflags,
            )
            try:
                return_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                if os.name == "nt":
                    try:
                        subprocess.run(
                            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                            stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL,
                            timeout=20.0,
                            check=False,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                        )
                    except (OSError, subprocess.TimeoutExpired):
                        pass
                    if process.poll() is None:
                        try:
                            process.kill()
                        except OSError:
                            pass
                else:
                    try:
                        process.terminate()
                        process.wait(timeout=2.0)
                    except (OSError, subprocess.TimeoutExpired):
                        process.kill()
                try:
                    process.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    pass
                stdout = stdout_path.read_text(encoding="utf-8", errors="replace")[-4000:]
                stderr = stderr_path.read_text(encoding="utf-8", errors="replace")[-4000:]
                raise TimeoutError(
                    f"ADS worker action {action!r} exceeded {timeout:g} seconds; "
                    f"stdout: {stdout!r}; stderr: {stderr!r}"
                ) from exc
        stdout = stdout_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        stderr = stderr_path.read_text(encoding="utf-8", errors="replace")[-4000:]
        if not result_path.is_file():
            raise RuntimeError(
                f"ADS worker did not create a result file (return code {return_code}). "
                f"stderr: {stderr[-2000:]}"
            )
        result = json.loads(result_path.read_text(encoding="utf-8"))
        result["worker_return_code"] = return_code
        if stdout.strip():
            result["worker_stdout"] = stdout
        if stderr.strip():
            result["worker_stderr"] = stderr
        if not result.get("ok", False):
            raise RuntimeError(json.dumps(result, ensure_ascii=False, indent=2))
        return result
