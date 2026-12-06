from __future__ import annotations

import json
import gc
import os
import sys
import tempfile
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parent
    install_root = Path(os.environ.get("ADS_INSTALL_ROOT") or r"G:\Program Files\Keysight\ADS2026_Update1")
    os.environ["HPEESOF_DIR"] = str(install_root)
    os.environ.setdefault("HOME", os.environ.get("USERPROFILE", r"C:\Users\Cai"))
    os.environ.setdefault(
        "ADS_LICENSE_FILE",
        r"C:\Program Files\Keysight\EEsof_License_Tools\bin\agileesofd.lic",
    )
    sys.path.insert(0, str(root))

    import keysight.ads.de as de

    from ads_addon.ads_mcp_addon import design_ops

    with tempfile.TemporaryDirectory(prefix="ads-mcp-design-", ignore_cleanup_errors=True) as temporary:
        workspace_path = Path(temporary) / "workspace_wrk"
        library_name = "ads_mcp_live_test_lib"
        library_path = workspace_path / library_name
        workspace = de.create_workspace(str(workspace_path))
        workspace.open()
        try:
            de.create_new_library(library_name, str(library_path))
            workspace.add_library(library_name, str(library_path), de.LibraryMode.NON_SHARED)
            created = design_ops.create_design(
                {"library": library_name, "cell": "automation_smoke", "view": "schematic", "kind": "schematic"}
            )
            edited = design_ops.edit_design(
                {
                    "current": False,
                    "library": library_name,
                    "cell": "automation_smoke",
                    "view": "schematic",
                    "components": [
                        {
                            "master": {"library": "ads_rflib", "cell": "R", "view": "symbol"},
                            "origin": [0.0, 0.0],
                            "name": "R1",
                            "parameters": {"R": "50 Ohm"},
                        },
                        {
                            "master": {"library": "ads_rflib", "cell": "GROUND", "view": "symbol"},
                            "origin": [1.0, -1.0],
                            "name": "G1",
                            "angle": -90,
                        },
                    ],
                    "wires": [
                        {
                            "from": {"instance": "R1", "pin_index": 1},
                            "to": {"instance": "G1", "pin_index": 0},
                            "label": "out",
                        }
                    ],
                    "save": True,
                }
            )
            after_edit = design_ops.design_info(
                {"current": False, "library": library_name, "cell": "automation_smoke", "view": "schematic"}
            )
            controller = design_ops.add_simulation_controller(
                {
                    "current": False,
                    "library": library_name,
                    "cell": "automation_smoke",
                    "view": "schematic",
                    "controller": "DC",
                    "origin": [-2.0, -2.0],
                    "name": "DC1",
                    "parameters": {},
                }
            )
            info = design_ops.design_info(
                {"current": False, "library": library_name, "cell": "automation_smoke", "view": "schematic"}
            )
            print(
                json.dumps(
                    {
                        "live_design_ok": True,
                        "created": created,
                        "placed": [item["name"] for item in edited["placed"]],
                        "controller": [item["name"] for item in controller["placed"]],
                        "instance_count_after_edit": after_edit["instance_count"],
                        "instance_count": info["instance_count"],
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
        finally:
            de.close_workspace()
            workspace = None
            gc.collect()


if __name__ == "__main__":
    main()
