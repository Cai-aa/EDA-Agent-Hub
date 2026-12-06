"""Parametric enclosure for the protected 65 x 35 mm power-module PCB.

Coordinate convention:
- Assembly origin is the PCB centre in XY.
- Base bottom is Z=0 and +Z points upward.
- The closed enclosure occupies Z=0..20 mm.
"""

from pathlib import Path

from build123d import (
    Align,
    Box,
    Color,
    Compound,
    Cylinder,
    Location,
    RectangleRounded,
    Text,
    extrude,
    fillet,
    import_step,
)


# PCB-derived envelope and mounting pattern (mm)
PCB_LENGTH = 65.0
PCB_WIDTH = 35.0
PCB_THICKNESS = 1.6
PCB_STEP = Path(r"E:\Users\Cai\Downloads\1\1_power_module.step")
MOUNT_POINTS = (
    (-27.5, 12.5),
    (27.5, 12.5),
    (-28.5, -12.5),
    (27.5, -12.5),
)

# Enclosure parameters
OUTER_LENGTH = 72.0
OUTER_WIDTH = 42.0
OUTER_RADIUS = 5.0
WALL = 2.4
BASE_HEIGHT = 8.0
FLOOR = 2.2
LID_HEIGHT = 12.0
TOTAL_HEIGHT = BASE_HEIGHT + LID_HEIGHT
TOP_THICKNESS = 2.2
STANDOFF_HEIGHT = 3.0
STANDOFF_OD = 6.6
PILOT_DIAMETER = 2.7
LID_CLEARANCE_DIAMETER = 3.4
COUNTERBORE_DIAMETER = 6.4
COUNTERBORE_DEPTH = 1.8
SEAM_CLEARANCE = 0.30
LIP_HEIGHT = 1.0
LIP_WALL = 1.2


def rounded_prism(length, width, height, radius, z0=0.0):
    """Create a centred rounded-rectangle prism."""
    return extrude(RectangleRounded(length, width, radius), amount=height).moved(
        Location((0, 0, z0))
    )


def top_perimeter_edges(part, z_value, tolerance=1e-5):
    return [edge for edge in part.edges() if abs(edge.center().Z - z_value) < tolerance]


def make_base():
    """Lower shell with PCB standoffs and blind screw pilots."""
    outer = rounded_prism(OUTER_LENGTH, OUTER_WIDTH, BASE_HEIGHT, OUTER_RADIUS)
    try:
        outer = fillet(top_perimeter_edges(outer, BASE_HEIGHT), radius=1.0)
    except Exception:
        # The rounded planform already provides safe exterior corners.
        pass

    inner_length = OUTER_LENGTH - 2 * WALL
    inner_width = OUTER_WIDTH - 2 * WALL
    inner = rounded_prism(
        inner_length,
        inner_width,
        BASE_HEIGHT - FLOOR + 1.0,
        max(OUTER_RADIUS - WALL, 1.0),
        FLOOR,
    )
    base = outer - inner

    for x, y in MOUNT_POINTS:
        boss = Cylinder(
            STANDOFF_OD / 2,
            STANDOFF_HEIGHT,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, FLOOR)))
        base = base + boss

        pilot = Cylinder(
            PILOT_DIAMETER / 2,
            FLOOR + STANDOFF_HEIGHT - 1.0,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, 1.0)))
        base = base - pilot

    # Wire-entry windows are split across the base/lid seam for easy assembly.
    left_window = Box(
        7.0,
        12.0,
        11.0,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    ).moved(Location((-OUTER_LENGTH / 2, 2.2, 4.2)))
    right_window = Box(
        7.0,
        13.0,
        11.0,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    ).moved(Location((OUTER_LENGTH / 2, 2.0, 4.2)))
    base = base - left_window - right_window

    base.label = "enclosure_base"
    base.color = Color(0.14, 0.17, 0.20)
    return base


