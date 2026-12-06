from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from ads_mcp.settings import Settings


class SettingsTests(unittest.TestCase):
    def test_blank_token_environment_uses_bom_runtime_config(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = root / "bridge_config.json"
            config.write_text(
                json.dumps({"token": "runtime-secret", "workspace_root": str(root / "workspace")}),
                encoding="utf-8-sig",
            )
            environment = {
                "ADS_MCP_BRIDGE_CONFIG": str(config),
                "ADS_MCP_TOKEN": "",
            }
            with patch.dict(os.environ, environment, clear=False):
                settings = Settings.from_environment()
            self.assertEqual(settings.bridge_token, "runtime-secret")


if __name__ == "__main__":
    unittest.main()
