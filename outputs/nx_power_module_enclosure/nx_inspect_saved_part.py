"""NXOpen journal: reopen and read back a saved enclosure part or assembly."""

import json
import os
import sys

import NXOpen


def main():
    path = os.path.abspath(sys.argv[-1])
    session = NXOpen.Session.GetSession()
    part, load_status = session.Parts.Open(path)
    try:
        unloaded = int(load_status.NumberUnloadedParts)
    finally:
        load_status.Dispose()

    root = part.ComponentAssembly.RootComponent
    children = list(root.GetChildren()) if root is not None else []
    result = {
        "ok": os.path.isfile(path) and unloaded == 0,
        "path": path,
        "file_size": os.path.getsize(path),
        "body_count": len(list(part.Bodies)),
        "feature_count": len(list(part.Features)),
        "component_count": len(children),
        "component_names": [child.DisplayName for child in children],
        "unloaded_part_count": unloaded,
    }
    print(json.dumps(result))


if __name__ == "__main__":
    main()
