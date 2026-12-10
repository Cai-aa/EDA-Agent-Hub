from __future__ import annotations

import json
import os
import re
import stat
from pathlib import Path, PureWindowsPath
from .models import EdaError


def within(value: str | Path, root: Path, *, must_exist: bool = True) -> Path:
    """Reject links (including internal links), UNC, ADS, traversal and reparse points.

    This protects against accidental/Agent escape, not a hostile same-user process
    swapping directory handles concurrently; source hashes catch ordinary drift.
    """
    text = str(value)
    windows = PureWindowsPath(text)
    if not text or text.startswith(("\\\\", "//", "\\?\\")) or windows.drive.startswith("\\\\"):
        raise EdaError("PATH_ESCAPE", "UNC/device paths are not permitted")
    if ".." in re.split(r"[\\/]", text) or "\x00" in text:
        raise EdaError("PATH_ESCAPE", "Path traversal is not permitted")
    if any(":" in part for part in windows.parts[1:]) or (not windows.drive and ":" in text):
        raise EdaError("PATH_ESCAPE", "Alternate streams are not permitted")
    candidate = Path(text)
    if os.name != "nt" and (windows.drive or "\\" in text):
        raise EdaError("PATH_ESCAPE", "Foreign platform paths are not permitted")
    raw_root = root.absolute()
    candidate = candidate.absolute() if candidate.is_absolute() else raw_root / candidate
    for path in (raw_root, candidate):
        for part in (path, *path.parents):
            try:
                info = part.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                raise EdaError("PATH_ESCAPE", "Links and Windows reparse points are not permitted")
    try:
        resolved = candidate.resolve(strict=must_exist)
        resolved.relative_to(raw_root.resolve(strict=True))
    except (ValueError, OSError, RuntimeError) as exc:
        raise EdaError("PATH_ESCAPE", "Path must exist inside the configured workspace") from exc
    return resolved


def bounded_int(value: int, minimum: int = 1, maximum: int = 200) -> int:
    if isinstance(value, bool) or not minimum <= value <= maximum:
        raise EdaError("INVALID_ARGUMENT", f"Integer must be between {minimum} and {maximum}")
    return value


def bounded_result(value: object, maximum: int) -> object:
    if len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")) > maximum:
        raise EdaError("RESULT_TOO_LARGE", "Result exceeds the configured limit; narrow the query")
    return value


def safe_text(value: str, *, limit: int = 128) -> str:
    if not value or len(value) > limit or not re.fullmatch(r"[\w .:/-]+", value):
        raise EdaError("INVALID_ARGUMENT", "Invalid documentation search or API symbol")
    if value.startswith("-"):
        raise EdaError("INVALID_ARGUMENT", "Options are not accepted as data")
    return value


def redact(text: str) -> str:
    return re.sub(r'''(?i)((?:["']?(?:token|password|secret|authorization)["']?)\s*[=:]\s*["']?)(?:(?:Bearer|Basic)\s+)?([^"'\s,;}]+)''',
                  r"\1[REDACTED]", text)
