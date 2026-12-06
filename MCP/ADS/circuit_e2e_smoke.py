from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

from ads_mcp.jobs import JobManager
from ads_mcp.settings import Settings
from ads_mcp.worker_client import run_worker


def main() -> None:
    root = Path(__file__).resolve().parent
    settings = Settings.from_environment()
    workspace = settings.ensure_workspace()
    input_dir = workspace / "smoke" / "voltage-divider"
    input_dir.mkdir(parents=True, exist_ok=True)
    netlist = input_dir / "voltage_divider.ckt"
    shutil.copyfile(root / "examples" / "voltage_divider.ckt", netlist)

    manager = JobManager(settings)
    job = manager.submit(netlist, "voltage_divider")
    print(f"job_id={job['job_id']}")
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        status = manager.status(job["job_id"])
        print(f"state={status['state']}")
        if status["state"] != "RUNNING":
            break
        time.sleep(1)
    else:
        print(json.dumps(manager.cancel(job["job_id"]), ensure_ascii=False, indent=2))
        raise SystemExit("ADS circuit smoke timed out")

    artifacts = manager.artifacts(job["job_id"])
    print(json.dumps(status, ensure_ascii=False, indent=2))
    print(json.dumps(artifacts, ensure_ascii=False, indent=2))
    if status["state"] != "COMPLETED":
        print(json.dumps(manager.tail_log(job["job_id"], "simulator", 200), ensure_ascii=False, indent=2))
        raise SystemExit("ADS circuit smoke failed")

    datasets = [Path(item["path"]) for item in artifacts["artifacts"] if item["path"].lower().endswith(".ds")]
    if not datasets:
        raise SystemExit("ADS circuit smoke completed without a .ds dataset")
    dataset_info = run_worker(settings, "dataset-info", {"dataset_path": str(datasets[0]), "max_blocks": 50}, timeout=60)
    print(json.dumps(dataset_info, ensure_ascii=False, indent=2))
    print(f"smoke_ok=true dataset={datasets[0]}")


if __name__ == "__main__":
    main()

