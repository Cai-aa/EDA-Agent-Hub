from __future__ import annotations

import sys
import types
import unittest
from unittest.mock import patch

from ads_addon.ads_mcp_addon import design_ops


class Parameter:
    def __init__(self, value: str = "", name: str | None = None):
        self.value = value
        self.name = name


class Instance:
    def __init__(self, name: str, origin: tuple[float, float], angle: float = 0.0):
        self.name = name
        self.origin = types.SimpleNamespace(x=origin[0], y=origin[1])
        self.angle = angle
        self.master_name = "ads_rflib:R:symbol"
        self.parameters = {"R": Parameter("50 Ohm"), "Start": Parameter("")}
        self.deleted = False

    def delete_object(self) -> None:
        self.deleted = True


class Instances(dict):
    def __iter__(self):
        return iter(self.values())


class Design:
    def __init__(self):
        self.design_name = "lib:cell:schematic"
        self.instances = Instances()
        self.saved = False
        self.closed = False

    def add_instance(self, master, origin, *, name="", angle=0.0, mirror=None):
        instance = Instance(name or "R1", origin, angle)
        self.instances[instance.name] = instance
        return instance

    def add_wire(self, points):
        return types.SimpleNamespace(add_wire_label=lambda label: None)

    def save_design(self):
        self.saved = True

    def close_design(self):
        self.closed = True


def _modules() -> dict[str, types.ModuleType]:
    keysight = types.ModuleType("keysight")
    keysight.__path__ = []
    ads = types.ModuleType("keysight.ads")
    ads.__path__ = []
    de = types.ModuleType("keysight.ads.de")
    de.__path__ = []
    app = types.ModuleType("keysight.ads.de.app")
    app.WindowType = types.SimpleNamespace(SCHEMATIC_WINDOW=1, LAYOUT_WINDOW=2, SYMBOL_WINDOW=3)
    app.find_windows_by_type = lambda _window_type: []
    app.is_design_window = lambda _window: True
    app.current_window = lambda: None
    db = types.ModuleType("keysight.ads.de.db")
    db.DesignMode = types.SimpleNamespace(APPEND="Append")
    db_uu = types.ModuleType("keysight.ads.de.db_uu")
    db_uu.LCVName = lambda library, cell, view: types.SimpleNamespace(library=library, cell=cell, view=view)
    de.db_uu = db_uu
    de.app = app
    de.db = db
    ads.de = de
    keysight.ads = ads
    return {
        "keysight": keysight,
        "keysight.ads": ads,
        "keysight.ads.de": de,
        "keysight.ads.de.app": app,
        "keysight.ads.de.db": db,
        "keysight.ads.de.db_uu": db_uu,
    }


class DesignOpsTests(unittest.TestCase):
    def test_open_design_window_uses_ads_application_api_for_new_window(self) -> None:
        design = Design()
        widget = types.SimpleNamespace(show=lambda: None, raise_=lambda: None, activateWindow=lambda: None)
        window = types.SimpleNamespace(
            show=lambda: None,
            qwidget=widget,
            title="lib:cell:schematic",
            window_type=types.SimpleNamespace(name="SCHEMATIC_WINDOW"),
            is_valid=lambda: True,
        )
        modules = _modules()
        de = modules["keysight.ads.de"]
        app = modules["keysight.ads.de.app"]
        db_uu = modules["keysight.ads.de.db_uu"]
        db_uu.open_design = lambda _name, _mode: design
        de.ael = types.SimpleNamespace(de_show_context_in_new_window=lambda _design: window)
        app.current_window = lambda: window
        with patch.dict(sys.modules, modules):
            result = design_ops.open_design_window({"library": "lib", "cell": "cell", "view": "schematic"})
        self.assertTrue(result["created_window"])
        self.assertTrue(result["active"])
        self.assertFalse(design.closed)

    def test_open_design_window_reuses_and_activates_existing_window(self) -> None:
        design = Design()
        widget = types.SimpleNamespace(show=lambda: None, raise_=lambda: None, activateWindow=lambda: None)
        window = types.SimpleNamespace(
            show=lambda: None,
            qwidget=widget,
            title="lib:cell:schematic",
            window_type=types.SimpleNamespace(name="SCHEMATIC_WINDOW"),
            is_valid=lambda: True,
        )
        modules = _modules()
        app = modules["keysight.ads.de.app"]
        app.find_windows_by_type = lambda window_type: [window] if window_type == 1 else []
        app.get_design_in_uu_from_window = lambda _window: design
        app.current_window = lambda: window
        with patch.dict(sys.modules, modules):
            result = design_ops.open_design_window({"library": "lib", "cell": "cell", "view": "schematic"})
        self.assertTrue(result["opened"])
        self.assertFalse(result["created_window"])
        self.assertTrue(result["active"])

    def test_instance_summary_supports_ads_parameter_objects(self) -> None:
        instance = types.SimpleNamespace(
            name="R1",
            origin=None,
            angle=0.0,
            master_name="ads_rflib:R:symbol",
            parameters=[Parameter("75 Ohm", "R")],
            inst_pins=[],
        )
        result = design_ops._instance_summary(instance)
        self.assertEqual(result["parameters"], {"R": "75 Ohm"})

    def test_edit_design_places_wires_updates_and_saves(self) -> None:
        design = Design()
        payload = {
            "current": True,
            "components": [
                {
                    "master": {"library": "ads_rflib", "cell": "R", "view": "symbol"},
                    "origin": [1, 2],
                    "name": "R7",
                    "parameters": {"R": "75 Ohm"},
                }
            ],
            "wires": [{"points": [[0, 0], [1, 0]], "label": "input"}],
            "parameter_updates": [{"instance": "R7", "parameters": {"R": "100 Ohm"}}],
        }
        with patch.dict(sys.modules, _modules()), patch.object(design_ops, "_current_design", return_value=design):
            result = design_ops.edit_design(payload)
        self.assertTrue(design.saved)
        self.assertEqual(design.instances["R7"].parameters["R"].value, "100 Ohm")
        self.assertEqual(result["placed"][0]["name"], "R7")


if __name__ == "__main__":
    unittest.main()
