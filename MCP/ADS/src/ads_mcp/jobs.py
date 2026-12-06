from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from .security import validate_dataset_name, validate_job_id, within
from .settings import Settings
from .worker_client import WORKER_SCRIPT, worker_command, worker_runtime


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


class JobManager:
    def __init__(self, settings: Settings, worker_script: Path | None = None):
        self.settings = settings
        self.worker_script = worker_script or WORKER_SCRIPT
        self.processes: dict[str, subprocess.Popen[str]] = {}
        self._lock = threading.RLock()

    @property
    def jobs_root(self) -> Path:
        root = self.settings.ensure_workspace() / "jobs"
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
            raise KeyError(f"Unknown ADS job: {job_id}")
        return json.loads(path.read_text(encoding="utf-8"))

    def submit(self, netlist_path: str | Path, dataset_name: str | None = None) -> dict[str, Any]:
        netlist = within(netlist_path, self.settings.workspace_root, must_exist=True)
        if not netlist.is_file():
            raise ValueError("netlist_path must point to a file")
        dataset_name = validate_dataset_name(dataset_name)
        install_root, python_exe, env = worker_runtime(self.settings)
        job_id = uuid.uuid4().hex
        job_dir = self._job_dir(job_id)
        output_dir = job_dir / "output"
        output_dir.mkdir(parents=True, exist_ok=True)
        request_path = job_dir / "request.json"
        result_path = job_dir / "result.json"
        stdout_path = job_dir / "worker.stdout.log"
        stderr_path = job_dir / "worker.stderr.log"
        payload = {
            "install_root": str(install_root),
            "netlist_path": str(netlist),
            "output_dir": str(output_dir),
            "working_dir": str(job_dir),
            "output_file": str(job_dir / "hpeesofsim.log"),
            "staged_netlist": str(job_dir / "simulation.ckt"),
            "dataset_name": dataset_name,
            "rel_data_dir": str(netlist.parent),
        }
        request_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        command = [
            str(python_exe),
            str(self.worker_script),
            "--action",
            "run-netlist",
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
            "state": "RUNNING",
            "pid": process.pid,
            "created_at": now,
            "updated_at": now,
            "netlist_path": str(netlist),
            "dataset_name": dataset_name,
            "job_directory": str(job_dir),
            "output_directory": str(output_dir),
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
            if process is None and job["state"] == "RUNNING" and not _pid_alive(job.get("pid")):
                return_code = 0 if result_path.is_file() else 1
            if job["state"] in {"RUNNING", "CANCELLING"} and return_code is not None:
                result: dict[str, Any] | None = None
                if result_path.is_file():
                    result = json.loads(result_path.read_text(encoding="utf-8"))
                if job["state"] == "CANCELLING":
                    state = "CANCELLED"
                else:
                    state = "COMPLETED" if return_code == 0 and result and result.get("ok") else "FAILED"
                job.update({"state": state, "return_code": return_code, "updated_at": time.time(), "result": result})
                self._write(job)
                self.processes.pop(job_id, None)
            return job

    def list(self, limit: int = 100) -> dict[str, Any]:
        jobs: list[dict[str, Any]] = []
        for path in sorted(self.jobs_root.glob("*/job.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                jobs.append(self.status(path.parent.name))
            except Exception as exc:
                jobs.append({"job_id": path.parent.name, "state": "UNKNOWN", "error": str(exc)})
            if len(jobs) >= limit:
                break
        return {"count": len(jobs), "jobs": jobs}

    def tail_log(self, job_id: str, source: str = "simulator", lines: int = 200) -> dict[str, Any]:
        job = self.status(job_id)
        paths = {
            "simulator": Path(job["job_directory"]) / "hpeesofsim.log",
            "stdout": Path(job["stdout_path"]),
            "stderr": Path(job["stderr_path"]),
        }
        if source not in paths:
            raise ValueError("source must be simulator, stdout, or stderr")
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

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.status(job_id)
        if job["state"] != "RUNNING":
            return {**job, "message": "Job is not running; no process was terminated."}
        job["state"] = "CANCELLING"
        job["updated_at"] = time.time()
        self._write(job)
        process = self.processes.get(job_id)
        if process is not None:
            try:
                if os.name == "nt":
                    process.send_signal(signal.CTRL_BREAK_EVENT)
                else:
                    process.terminate()
                process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if _pid_alive(job.get("pid")) and os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(job["pid"]), "/T", "/F"],
                capture_output=True,
                timeout=20,
                check=False,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        return self.status(job_id)

