import os
import subprocess
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from kicad_agent_mcp import cli, ipc, live_schematic
from kicad_agent_mcp.project import Project
from test_workflow import FOOTPRINT, write_review_fixture


@contextmanager
def native_editor(path: Path, socket_variable: str):
    from kipy import KiCad

    cli_binary = os.environ["KICAD_MCP_IPC_TEST_CLI"]
    socket_file = path.parent / "api.sock"
    socket = f"ipc://{socket_file}"
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as log:
        process = subprocess.Popen(
            [cli_binary, "api-server", "--socket", str(socket_file), str(path)],
            stdout=log, stderr=log,
        )
        try:
            for _ in range(20):
                try:
                    connection = KiCad(socket_path=socket, timeout_ms=500)
                    connection.ping()
                    break
                except Exception:
                    if process.poll() is not None:
                        log.seek(0)
                        raise RuntimeError(f"KiCad IPC test process exited: {log.read()}")
                    time.sleep(0.25)
            else:
                raise RuntimeError("KiCad IPC test process did not become ready")
            with patch.dict(os.environ, {socket_variable: socket, "KICAD_MCP_CLI": cli_binary}):
                yield connection
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


@unittest.skipUnless(os.environ.get("KICAD_MCP_IPC_TEST_CLI"), "KiCad headless IPC binary not configured")
class NativeLiveStepTests(unittest.TestCase):
    def test_board_move_and_routing_commit_before_explicit_save(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "REVIEW_A")))
            board_path = project.document("pcb")
            original = board_path.read_bytes()
            with native_editor(board_path, "KICAD_MCP_PCB_SOCKET"):
                before = ipc.inspect_pads(project, "M2", 10)
                self.assertEqual(before["pads"][0]["x_mm"], 20.0)
                move = ipc.move_footprint(project, FOOTPRINT, "22", "25")
                self.assertEqual(move["footprint"]["x_mm"], 22.0)
                self.assertEqual(ipc.inspect_pads(project, "M2", 10)["pads"][0]["x_mm"], 22.0)
                points = [("22", "25"), ("30", "25"), ("32", "27")]
                added = ipc.route_tracks(project, "/REVIEW_A", points, "F.Cu", "0.25")
                self.assertEqual(len(added["tracks"]), 2)
                self.assertFalse(ipc.route_tracks(project, "/REVIEW_A", points, "F.Cu", "0.25")["changed"])
                self.assertEqual(board_path.read_bytes(), original)
                self.assertTrue(ipc.save_document(project, "pcb")["saved"])
                self.assertIn("(segment", board_path.read_text(encoding="utf-8"))
                self.assertIn(cli.check(project, "drc", 10)["status"], ("passed", "findings"))

    @unittest.skipUnless(os.environ.get("KICAD_MCP_IPC_TEST_SCHEMATIC"), "Development schematic binding not configured")
    def test_schematic_symbol_wire_and_saved_netlist(self):
        from kipy.proto.common.types.library_types_pb2 import LibraryType

        default = Path(os.environ["KICAD_MCP_IPC_TEST_CLI"]).parent.parent
        device_library = Path(os.environ.get("KICAD_MCP_IPC_DEVICE_LIBRARY",
                                             default / "share/kicad/symbols/Device.kicad_sym"))
        self.assertTrue(device_library.is_file(), device_library)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "REVIEW_A")))
            (project.file.parent / "sym-lib-table").write_text(
                f'(sym_lib_table (version 7) (lib (name "Device") (type "KiCad")'
                f' (uri "{device_library.as_posix()}") (options "") (descr "")))',
                encoding="utf-8",
            )
            source = project.document("schematic")
            original = source.read_bytes()
            with native_editor(source, "KICAD_MCP_SCH_SOCKET") as connection:
                connection.load_all_libraries(LibraryType.LT_SYMBOL)
                connection.wait_for_libraries(LibraryType.LT_SYMBOL, timeout_s=15)
                first = live_schematic.place_symbol(project, "Device:R", "R1", "63.5", "50.8")
                second = live_schematic.place_symbol(project, "Device:R", "R2", "76.2", "50.8")
                fields = live_schematic.set_symbol_fields(project, first["symbol"]["uuid"], "1k", None)
                self.assertEqual(fields["symbol"]["value"], "1k")
                self.assertEqual(second["symbol"]["reference"], "R2")
                self.assertIn(("2", 63.5, 54.61), [
                    (pin["number"], pin["x_mm"], pin["y_mm"]) for pin in first["symbol"]["pins"]
                ])
                wire = [("63.5", "54.61"), ("63.5", "57.15"), ("76.2", "57.15"), ("76.2", "54.61")]
                self.assertTrue(live_schematic.wire_points(project, wire)["changed"])
                self.assertFalse(live_schematic.wire_points(project, wire)["changed"])
                self.assertEqual(source.read_bytes(), original)
                self.assertTrue(ipc.save_document(project, "schematic")["saved"])
                native_nets = cli.export_netlist(project)
                self.assertTrue(any(
                    {("R1", "2"), ("R2", "2")} <= {(n.get("ref"), n.get("pin")) for n in net.findall("node")}
                    for net in native_nets.findall("./nets/net")
                ))
