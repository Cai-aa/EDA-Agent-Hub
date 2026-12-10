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
    if root.is_file() and root.suffix.lower() == ".eprj3":
        root = within(root.parent, settings.require_workspace())
    if not root.is_dir():
        raise EdaError("UNSUPPORTED_FORMAT", "Expected a workspace-local folder project, not an archive")
    manifests = []
    for i, child in enumerate(root.iterdir()):
        if i >= settings.max_files:
            raise EdaError("RESULT_TOO_LARGE", "Project root entry limit exceeded")
        if child.suffix.lower() == ".eprj3" and within(child, settings.require_workspace()).is_file():
            manifests.append(child)
    if len(manifests) > 1 or (root.suffix.lower() != ".eprj3" and len(manifests) != 1):
        raise EdaError("UNSUPPORTED_FORMAT", "A folder project requires exactly one .eprj3 manifest file")
    if manifests:
        from .eprj3.records import _pairs, check_depth
        path = manifests[0]
        with path.open("rb") as stream:
            content = stream.read(settings.max_file_bytes + 1)
        if len(content) > settings.max_file_bytes:
            raise EdaError("RESULT_TOO_LARGE", "Project manifest byte limit exceeded")
        try:
            data = json.loads(content.decode("utf-8-sig"), object_pairs_hook=_pairs,
                              parse_constant=lambda _: (_ for _ in ()).throw(ValueError("nonfinite")))
            check_depth(data, settings.max_depth)
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise EdaError("UNSUPPORTED_FORMAT", "Native .eprj3 is a JSON manifest, not an archive/binary container") from exc
        if not isinstance(data, dict):
            raise EdaError("UNSUPPORTED_FORMAT", "Native project manifest must be an object")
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
