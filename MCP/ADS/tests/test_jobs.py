from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ads_mcp.jobs import JobManager
from ads_mcp.settings import Settings


FAKE_WORKER = r'''
import argparse, json
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--action")
parser.add_argument("--request")
parser.add_argument("--result")
args = parser.parse_args()
payload = json.loads(Path(args.request).read_text(encoding="utf-8"))
Path(payload["output_dir"]).mkdir(parents=True, exist_ok=True)
Path(payload["output_dir"], "fake.ds").write_text("fake", encoding="utf-8")
Path(args.result).write_text(json.dumps({"ok": True, "result": {"return_code": 0}}), encoding="utf-8")
'''


class JobTests(unittest.TestCase):
    def test_submit_and_complete_fake_worker(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            worker = root / "fake_worker.py"
            worker.write_text(FAKE_WORKER, encoding="utf-8")
            netlist = root / "case.ckt"
            netlist.write_text("R:R1 1 0 R=50 Ohm", encoding="utf-8")
            settings = Settings(
                workspace_root=root,
                install_root=root,
                bridge_host="127.0.0.1",
                bridge_port=48326,
                bridge_token="",
                bridge_timeout=10,
                max_message_bytes=1024,
                max_result_points=100,
                max_log_lines=100,
            )
            manager = JobManager(settings, worker_script=worker)
            with patch("ads_mcp.jobs.worker_runtime", return_value=(root, Path(sys.executable), dict())):
                job = manager.submit(netlist, "fake")
            for _ in range(50):
                status = manager.status(job["job_id"])
                if status["state"] != "RUNNING":
                    break
                time.sleep(0.02)
            self.assertEqual(status["state"], "COMPLETED")
            artifacts = manager.artifacts(job["job_id"])
            self.assertTrue(any(item["relative_path"].endswith("fake.ds") for item in artifacts["artifacts"]))


if __name__ == "__main__":
    unittest.main()

