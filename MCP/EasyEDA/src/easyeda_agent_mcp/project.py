from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from .models import EdaError
from .security import within
from .settings import Settings


def project_path(value: str, settings: Settings) -> Path:
    root = within(value, settings.require_workspace())
    if not root.is_dir() or root.suffix.lower() != ".eprj3":
        raise EdaError("UNSUPPORTED_FORMAT", "Expected a workspace-local .eprj3 directory, not an archive")
    return root


def manifest(root: Path, settings: Settings) -> tuple[list[dict], str]:
    entries = []
    total = 0
    directories = 0
    for base, dirs, files in os.walk(root, followlinks=False):
        directories += 1
        if directories > settings.max_files or len(Path(base).relative_to(root).parts) > settings.max_depth:
            raise EdaError("RESULT_TOO_LARGE", "Project directory limit exceeded")
        for name in dirs:
            within(Path(base) / name, settings.require_workspace())
        for name in sorted(files):
            path = within(Path(base) / name, settings.require_workspace())
            info = path.stat()
            if not path.is_file():
                raise EdaError("UNSUPPORTED_FORMAT", "Only regular project files are supported")
            if info.st_size > settings.max_file_bytes or len(entries) >= settings.max_files:
                raise EdaError("RESULT_TOO_LARGE", "Project file limit exceeded")
            digest = hashlib.sha256()
            size = 0
            with path.open("rb") as stream:
                for block in iter(lambda: stream.read(65536), b""):
                    size += len(block)
                    total += len(block)
                    if size > settings.max_file_bytes or total > settings.max_total_bytes:
                        raise EdaError("RESULT_TOO_LARGE", "Project byte limit exceeded")
                    digest.update(block)
            after = path.stat()
            if (info.st_size, info.st_mtime_ns, info.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
                raise EdaError("SOURCE_CHANGED", "Project changed while hashing")
            entries.append({"path": path.relative_to(root).as_posix(), "size": size,
                            "sha256": digest.hexdigest()})
    entries.sort(key=lambda item: item["path"])
    revision = hashlib.sha256(json.dumps(entries, sort_keys=True).encode()).hexdigest()
    return entries, revision
