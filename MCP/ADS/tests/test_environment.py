from __future__ import annotations

import tempfile
import unittest
from subprocess import CompletedProcess
from pathlib import Path
from unittest.mock import patch

from ads_mcp.environment import _running_ads_processes, detect_environment, find_ads_installation
from ads_mcp.settings import Settings


class EnvironmentTests(unittest.TestCase):
    def test_running_ads_processes_detects_ads_2026_main_process(self) -> None:
        results = [
            CompletedProcess([], 0, stdout='"hpeesofde.exe","44","Console","1","100 K"\n'),
            CompletedProcess([], 0, stdout="INFO: No tasks are running which match the specified criteria.\n"),
        ]
        with patch("ads_mcp.environment.os.name", "nt"), patch(
            "ads_mcp.environment.subprocess.run", side_effect=results
        ):
            self.assertEqual(_running_ads_processes(), [{"name": "hpeesofde.exe", "pid": 44}])

    def test_running_ads_processes_falls_back_when_tasklist_is_denied(self) -> None:
        results = [
            CompletedProcess([], 1, stdout="", stderr="ERROR: Access denied"),
            CompletedProcess([], 1, stdout="", stderr="ERROR: Access denied"),
            CompletedProcess([], 1, stdout='{"ProcessName":"hpeesofde","Id":45}'),
        ]
        with patch("ads_mcp.environment.os.name", "nt"), patch(
            "ads_mcp.environment.subprocess.run", side_effect=results
        ):
            self.assertEqual(_running_ads_processes(), [{"name": "hpeesofde.exe", "pid": 45}])

    def test_configured_installation_takes_precedence(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            found, registry = find_ads_installation(root)
            self.assertEqual(found, root.resolve())
            self.assertIsNone(registry)

    def test_detect_reports_expected_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "ADS"
            (root / "bin").mkdir(parents=True)
            (root / "bin" / "ads.exe").write_bytes(b"")
            (root / "bin" / "hpeesofsim.exe").write_bytes(b"")
            settings = Settings(
                workspace_root=Path(temporary) / "workspace",
                install_root=root,
                bridge_host="127.0.0.1",
                bridge_port=48326,
                bridge_token="",
                bridge_timeout=10,
                max_message_bytes=1024,
                max_result_points=100,
                max_log_lines=100,
            )
            info = detect_environment(settings)
            self.assertTrue(info["available"])
            self.assertTrue(info["paths"]["ads_exe"]["exists"])
            self.assertFalse(info["license_verified"])
            self.assertFalse(info["license"]["verified"])
            self.assertIn("client_path_configured", info["license"])
            self.assertEqual(
                set(info["license"]["environment_variables"]),
                {"ADS_LICENSE_FILE", "HPEESOF_LM_LICENSE_FILE", "AGILEESOFD_LICENSE_FILE", "LM_LICENSE_FILE"},
            )


if __name__ == "__main__":
    unittest.main()
