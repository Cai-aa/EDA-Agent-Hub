from __future__ import annotations

import os
import re
from pathlib import Path


JOB_ID_RE = re.compile(r"^[a-f0-9]{32}$")
DATASET_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,127}$")
ADS_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.+$-]{0,127}$")


def _normcase(path: Path) -> str:
    return os.path.normcase(str(path.resolve(strict=False)))


def within(path: str | Path, root: str | Path, *, must_exist: bool = False) -> Path:
    root_path = Path(root).expanduser().resolve(strict=False)
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = root_path / candidate
    candidate = candidate.resolve(strict=False)
    try:
        common = os.path.commonpath([_normcase(candidate), _normcase(root_path)])
    except ValueError as exc:
        raise ValueError(f"Path is outside the ADS MCP workspace: {candidate}") from exc
    if common != _normcase(root_path):
        raise ValueError(f"Path is outside the ADS MCP workspace: {candidate}")
    if must_exist and not candidate.exists():
        raise FileNotFoundError(str(candidate))
    return candidate


def validate_job_id(job_id: str) -> str:
    value = job_id.strip().lower()
    if not JOB_ID_RE.fullmatch(value):
        raise ValueError("job_id must be a 32-character lowercase hexadecimal identifier")
    return value


def validate_dataset_name(name: str | None) -> str | None:
    if name is None or not name.strip():
        return None
    value = name.strip()
    if not DATASET_NAME_RE.fullmatch(value):
        raise ValueError("dataset_name must contain only letters, digits, underscore, dot, or hyphen")
    return value


def validate_ads_name(name: str, *, field: str) -> str:
    value = name.strip()
    if not ADS_NAME_RE.fullmatch(value):
        raise ValueError(f"{field} must be a valid ADS identifier")
    return value


def bounded_int(value: int, *, minimum: int, maximum: int, name: str) -> int:
    if value < minimum or value > maximum:
        raise ValueError(f"{name} must be between {minimum} and {maximum}")
    return value
