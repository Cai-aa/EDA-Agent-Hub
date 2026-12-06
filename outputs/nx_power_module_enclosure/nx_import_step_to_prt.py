"""NXOpen journal: import one STEP file into a new millimetre NX part."""

import json
import os
import sys

import NXOpen


def main():
    if len(sys.argv) < 3:
        raise RuntimeError("usage: nx_import_step_to_prt.py <input.step> <output.prt>")

    input_path = os.path.abspath(sys.argv[-2])
    output_path = os.path.abspath(sys.argv[-1])
    if not os.path.isfile(input_path):
        raise RuntimeError("STEP input does not exist: " + input_path)
    if os.path.exists(output_path):
        os.remove(output_path)

    session = NXOpen.Session.GetSession()
    part = session.Parts.NewDisplay(output_path, NXOpen.Part.Units.Millimeters)

    importer = session.DexManager.CreateStep242Importer()
    try:
        importer.ImportTo = NXOpen.Step242Importer.ImportToOption.WorkPart
        importer.SewSurfaces = True
        importer.SimplifyGeometry = True
        importer.SetMode(NXOpen.BaseImporter.Mode.NativeFileSystem)
        importer.InputFile = input_path
        importer.OutputFile = ""
        importer.ProcessHoldFlag = True
        importer.ObjectTypes.Solids = True
        importer.ObjectTypes.Surfaces = True
        importer.ObjectTypes.Curves = False
        importer.Commit()
    finally:
        importer.Destroy()

    mark = session.SetUndoMark(NXOpen.Session.MarkVisibility.Visible, "Import enclosure STEP")
    update_errors = int(session.UpdateManager.DoUpdate(mark))
    body_count = len(list(part.Bodies))
    save_status = part.Save(
        NXOpen.BasePart.SaveComponents.TrueValue,
        NXOpen.BasePart.CloseAfterSave.FalseValue,
    )
    save_status.Dispose()

    result = {
        "ok": update_errors == 0 and body_count > 0 and os.path.isfile(output_path),
        "input": input_path,
        "output": output_path,
        "body_count": body_count,
        "update_errors": update_errors,
        "output_size": os.path.getsize(output_path) if os.path.isfile(output_path) else 0,
    }
    print(json.dumps(result))


if __name__ == "__main__":
    main()
