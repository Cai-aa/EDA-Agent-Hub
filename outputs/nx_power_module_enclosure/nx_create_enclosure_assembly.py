"""NXOpen journal: create a three-component enclosure assembly."""

import json
import os
import sys

import NXOpen


def main():
    if len(sys.argv) < 5:
        raise RuntimeError(
            "usage: nx_create_enclosure_assembly.py <output.prt> <base.prt> <pcb.prt> <lid.prt>"
        )

    output_path = os.path.abspath(sys.argv[-4])
    component_paths = [os.path.abspath(path) for path in sys.argv[-3:]]
    component_names = ["ENCLOSURE_BASE", "PCB_REFERENCE", "VENTED_LID"]

    for path in component_paths:
        if not os.path.isfile(path):
            raise RuntimeError("component does not exist: " + path)
    if os.path.exists(output_path):
        os.remove(output_path)

    session = NXOpen.Session.GetSession()
    work = session.Parts.NewDisplay(output_path, NXOpen.Part.Units.Millimeters)

    orientation = NXOpen.Matrix3x3()
    orientation.Xx = 1.0
    orientation.Xy = 0.0
    orientation.Xz = 0.0
    orientation.Yx = 0.0
    orientation.Yy = 1.0
    orientation.Yz = 0.0
    orientation.Zx = 0.0
    orientation.Zy = 0.0
    orientation.Zz = 1.0

    loaded = []
    for path, name in zip(component_paths, component_names):
        component, load_status = work.ComponentAssembly.AddComponent(
            path,
            "Entire Part",
            name,
            NXOpen.Point3d(0.0, 0.0, 0.0),
            orientation,
            1,
        )
        try:
            unloaded = int(load_status.NumberUnloadedParts)
        finally:
            load_status.Dispose()
        loaded.append({"name": name, "tag": int(component.Tag), "unloaded": unloaded})

    mark = session.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "Create PCB enclosure assembly")
    update_errors = int(session.UpdateManager.DoUpdate(mark))
    save_status = work.Save(
        NXOpen.BasePart.SaveComponents.TrueValue,
        NXOpen.BasePart.CloseAfterSave.FalseValue,
    )
    save_status.Dispose()

    root = work.ComponentAssembly.RootComponent
    component_count = len(list(root.GetChildren())) if root is not None else 0
    result = {
        "ok": update_errors == 0
        and component_count == 3
        and all(item["unloaded"] == 0 for item in loaded)
        and os.path.isfile(output_path),
        "output": output_path,
        "component_count": component_count,
        "components": loaded,
        "update_errors": update_errors,
        "output_size": os.path.getsize(output_path) if os.path.isfile(output_path) else 0,
    }
    print(json.dumps(result))


if __name__ == "__main__":
    main()
