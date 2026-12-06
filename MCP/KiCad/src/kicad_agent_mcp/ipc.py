from __future__ import annotations

import hashlib
import os
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

from .project import Project, coordinate, patch_footprint

if TYPE_CHECKING:
    from kipy.board_types import FootprintInstance


editor_lock = RLock()


@contextmanager
def attached(project: Project, kind: str):
    expected = project.document(kind)
    try:
        from kipy import KiCad
    except ImportError as exc:
        raise ValueError("Install the KiCad IPC Python binding") from exc

    try:
        socket = os.environ.get(f"KICAD_MCP_{'PCB' if kind == 'pcb' else 'SCH'}_SOCKET")
        if socket and not socket.startswith("ipc://"):
            socket = f"ipc://{socket}"
        connection = KiCad(socket_path=socket, client_name="eda-agent-hub-kicad", timeout_ms=5000)
        connection.ping()
        if kind == "schematic" and not hasattr(connection, "get_schematic"):
            raise ValueError("Live schematic edits require the KiCad 11 development IPC binding")
        editor = connection.get_board() if kind == "pcb" else connection.get_schematic()
        live_path = Path(editor.name)
        if not live_path.is_absolute():
            live_path = Path(connection.get_project(editor.document).path) / live_path
        if not live_path.is_absolute() or live_path.resolve() != expected:
            raise ValueError(f"KiCad's open {kind} does not match the requested project: {live_path}")
        yield connection, editor, expected
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"KiCad {kind} IPC request failed: {exc}") from exc


def live_board(project: Project, reference: str, limit: int, select_uuid: str | None = None) -> dict:
    with editor_lock, attached(project, "pcb") as (connection, board, expected):
        footprints = board.get_footprints()
        if select_uuid is not None:
            items = [item for item in footprints if item.id.value == select_uuid]
            if len(items) != 1:
                raise ValueError("Target UUID must identify one footprint in the open board")
            board.add_to_selection(items)
            if not any(item.id.value == select_uuid for item in board.get_selection()):
                raise ValueError("KiCad did not report the footprint in its current selection")
        matches = [item for item in footprints if not reference or item.reference_field.text.value == reference]
        return {
            "source": "live_ipc",
            "board": str(expected),
            "kicad_version": connection.get_version().full_version,
            "total_footprints": len(footprints),
            "matched_footprints": len(matches),
            "footprints": [_row(item) for item in matches[:limit]],
            "selected_uuid": select_uuid,
        }


@contextmanager
def editor_step(editor, label: str):
    commit = editor.begin_commit()
    try:
        yield
    except Exception:
        try:
            editor.drop_commit(commit)
        except Exception as rollback_error:
            raise ValueError(
                "KiCad could not confirm rollback. Inspect the open editor before trying again."
            ) from rollback_error
        raise
    try:
        editor.push_commit(commit, label)
    except Exception as exc:
        try:
            editor.drop_commit(commit)
        except Exception:
            raise ValueError(
                "KiCad did not confirm the commit or rollback. Inspect the open editor before retrying."
            ) from exc
        raise ValueError(f"KiCad rejected the step and discarded it: {exc}") from exc


def vector(x: int, y: int):
    from kipy.geometry import Vector2

    return Vector2.from_xy(x, y)


def to_nm(value: str) -> int:
    return int(Decimal(coordinate(value)) * 1_000_000)


def xy(position) -> tuple[int, int]:
    return position.x, position.y


def _footprint(board, item_uuid: str):
    matches = [item for item in board.get_footprints() if item.id.value == item_uuid]
    if len(matches) != 1:
        raise ValueError("Target UUID must identify one footprint in the open board")
    return matches[0]


def move_footprint(project: Project, item_uuid: str, x_mm: str, y_mm: str) -> dict:
    destination = to_nm(x_mm), to_nm(y_mm)
    with editor_lock, attached(project, "pcb") as (_, board, path):
        footprint = _footprint(board, item_uuid)
        prior = _row(footprint)
        if footprint.locked:
            raise ValueError("The footprint is locked")
        if xy(footprint.position) == destination:
            return {"document": str(path), "source": "live_ipc", "changed": False, "footprint": prior}

        # UpdateItems transmits a whole footprint. Keep a native baseline to
        # detect unexpected changes after KiCad publishes the undoable step.
        before_without_xy, _ = patch_footprint(board.get_as_string(), item_uuid, "0", "0")
        with editor_step(board, f"Move {prior['reference']}"):
            footprint.position = vector(*destination)
            changed = board.update_items(footprint)
            if len(changed) != 1 or xy(changed[0].position) != destination:
                raise ValueError("KiCad did not apply the exact footprint position")
        try:
            result = _footprint(board, item_uuid)
            after_without_xy, _ = patch_footprint(board.get_as_string(), item_uuid, "0", "0")
        except Exception as exc:
            raise ValueError("Could not verify the committed move. Inspect or undo it in KiCad.") from exc
        if xy(result.position) != destination or after_without_xy != before_without_xy:
            raise ValueError("Move was committed, but additional data changed. Undo the move in KiCad before retrying.")
        return {"document": str(path), "source": "live_ipc", "changed": True, "before": prior, "footprint": _row(result)}


