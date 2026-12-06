from __future__ import annotations

import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from ads_addon.addon_registry import register_user_addon, unregister_user_addon


class AddonRegistryTests(unittest.TestCase):
    def test_register_replaces_only_named_addon_and_unregisters_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            registry = root / "eesof_addons.xml"
            registry.write_text(
                '<?xml version="1.0"?><EESof_Addons>'
                '<Addon Name="Existing" FilePath="existing.py" Enabled="1" />'
                '<Addon Name="ADS MCP Bridge" FilePath="old.py" Enabled="0" />'
                "</EESof_Addons>",
                encoding="utf-8",
            )
            startup = root / "bridge" / "__init__.py"
            register_user_addon("ADS MCP Bridge", startup, registry)
            tree = ET.parse(registry)
            addons = {item.get("Name"): item for item in tree.getroot().findall("Addon")}
            self.assertEqual(set(addons), {"Existing", "ADS MCP Bridge"})
            self.assertEqual(addons["ADS MCP Bridge"].get("FilePath"), str(startup.resolve()))
            self.assertEqual(addons["ADS MCP Bridge"].get("Enabled"), "1")

            path, removed = unregister_user_addon("ADS MCP Bridge", registry)
            self.assertEqual(path, registry)
            self.assertTrue(removed)
            remaining = [item.get("Name") for item in ET.parse(registry).getroot().findall("Addon")]
            self.assertEqual(remaining, ["Existing"])


if __name__ == "__main__":
    unittest.main()
