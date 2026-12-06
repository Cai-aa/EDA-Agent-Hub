from __future__ import annotations

from typing import Any


def _exec(statements: str, expression: str = "") -> Any:
    from keysight.ads.de.app import dds

    return dds.exec_python(statements, expression)


def info(params: dict[str, Any]) -> dict[str, Any]:
    file_path = str(params.get("file_path") or "").strip()
    statements = "import keysight.ads.dds as dds\n"
    if file_path:
        statements += f"_target = dds.open_dds_file({file_path!r})\n"
    expression = "[{'name': str(f.name), 'pages': [str(p.name) for p in f.pages], 'windows': len(list(f.windows))} for f in dds.get_dds_files()]"
    rows = _exec(statements, expression) or []
    return {"count": len(rows), "files": rows}


def save(params: dict[str, Any]) -> dict[str, Any]:
    file_path = str(params.get("file_path") or "").strip()
    if not file_path:
        raise ValueError("file_path must be non-empty")
    statements = (
        "import keysight.ads.dds as dds\n"
        f"_f = dds.open_dds_file({file_path!r})\n"
        "_f.save()\n"
    )
    _exec(statements)
    return {"saved": True, "file_path": file_path}


def export_image(params: dict[str, Any]) -> dict[str, Any]:
    file_path = str(params.get("file_path") or "").strip()
    output_path = str(params.get("output_path") or "").strip()
    page = str(params.get("page") or "").strip()
    if not file_path or not output_path:
        raise ValueError("file_path and output_path must be non-empty")
    statements = (
        "import keysight.ads.dds as dds\n"
        f"_f = dds.open_dds_file({file_path!r})\n"
        "_windows = list(_f.windows)\n"
        "_w = _windows[0] if _windows else _f.new_window()\n"
    )
    if page:
        statements += f"_f.change_page({page!r})\n"
    statements += (
        "_w.zoom_all()\n"
        "_pixmap = _w.qwidget.grab()\n"
        f"_saved = bool(_pixmap.save({output_path!r}, 'PNG'))\n"
    )
    saved = bool(_exec(statements, "_saved"))
    return {"saved": saved, "file_path": file_path, "page": page or None, "output_path": output_path}
