"""Lightweight NX assembly reference for the exact PCB outline and hole pattern."""

from build123d import Align, Color, Cylinder, Location

from power_module_enclosure import (
    MOUNT_POINTS,
    PCB_LENGTH,
    PCB_THICKNESS,
    PCB_WIDTH,
    rounded_prism,
)


def gen_step():
    board = rounded_prism(PCB_LENGTH, PCB_WIDTH, PCB_THICKNESS, 2.0, 5.2)
    for x, y in MOUNT_POINTS:
        hole = Cylinder(
            1.6,
            PCB_THICKNESS + 0.4,
            align=(Align.CENTER, Align.CENTER, Align.MIN),
        ).moved(Location((x, y, 5.1)))
        board = board - hole
    board.label = "pcb_reference_65x35"
    board.color = Color(0.08, 0.42, 0.18)
    return board

