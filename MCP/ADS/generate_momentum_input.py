from __future__ import annotations

import argparse
import json
import os
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("workspace")
    parser.add_argument("library")
    parser.add_argument("cell")
    parser.add_argument("emsetup")
    parser.add_argument("output")
    args = parser.parse_args()

    install_root = Path(os.environ.get("ADS_INSTALL_ROOT") or r"G:\Program Files\Keysight\ADS2026_Update1")
    os.environ["HPEESOF_DIR"] = str(install_root)
    os.environ.setdefault("HOME", os.environ.get("USERPROFILE", r"C:\Users\Cai"))

    import keysight.ads.ael as ael
    import keysight.ads.de as de

    workspace_path = Path(args.workspace).resolve()
    output_path = Path(args.output).resolve()
    output_path.mkdir(parents=True, exist_ok=True)
    workspace = de.open_workspace(str(workspace_path))
    workspace.open()
    try:
        result = ael.call.dex_em_writeSimulationFiles(
            args.library,
            args.cell,
            args.emsetup,
            str(output_path),
        )
        files = sorted(path.name for path in output_path.iterdir() if path.is_file())
        print(json.dumps({"result": repr(result), "output": str(output_path), "files": files}, indent=2))
    finally:
        de.close_workspace()


if __name__ == "__main__":
    main()
