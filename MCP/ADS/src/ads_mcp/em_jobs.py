from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .environment import discover_local_license_file, find_ads_installation
from .security import validate_ads_name, validate_job_id, within
from .settings import Settings


EM_WORKER_SCRIPT = Path(__file__).with_name("em_worker.py")


def _runtime_version(path: Path) -> tuple[int, ...]:
    return tuple(int(value) for value in re.findall(r"\d+", path.parents[1].name))


def find_empro_runtime(settings: Settings) -> dict[str, Any]:
    install_root, source = find_ads_installation(settings.install_root)
    if install_root is None:
        return {"available": False, "reason": "Keysight ADS installation was not found"}
    candidates = sorted((install_root / "fem").glob("*/win32_64/bin"), key=_runtime_version, reverse=True)
    for empro_home in candidates:
        python_exe = empro_home / "tools" / "win32" / "python" / "python.exe"
        if python_exe.is_file():
            return {
                "available": True,
                "install_root": str(install_root),
                "install_source": source,
                "empro_home": str(empro_home),
                "python_executable": str(python_exe),
                "emproenv": str(empro_home / "emproenv.bat"),
            }
    return {
        "available": False,
        "install_root": str(install_root),
        "install_source": source,
        "reason": "ADS FEM/xxPro Python runtime was not found",
    }


def em_worker_runtime(settings: Settings) -> tuple[Path, Path, dict[str, str]]:
    runtime = find_empro_runtime(settings)
    if not runtime.get("available"):
        raise RuntimeError(str(runtime.get("reason") or "ADS EM runtime is unavailable"))
    install_root = Path(str(runtime["install_root"]))
    empro_home = Path(str(runtime["empro_home"]))
    python_exe = Path(str(runtime["python_executable"]))
    python_home = python_exe.parent
    env = dict(os.environ)
    env.update(
        {
            "HPEESOF_DIR": str(install_root),
            "EMPROHOME": str(empro_home),
            "PYTHONHOME": str(python_home),
            "PYTHONPATH": "",
            "PYTHONNOUSERSITE": "1",
            "PYTHONUTF8": "1",
            "PCELLBROKER_HOME": str(empro_home / "broker"),
            "OA_PLUGIN_PATH": str(empro_home.parent.parent / "data" / "plugins"),
            "QT_PLUGIN_PATH": str(empro_home / "plugins" / "qt"),
            "QT_QPA_PLATFORM_PLUGIN_PATH": str(empro_home / "plugins" / "qt" / "platforms"),
            "TCL_LIBRARY": str(empro_home / "tcl8.6"),
            "TCLLIBPATH": "{" + str(empro_home / "tcl8.6").replace("\\", "/") + "}",
            "ACIS_TRANS_TRUNC_BITS": "5",
        }
    )
    if not env.get("ADS_LICENSE_FILE"):
        local_license_file = discover_local_license_file()
        if local_license_file:
            env["ADS_LICENSE_FILE"] = str(local_license_file)
    env["PATH"] = os.pathsep.join(
        [str(empro_home), str(python_home), str(python_home / "Scripts"), str(install_root / "bin"), env.get("PATH", "")]
    )
    env["PCELLBROKER_ENV"] = "OA_PLUGIN_PATH=PATH=PYTHONHOME=PYTHONPATH=TCL_LIBRARY=TCLLIBPATH="
    for name in ("OA_PLUGIN_PATH", "PATH", "PYTHONHOME", "PYTHONPATH", "TCL_LIBRARY", "TCLLIBPATH"):
        env[f"PCELLBROKER_ENV_{name}"] = env.get(name, "")
    return install_root, python_exe, env


def _pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _tail(path: Path, lines: int) -> list[str]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        content = handle.readlines()
    return [line.rstrip("\r\n") for line in content[-lines:]]


