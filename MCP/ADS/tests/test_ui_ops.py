from __future__ import annotations

import types
import unittest
from unittest.mock import patch

from ads_addon.ads_mcp_addon import ui_ops


class Action:
    def __init__(self, text: str):
        self._text = text
        self.triggered = False

    def text(self): return self._text
    def objectName(self): return ""
    def isEnabled(self): return True
    def isVisible(self): return True
    def isCheckable(self): return False
    def isChecked(self): return False
    def shortcut(self): return types.SimpleNamespace(toString=lambda: "")
    def trigger(self): self.triggered = True


class Widget:
    def windowTitle(self): return "Schematic"


class UiOpsTests(unittest.TestCase):
    def test_trigger_requires_confirmation(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "confirm=true"):
            ui_ops.trigger_action({"query": "Simulate"})

    def test_trigger_rejects_ambiguous_matches(self) -> None:
        rows = [(Widget(), Action("Run FEM")), (Widget(), Action("Run FEM Solver"))]
        with patch.object(ui_ops, "_actions", return_value=rows):
            result = ui_ops.trigger_action({"query": "FEM", "match": "contains", "confirm": True})
        self.assertFalse(result["triggered"])
        self.assertIn("multiple", result["reason"])

    def test_close_window_requires_confirmation(self) -> None:
        with self.assertRaisesRegex(RuntimeError, "confirm=true"):
            ui_ops.manage_window({"query": "Schematic", "operation": "close"})

    def test_list_actions_skips_deleted_qt_wrappers(self) -> None:
        rows = [(Widget(), Action("Deleted")), (Widget(), Action("Layout"))]
        with (
            patch.object(ui_ops, "_actions", return_value=rows),
            patch.object(
                ui_ops,
                "_action_row",
                side_effect=[RuntimeError("Internal C++ object already deleted"), {"text": "Layout"}],
            ),
        ):
            result = ui_ops.list_actions({"query": "Layout", "limit": 20})
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["actions"][0]["text"], "Layout")


if __name__ == "__main__":
    unittest.main()