def inspect_pads(project: Project, reference: str, limit: int) -> dict:
    with editor_lock, attached(project, "pcb") as (_, board, path):
        matches = [item for item in board.get_footprints() if item.reference_field.text.value == reference]
        if len(matches) != 1:
            raise ValueError("The reference must identify one footprint in the open PCB")
        ids = {item.id.value for item in matches[0].definition.pads}
        pads = [pad for pad in board.get_pads() if pad.id.value in ids]
        return {"document": str(path), "source": "live_ipc", "reference": reference, "count": len(pads),
                "pads": [{"uuid": pad.id.value, "number": pad.number, "net": pad.net.name,
                          "x_mm": pad.position.x / 1_000_000, "y_mm": pad.position.y / 1_000_000}
                         for pad in pads[:limit]]}


def route_tracks(
    project: Project, net_name: str, points: list[tuple[str, str]], layer_name: str, width_mm: str,
) -> dict:
    width = to_nm(width_mm)
    if width <= 0:
        raise ValueError("Track width must be positive")
    positions = [(to_nm(x), to_nm(y)) for x, y in points]
    edges = [tuple(sorted(edge)) for edge in zip(positions, positions[1:])]
    if any(start == end for start, end in edges) or len(set(edges)) != len(edges):
        raise ValueError("Track segments must have distinct endpoints and may not repeat in one step")
    with editor_lock, attached(project, "pcb") as (_, board, path):
        from kipy.board_types import Track
        from kipy.proto.board import BoardLayer

        layers = [layer for layer in board.get_enabled_layers()
                  if layer != BoardLayer.BL_UNKNOWN and board.get_layer_name(layer) == layer_name]
        if len(layers) != 1 or not layer_name.endswith(".Cu"):
            raise ValueError("Use an enabled copper layer's exact name")
        layer = layers[0]
        nets = [net for net in board.get_nets() if net.name == net_name]
        if len(nets) != 1:
            raise ValueError("The net name must identify one existing board net")
        net = nets[0]
        existing = {}
        for track in board.get_tracks():
            if isinstance(track, Track) and track.net.name == net_name and track.layer == layer:
                key = tuple(sorted((xy(track.start), xy(track.end))))
                existing.setdefault(key, []).append(track)
        new_segments = []
        for (start, end) in edges:
            matches = existing.get((start, end), [])
            if matches:
                if len(matches) != 1 or matches[0].width != width:
                    raise ValueError("A matching segment exists with ambiguous geometry or a different width")
                continue
            track = Track()
            track.start, track.end = vector(*start), vector(*end)
            track.width, track.layer, track.net = width, layer, net
            new_segments.append(track)
        if not new_segments:
            return {"document": str(path), "source": "live_ipc", "changed": False, "tracks": []}

        def signature(track):
            return (tuple(sorted((xy(track.start), xy(track.end)))), track.width, track.layer, track.net.name)

        expected = {signature(track) for track in new_segments}
        with editor_step(board, f"Route {net_name}"):
            created = board.create_items(new_segments)
            if len(created) != len(new_segments) or {signature(item) for item in created} != expected:
                raise ValueError("KiCad did not create the requested copper segments")
        ids = [item.id.value for item in created]
        observed = {track.id.value: signature(track) for track in board.get_tracks() if track.id.value in ids}
        if len(observed) != len(ids) or set(observed.values()) != expected:
            raise ValueError("Copper was committed, but readback did not match. Inspect the editor before retrying.")
        return {"document": str(path), "source": "live_ipc", "changed": True, "tracks": ids, "net": net_name}


def save_document(project: Project, kind: str) -> dict:
    with editor_lock, attached(project, kind) as (_, editor, path):
        editor.save()
        return {"document": str(path), "source": "live_ipc", "saved": True,
                "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def _row(item: FootprintInstance) -> dict:
    return {
        "uuid": item.id.value,
        "reference": item.reference_field.text.value,
        "x_mm": item.position.x / 1_000_000,
        "y_mm": item.position.y / 1_000_000,
        "locked": item.locked,
    }
