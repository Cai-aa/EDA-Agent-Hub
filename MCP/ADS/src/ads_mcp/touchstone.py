from __future__ import annotations

import cmath
import math
import re
from pathlib import Path
from typing import Any


_PORTS_RE = re.compile(r"\.s(?P<ports>[1-9][0-9]*)p$", re.IGNORECASE)
_FREQUENCY_SCALE = {"hz": 1.0, "khz": 1.0e3, "mhz": 1.0e6, "ghz": 1.0e9}


def _complex_pair(first: float, second: float, data_format: str) -> complex:
    if data_format == "ri":
        return complex(first, second)
    angle = math.radians(second)
    magnitude = first if data_format == "ma" else 10.0 ** (first / 20.0)
    return cmath.rect(magnitude, angle)


def read_touchstone_trace(
    path: str | Path,
    row: int,
    column: int,
    *,
    max_points: int = 5000,
    max_bytes: int = 64 * 1024 * 1024,
) -> dict[str, Any]:
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    if max_points < 1:
        raise ValueError("max_points must be at least 1")
    match = _PORTS_RE.search(source.name)
    if not match:
        raise ValueError("Touchstone filename must end in .sNp, for example .s2p")
    ports = int(match.group("ports"))
    if row < 1 or row > ports or column < 1 or column > ports:
        raise ValueError(f"row and column must be between 1 and {ports}")
    size = source.stat().st_size
    if size > max_bytes:
        raise ValueError(f"Touchstone file is {size} bytes; maximum is {max_bytes}")
    unit = "ghz"
    parameter = "s"
    data_format = "ma"
    reference = 50.0
    tokens: list[str] = []
    for raw_line in source.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.split("!", 1)[0].strip()
        if not line:
            continue
        if line.startswith("["):
            raise ValueError("Touchstone 2.x bracketed syntax is not supported by this bounded reader")
        if line.startswith("#"):
            options = line[1:].casefold().split()
            if len(options) < 3:
                raise ValueError("invalid Touchstone option line")
            unit, parameter, data_format = options[:3]
            if "r" in options:
                position = options.index("r")
                if position + 1 >= len(options):
                    raise ValueError("Touchstone reference impedance is missing")
                reference = float(options[position + 1])
            continue
        tokens.extend(line.split())
    if unit not in _FREQUENCY_SCALE:
        raise ValueError(f"unsupported Touchstone frequency unit: {unit}")
    if parameter != "s":
        raise ValueError("only S-parameter Touchstone files are supported")
    if data_format not in {"ri", "ma", "db"}:
        raise ValueError(f"unsupported Touchstone data format: {data_format}")
    width = 1 + 2 * ports * ports
    if len(tokens) % width:
        raise ValueError("Touchstone numeric data does not contain complete frequency records")
    total_points = len(tokens) // width
    returned_points = min(total_points, max_points)
    matrix_index = (column - 1) * ports + (row - 1)
    rows: list[dict[str, Any]] = []
    for point in range(returned_points):
        offset = point * width
        frequency = float(tokens[offset]) * _FREQUENCY_SCALE[unit]
        pair_offset = offset + 1 + matrix_index * 2
        value = _complex_pair(float(tokens[pair_offset]), float(tokens[pair_offset + 1]), data_format)
        magnitude = abs(value)
        rows.append(
            {
                "frequency_hz": frequency,
                "real": float(value.real),
                "imag": float(value.imag),
                "magnitude": float(magnitude),
                "db": float(20.0 * math.log10(magnitude)) if magnitude > 0.0 else -300.0,
                "phase_deg": float(math.degrees(cmath.phase(value))),
            }
        )
    return {
        "path": str(source),
        "size": size,
        "ports": ports,
        "parameter": f"S[{row},{column}]",
        "format": data_format.upper(),
        "reference_ohms": reference,
        "total_points": total_points,
        "returned_points": len(rows),
        "truncated": total_points > len(rows),
        "frequency_range_hz": None
        if not rows
        else {"min": rows[0]["frequency_hz"], "max": rows[-1]["frequency_hz"]},
        "values": rows,
    }
