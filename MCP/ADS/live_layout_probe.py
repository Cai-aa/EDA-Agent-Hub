from __future__ import annotations

import gc
import json
import os
import tempfile
from pathlib import Path


def _point(value):
    if hasattr(value, "x") and hasattr(value, "y"):
        return [float(value.x), float(value.y)]
    return repr(value)


def main() -> None:
    install_root = Path(os.environ.get("ADS_INSTALL_ROOT") or r"G:\Program Files\Keysight\ADS2026_Update1")
    os.environ["HPEESOF_DIR"] = str(install_root)
    os.environ.setdefault("HOME", os.environ.get("USERPROFILE", r"C:\Users\Cai"))
    import keysight.ads.de as de
    from keysight.ads.de import db_uu

    with tempfile.TemporaryDirectory(prefix="ads-mcp-layout-probe-", ignore_cleanup_errors=True) as temporary:
        workspace_path = Path(temporary) / "probe_wrk"
        library_name = "layout_probe_lib"
        workspace = de.create_workspace(str(workspace_path))
        workspace.open()
        try:
            library_path = workspace_path / library_name
            de.create_new_library(library_name, str(library_path))
            workspace.add_library(library_name, str(library_path), de.LibraryMode.NON_SHARED)
            design = db_uu.create_layout(f"{library_name}:probe:layout")
            instance = design.add_instance(db_uu.LCVName("ads_tlines", "MLIN", "layout"), (0.0, 0.0), name="TL1")
            instance.parameters["Subst"].value = "MSub1"
            instance.parameters["W"].value = "6 mm"
            instance.parameters["L"].value = "10 mm"
            design.save_design()
            attrs = {}
            for name in dir(instance):
                if any(token in name.casefold() for token in ("box", "bound", "pin", "origin")):
                    try:
                        attrs[name] = repr(getattr(instance, name))
                    except Exception as exc:
                        attrs[name] = f"<{type(exc).__name__}>"
            pins = []
            try:
                for index, pin in enumerate(instance.inst_pins):
                    pins.append({"index": index, "snap_point": _point(pin.snap_point)})
            except Exception as exc:
                pins = [{"error": repr(exc)}]
            print(json.dumps({"origin": _point(instance.origin), "pins": pins, "attributes": attrs}, indent=2))
            design.close_design()
        finally:
            de.close_workspace()
            workspace = None
            gc.collect()


if __name__ == "__main__":
    main()
