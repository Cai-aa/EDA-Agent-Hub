"""Deterministic geometric checks for the enclosure source geometry."""

import json

from power_module_enclosure import (
    BASE_HEIGHT,
    MOUNT_POINTS,
    OUTER_LENGTH,
    OUTER_WIDTH,
    TOTAL_HEIGHT,
    make_base,
    make_lid,
    make_pcb,
)


def bbox_dict(shape):
    bbox = shape.bounding_box()
    return {
        "min": [bbox.min.X, bbox.min.Y, bbox.min.Z],
        "max": [bbox.max.X, bbox.max.Y, bbox.max.Z],
        "size": [bbox.size.X, bbox.size.Y, bbox.size.Z],
    }


base = make_base()
lid = make_lid()
pcb = make_pcb()

base_pcb_overlap = sum((base & solid).volume for solid in pcb.solids())
lid_pcb_overlap = sum((lid & solid).volume for solid in pcb.solids())
base_lid_overlap = (base & lid).volume

checks = {
    "base_valid": bool(base.is_valid),
    "lid_valid": bool(lid.is_valid),
    "pcb_valid": bool(pcb.is_valid),
    "base_solid_count": len(base.solids()),
    "lid_solid_count": len(lid.solids()),
    "lid_solids": [
        {"volume_mm3": solid.volume, "bbox": bbox_dict(solid)}
        for solid in lid.solids()
    ],
    "pcb_solid_count": len(pcb.solids()),
    "base_volume_mm3": base.volume,
    "lid_volume_mm3": lid.volume,
    "base_bbox": bbox_dict(base),
    "lid_bbox": bbox_dict(lid),
    "pcb_bbox": bbox_dict(pcb),
    "base_pcb_overlap_mm3": base_pcb_overlap,
    "lid_pcb_overlap_mm3": lid_pcb_overlap,
    "base_lid_overlap_mm3": base_lid_overlap,
    "mount_points_mm": [list(point) for point in MOUNT_POINTS],
    "expected_closed_size_mm": [OUTER_LENGTH, OUTER_WIDTH, TOTAL_HEIGHT],
    "seam_z_mm": BASE_HEIGHT,
}

checks["pass"] = all(
    (
        checks["base_valid"],
        checks["lid_valid"],
        checks["pcb_valid"],
        checks["base_solid_count"] == 1,
        checks["lid_solid_count"] == 1,
        base_pcb_overlap < 1e-5,
        lid_pcb_overlap < 1e-5,
        base_lid_overlap < 1e-5,
    )
)

print(json.dumps(checks, indent=2))
