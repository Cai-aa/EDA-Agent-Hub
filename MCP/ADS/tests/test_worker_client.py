from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from ads_mcp.settings import Settings
from ads_mcp.worker_client import run_worker


SLOW_WORKER = "import time; time.sleep(30)"


class WorkerClientTests(unittest.TestCase):
    def test_timeout_is_bounded_and_reports_action(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            worker = root / "slow_worker.py"
            worker.write_text(SLOW_WORKER, encoding="utf-8")
            settings = Settings(
                workspace_root=root / "workspace",
                install_root=root,
                bridge_host="127.0.0.1",
                bridge_port=48326,
                bridge_token="",
                bridge_timeout=10,
                max_message_bytes=1024,
                max_result_points=100,
                max_log_lines=100,
            )
            started = time.monotonic()
            with (
                patch("ads_mcp.worker_client.WORKER_SCRIPT", worker),
                patch(
                    "ads_mcp.worker_client.worker_runtime",
                    return_value=(root, Path(getattr(sys, "_base_executable", sys.executable)), dict()),
                ),
            ):
                with self.assertRaisesRegex(TimeoutError, "probe"):
                    run_worker(settings, "probe", {}, timeout=0.2)
            self.assertLess(time.monotonic() - started, 10.0)


if __name__ == "__main__":
    unittest.main()
