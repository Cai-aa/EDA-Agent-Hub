from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ads_mcp.em_jobs import EMJobManager, find_empro_runtime
from ads_mcp.em_worker import _engine_matches
from ads_mcp.settings import Settings
from ads_mcp.touchstone import read_touchstone_trace


FAKE_EM_WORKER = r'''
import argparse, json
from pathlib import Path
parser = argparse.ArgumentParser()
parser.add_argument("--request")
parser.add_argument("--result")
args = parser.parse_args()
payload = json.loads(Path(args.request).read_text(encoding="utf-8"))
job_dir = Path(payload["job_directory"])
touchstone = job_dir / "em_result.s2p"
touchstone.write_text("# GHz S RI R 50\n1.0 0 0 0.5 0 0.1 0 0 0\n", encoding="utf-8")
result = {
    "ok": True,
    "action": "run-em",
    "result": {
        "engine_requested": payload["engine"],
        "ports": 2,
        "frequency_points": 1,
        "touchstone_path": str(touchstone),
        "dataset_path": None
    }
}
Path(args.result).write_text(json.dumps(result), encoding="utf-8")
'''


def _settings(root: Path, install_root: Path | None = None) -> Settings:
    return Settings(
        workspace_root=root,
        install_root=install_root,
        bridge_host="127.0.0.1",
        bridge_port=48326,
        bridge_token="",
        bridge_timeout=10,
        max_message_bytes=1024,
        max_result_points=100,
        max_log_lines=100,
    )


class EMJobTests(unittest.TestCase):
    def test_engine_match_is_explicit(self) -> None:
        self.assertTrue(_engine_matches("momentum", "com.keysight.xxpro.simulator.momentum"))
        self.assertTrue(_engine_matches("fem", "com.keysight.xxpro.simulator.fem"))
        self.assertFalse(_engine_matches("fem", "com.keysight.xxpro.simulator.xfem"))
        self.assertFalse(_engine_matches("momentum", "com.keysight.xxpro.simulator.fem"))

    def test_detects_configured_empro_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            install = Path(temporary) / "ADS"
            python_exe = install / "fem" / "2026.10" / "win32_64" / "bin" / "tools" / "win32" / "python" / "python.exe"
            python_exe.parent.mkdir(parents=True)
            python_exe.write_bytes(b"")
            runtime = find_empro_runtime(_settings(Path(temporary) / "workspace", install))
            self.assertTrue(runtime["available"])
            self.assertEqual(Path(runtime["python_executable"]), python_exe)

    def test_submit_complete_and_read_fake_em_result(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "input_wrk"
            workspace.mkdir()
            worker = root / "fake_em_worker.py"
            worker.write_text(FAKE_EM_WORKER, encoding="utf-8")
            manager = EMJobManager(_settings(root), worker_script=worker)
            python_exe = Path(getattr(sys, "_base_executable", sys.executable))
            with patch(
                "ads_mcp.em_jobs.em_worker_runtime",
                return_value=(root, python_exe, dict(os.environ)),
            ):
                job = manager.submit(workspace, "demo_lib", "filter", "layout", "momentum")
            for _ in range(100):
                status = manager.status(job["job_id"])
                if status["state"] != "RUNNING":
                    break
                time.sleep(0.02)
            self.assertEqual(status["state"], "COMPLETED")
            result = manager.result(job["job_id"])
            self.assertEqual(result["ports"], 2)
            trace = read_touchstone_trace(result["touchstone_path"], row=2, column=1)
            self.assertEqual(trace["values"][0]["real"], 0.5)
            artifacts = manager.artifacts(job["job_id"])
            self.assertTrue(any(item["relative_path"] == "em_result.s2p" for item in artifacts["artifacts"]))

    def test_rejects_unbounded_or_unsupported_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            workspace = root / "input_wrk"
            workspace.mkdir()
            manager = EMJobManager(_settings(root))
            with self.assertRaisesRegex(ValueError, "engine"):
                manager.submit(workspace, "demo_lib", "filter", "layout", "rfpro")
            with self.assertRaisesRegex(ValueError, "outside"):
                manager.submit(Path(temporary).parent, "demo_lib", "filter", "layout", "momentum")


if __name__ == "__main__":
    unittest.main()