def make_lid():
    """Rounded upper shell with locating lip, vents and recessed fasteners."""
    outer = rounded_prism(
        OUTER_LENGTH,
        OUTER_WIDTH,
        LID_HEIGHT,
        OUTER_RADIUS,
        BASE_HEIGHT,
    )
    try:
        outer = fillet(top_perimeter_edges(outer, TOTAL_HEIGHT), radius=1.8)
    except Exception:
        pass

    inner = rounded_prism(
        OUTER_LENGTH - 2 * WALL,
        OUTER_WIDTH - 2 * WALL,
        LID_HEIGHT - TOP_THICKNESS + 1.0,
        max(OUTER_RADIUS - WALL, 1.0),
        BASE_HEIGHT - 1.0,
    )
    lid = outer - inner

    # A recessed top panel leaves a clean raised perimeter frame.
    top_recess = rounded_prism(61.0, 31.0, 0.65, 4.0, TOTAL_HEIGHT - 0.55)
    lid = lid - top_recess

    # Interlocking locating lip: 0.30 mm clearance per side inside the base.
    lip_outer_length = OUTER_LENGTH - 2 * WALL - 2 * SEAM_CLEARANCE
    lip_outer_width = OUTER_WIDTH - 2 * WALL - 2 * SEAM_CLEARANCE
    lip_outer = rounded_prism(
        lip_outer_length,
        lip_outer_width,
        LIP_HEIGHT,
        max(OUTER_RADIUS - WALL - SEAM_CLEARANCE, 1.0),
        BASE_HEIGHT - LIP_HEIGHT + 0.1,
    )
    lip_inner = rounded_prism(
        lip_outer_length - 2 * LIP_WALL,
        lip_outer_width - 2 * LIP_WALL,
        LIP_HEIGHT + 0.4,
        max(OUTER_RADIUS - WALL - SEAM_CLEARANCE - LIP_WALL, 0.8),
        BASE_HEIGHT - LIP_HEIGHT,
    )
    lip = lip_outer - lip_inner

    # A shallow internal flange bridges the clearance gap and makes the lip
    # one continuous printable body with the lid wall, without entering the base.
    flange_outer = rounded_prism(
        OUTER_LENGTH - 2 * WALL + 0.6,
        OUTER_WIDTH - 2 * WALL + 0.6,
        0.45,
        max(OUTER_RADIUS - WALL + 0.3, 1.0),
        BASE_HEIGHT,
    )
    flange_inner = rounded_prism(
        lip_outer_length - 2 * LIP_WALL,
        lip_outer_width - 2 * LIP_WALL,
        0.65,
        max(OUTER_RADIUS - WALL - SEAM_CLEARANCE - LIP_WALL, 0.8),
        BASE_HEIGHT - 0.1,
    )
    lid = lid + lip + (flange_outer - flange_inner)

    # Five angled ventilation slots sit above the regulator and protection area.
    for y in (-5.5, -2.2, 1.1, 4.4, 7.7):
        slot = rounded_prism(18.0, 1.8, 4.0, 0.85, TOTAL_HEIGHT - 3.0).moved(
            Location((8.0, y, 0), (0, 0, 12.0))
        )
        lid = lid - slot

    # Through holes and shallow counterbores for four M3 lid screws.
    for x, y in MOUNT_POINTS:
        through = Cylinder(
            LID_CLEARANCE_DIAMETER / 2,
            LID_HEIGHT + LIP_HEIGHT + 2.0,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, BASE_HEIGHT - LIP_HEIGHT)))
        head = Cylinder(
            COUNTERBORE_DIAMETER / 2,
            COUNTERBORE_DEPTH + 0.4,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, TOTAL_HEIGHT - COUNTERBORE_DEPTH)))
        lid = lid - through - head

    left_window = Box(
        7.0,
        12.0,
        11.0,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    ).moved(Location((-OUTER_LENGTH / 2, 2.2, 4.2)))
    right_window = Box(
        7.0,
        13.0,
        11.0,
        align=(Align.CENTER, Align.CENTER, Align.MIN),
    ).moved(Location((OUTER_LENGTH / 2, 2.0, 4.2)))
    lid = lid - left_window - right_window

    # Low-profile raised product mark within the recessed panel.
    try:
        mark = extrude(Text("5V / 3V3", font_size=4.0, font="Arial"), amount=0.35)
        mark = mark.moved(Location((-11.5, -0.5, TOTAL_HEIGHT - 0.58)))
        lid = lid + mark
    except Exception:
        pass

    lid.label = "vented_enclosure_lid"
    lid.color = Color(0.10, 0.28, 0.43)
    return lid


def make_pcb():
    """Import and centre the exact KiCad STEP board in the enclosure."""
    pcb = import_step(PCB_STEP)
    # KiCad STEP bounds are X=0..65, Y=-35..0; Z shift seats the board on bosses.
    pcb = pcb.moved(Location((-PCB_LENGTH / 2, PCB_WIDTH / 2, 5.25)))
    pcb.label = "protected_5v_3v3_pcb"
    return pcb


def gen_step():
    base = make_base()
    pcb = make_pcb()
    lid = make_lid()
    assembly = Compound(label="power_module_enclosure_assembly", children=[base, pcb, lid])
    return assembly


if __name__ == "__main__":
    gen_step()