class EMJobManager:
    def __init__(self, settings: Settings, worker_script: Path | None = None):
        self.settings = settings
        self.worker_script = worker_script or EM_WORKER_SCRIPT
        self.processes: dict[str, subprocess.Popen[str]] = {}
        self._lock = threading.RLock()

    @property
    def jobs_root(self) -> Path:
        root = self.settings.ensure_workspace() / "em-jobs"
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _job_dir(self, job_id: str) -> Path:
        return within(self.jobs_root / validate_job_id(job_id), self.jobs_root)

    def _job_file(self, job_id: str) -> Path:
        return self._job_dir(job_id) / "job.json"

    def _write(self, job: dict[str, Any]) -> None:
        path = self._job_file(job["job_id"])
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".json.tmp")
        temporary.write_text(json.dumps(job, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def _read(self, job_id: str) -> dict[str, Any]:
        path = self._job_file(job_id)
        if not path.is_file():
            raise KeyError(f"Unknown ADS EM job: {job_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def submit(
        self,
        workspace_path: str | Path,
        library: str,
        cell: str,
        view: str,
        engine: str,
        *,
        analysis_name: str = "",
        analysis_index: int = -1,
    ) -> dict[str, Any]:
        workspace = within(workspace_path, self.settings.workspace_root, must_exist=True)
        if not workspace.is_dir():
            raise ValueError("workspace_path must point to an ADS workspace directory")
        engine_value = engine.strip().lower()
        if engine_value not in {"momentum", "fem"}:
            raise ValueError("engine must be momentum or fem")
        analysis_name_value = analysis_name.strip()
        if len(analysis_name_value) > 256:
            raise ValueError("analysis_name must contain at most 256 characters")
        if analysis_index < -1 or analysis_index > 999:
            raise ValueError("analysis_index must be between -1 and 999")
        install_root, python_exe, env = em_worker_runtime(self.settings)
        job_id = uuid.uuid4().hex
        job_dir = self._job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        request_path = job_dir / "request.json"
        result_path = job_dir / "result.json"
        stdout_path = job_dir / "worker.stdout.log"
        stderr_path = job_dir / "worker.stderr.log"
        payload = {
            "install_root": str(install_root),
            "workspace_path": str(workspace),
            "job_directory": str(job_dir),
            "library": validate_ads_name(library, field="library"),
            "cell": validate_ads_name(cell, field="cell"),
            "view": validate_ads_name(view, field="view"),
            "engine": engine_value,
            "analysis_name": analysis_name_value,
            "analysis_index": int(analysis_index),
        }
        request_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        command = [
            str(python_exe),
            str(self.worker_script),
            "--request",
            str(request_path),
            "--result",
            str(result_path),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        with stdout_path.open("w", encoding="utf-8") as stdout_handle, stderr_path.open("w", encoding="utf-8") as stderr_handle:
            process = subprocess.Popen(
                command,
                stdout=stdout_handle,
                stderr=stderr_handle,
                text=True,
                env=env,
                cwd=str(job_dir),
                creationflags=creationflags,
            )
        now = time.time()
        job = {
            "job_id": job_id,
            "kind": "EM",
            "state": "RUNNING",
            "pid": process.pid,
            "created_at": now,
            "updated_at": now,
            "workspace_path": str(workspace),
            "library": payload["library"],
            "cell": payload["cell"],
            "view": payload["view"],
            "engine": engine_value,
            "analysis_name": payload["analysis_name"],
            "analysis_index": payload["analysis_index"],
            "job_directory": str(job_dir),
            "result_path": str(result_path),
            "stdout_path": str(stdout_path),
            "stderr_path": str(stderr_path),
        }
        with self._lock:
            self.processes[job_id] = process
            self._write(job)
        return job

    def status(self, job_id: str) -> dict[str, Any]:
        job_id = validate_job_id(job_id)
        with self._lock:
            job = self._read(job_id)
            process = self.processes.get(job_id)
            return_code = process.poll() if process is not None else None
            result_path = Path(job["result_path"])
            if process is None and job["state"] in {"RUNNING", "CANCELLING"} and not _pid_alive(job.get("pid")):
                return_code = 0 if result_path.is_file() else 1
            if job["state"] in {"RUNNING", "CANCELLING"} and return_code is not None:
                result = json.loads(result_path.read_text(encoding="utf-8")) if result_path.is_file() else None
                state = "CANCELLED" if job["state"] == "CANCELLING" else (
                    "COMPLETED" if return_code == 0 and result and result.get("ok") else "FAILED"
                )
                job.update({"state": state, "return_code": return_code, "updated_at": time.time(), "result": result})
                self._write(job)
                self.processes.pop(job_id, None)
            return job

    def list(self, limit: int = 100) -> dict[str, Any]:
        rows: list[dict[str, Any]] = []
        for path in sorted(self.jobs_root.glob("*/job.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                rows.append(self.status(path.parent.name))
            except Exception as exc:
                rows.append({"job_id": path.parent.name, "state": "UNKNOWN", "error": str(exc)})
            if len(rows) >= limit:
                break
        return {"count": len(rows), "jobs": rows}

    def tail_log(self, job_id: str, source: str, lines: int) -> dict[str, Any]:
        job = self.status(job_id)
        paths = {"stdout": Path(job["stdout_path"]), "stderr": Path(job["stderr_path"]), "result": Path(job["result_path"])}
        if source not in paths:
            raise ValueError("source must be stdout, stderr, or result")
        path = paths[source]
        return {"job_id": job_id, "source": source, "path": str(path), "exists": path.is_file(), "lines": _tail(path, lines)}

    def artifacts(self, job_id: str, limit: int = 500) -> dict[str, Any]:
        job = self.status(job_id)
        root = Path(job["job_directory"])
        rows = []
        for path in sorted(root.rglob("*")):
            if path.is_file():
                rows.append({"relative_path": str(path.relative_to(root)), "path": str(path), "size": path.stat().st_size})
                if len(rows) >= limit:
                    break
        return {"job_id": job_id, "count": len(rows), "truncated": len(rows) >= limit, "artifacts": rows}

    def result(self, job_id: str) -> dict[str, Any]:
        job = self.status(job_id)
        if job["state"] != "COMPLETED":
            raise RuntimeError(f"EM job {job_id} is {job['state']}, not COMPLETED")
        envelope = job.get("result") or {}
        if not envelope.get("ok"):
            raise RuntimeError(f"EM job {job_id} has no successful result envelope")
        return envelope["result"]

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.status(job_id)
        if job["state"] != "RUNNING":
            return {**job, "message": "EM job is not running; no process was terminated."}
        job["state"] = "CANCELLING"
        job["updated_at"] = time.time()
        self._write(job)
        pid = int(job["pid"])
        process = self.processes.get(job_id)
        if process is None or process.pid != pid:
            job["state"] = "RUNNING"
            job["updated_at"] = time.time()
            self._write(job)
            return {**job, "message": "EM process is not owned by this MCP process; no PID was terminated."}
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=20,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        else:
            process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
        return self.status(job_id)
