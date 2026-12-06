from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT_TAG = "EESof_Addons"


def default_user_registry() -> Path:
    configured_home = os.environ.get("HOME")
    home = Path(configured_home).expanduser() if configured_home else Path.home()
    return home / "hpeesof" / "config" / "eesof_addons.xml"


def _load(path: Path) -> ET.ElementTree:
    if not path.is_file():
        return ET.ElementTree(ET.Element(ROOT_TAG))
    tree = ET.parse(path)
    if tree.getroot().tag != ROOT_TAG:
        raise RuntimeError(f"Unexpected ADS Addon registry root in {path}")
    return tree


def _write_atomic(tree: ET.ElementTree, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ET.indent(tree, space="    ")
    temporary = path.with_suffix(path.suffix + ".tmp")
    tree.write(temporary, encoding="utf-8", xml_declaration=True)
    temporary.replace(path)


def register_user_addon(name: str, startup_file: Path, registry_path: Path | None = None) -> Path:
    path = registry_path or default_user_registry()
    tree = _load(path)
    root = tree.getroot()
    for element in list(root.findall("Addon")):
        if element.get("Name") == name:
            root.remove(element)
    ET.SubElement(
        root,
        "Addon",
        {"Name": name, "FilePath": str(startup_file.resolve()), "Enabled": "1"},
    )
    _write_atomic(tree, path)
    return path


def unregister_user_addon(name: str, registry_path: Path | None = None) -> tuple[Path, bool]:
    path = registry_path or default_user_registry()
    if not path.is_file():
        return path, False
    tree = _load(path)
    root = tree.getroot()
    removed = False
    for element in list(root.findall("Addon")):
        if element.get("Name") == name:
            root.remove(element)
            removed = True
    if removed:
        _write_atomic(tree, path)
    return path, removed
