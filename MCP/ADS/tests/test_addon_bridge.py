from __future__ import annotations

import sys
import json
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from ads_addon.ads_mcp_addon import bridge


def _keysight_modules(de_module: types.ModuleType) -> dict[str, types.ModuleType]:
    keysight = types.ModuleType("keysight")
    keysight.__path__ = []
    ads = types.ModuleType("keysight.ads")
    ads.__path__ = []
    keysight.ads = ads
    ads.de = de_module
    return {"keysight": keysight, "keysight.ads": ads, "keysight.ads.de": de_module}


class AddonBridgeTests(unittest.TestCase):
    def test_load_config_accepts_utf8_bom(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = Path(temporary) / "bridge_config.json"
            config.write_text(json.dumps({"token": "secret"}), encoding="utf-8-sig")
            with patch.object(bridge, "CONFIG_PATH", config):
                self.assertEqual(bridge._load_config()["token"], "secret")

    def test_workspace_uses_ads_2026_active_workspace_api(self) -> None:
        workspace = object()
        de = types.ModuleType("keysight.ads.de")
        de.workspace_is_open = lambda: True
        de.active_workspace = lambda: workspace

        with patch.dict(sys.modules, _keysight_modules(de)):
            self.assertIs(bridge._workspace(), workspace)

    def test_bridge_rejects_requests_when_token_is_not_configured(self) -> None:
        de = types.ModuleType("keysight.ads.de")
        with patch.dict(sys.modules, _keysight_modules(de)), patch.object(bridge, "TOKEN", ""):
            with self.assertRaisesRegex(RuntimeError, "token is not configured"):
                bridge._handle("ping", {})


if __name__ == "__main__":
    unittest.main()
