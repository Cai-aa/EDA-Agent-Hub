import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from kicad_agent_mcp import cli, ipc, live_schematic, session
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


@unittest.skipUnless(os.environ.get("KICAD_MCP_GUI_TEST_CLI"), "KiCad GUI auto-launch test CLI not configured")
class NativeGuiAutoLaunchTests(unittest.TestCase):
    def _cleanup_pids(self, before_pids: set[int]) -> None:
        after = {proc["pid"] for proc in session.running_kicad_processes()}
        for pid in sorted(after - before_pids):
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
            else:
                subprocess.run(["kill", "-TERM", str(pid)], capture_output=True)
        if after - before_pids:
            time.sleep(1.5)
        session._launched_processes[:] = [proc for proc in session._launched_processes if proc.poll() is None]

    def test_pcb_cold_launch_direct_reuse_and_second_project(self):
        cli_binary = os.environ["KICAD_MCP_GUI_TEST_CLI"]
        before_pids = {proc["pid"] for proc in session.running_kicad_processes()}
        session._session_sockets.clear()
        root = Path(tempfile.mkdtemp(prefix="kicad-gui-pcb-"))
        try:
            proj1 = Project.open(root, str(write_review_fixture(root / "p1", "NET_A")))
            proj2 = Project.open(root, str(write_review_fixture(root / "p2", "NET_B")))
            cfg_home = root / "cfg"
            series = session.kicad_config_series(root, Path(cli_binary).parent / "pcbnew.exe")
            self.assertIsNotNone(series)
            src_cfg_dir = session.kicad_common_config_path(series).parent
            dst_cfg_dir = cfg_home / series
            if src_cfg_dir.is_dir():
                shutil.copytree(src_cfg_dir, dst_cfg_dir)
            else:
                dst_cfg_dir.mkdir(parents=True)
            cfg_file = dst_cfg_dir / "kicad_common.json"
            data = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.is_file() else {}
            data.setdefault("api", {})["enable_server"] = False
            cfg_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

            env_patch = {
                "KICAD_MCP_CLI": cli_binary,
                "KICAD_CONFIG_HOME": str(cfg_home),
                "KICAD_MCP_AUTO_LAUNCH": "true",
                "KICAD_MCP_LAUNCH_TIMEOUT": "45",
            }
            for key in ("KICAD_MCP_PCB_SOCKET", "KICAD_MCP_SCH_SOCKET", "KICAD_API_SOCKET"):
                env_patch[key] = ""

            with patch.dict(os.environ, env_patch):
                first = ipc.connect_editor(proj1, "pcb")
                self.assertTrue(first["connected"])
                self.assertTrue(first["launched"])
                self.assertTrue(first["api_config_updated"])
                self.assertTrue(json.loads(cfg_file.read_text(encoding="utf-8"))["api"]["enable_server"])

                board1 = ipc.live_board(proj1, "M2", 10)
                self.assertEqual(board1["matched_footprints"], 1)

                reused = ipc.connect_editor(proj1, "pcb")
                self.assertFalse(reused["launched"])
                self.assertEqual(reused["socket"], first["socket"])

                second = ipc.connect_editor(proj2, "pcb")
                self.assertTrue(second["connected"])
                self.assertTrue(second["launched"])
                self.assertNotEqual(second["socket"], first["socket"])

                board2 = ipc.live_board(proj2, "M2", 10)
                self.assertEqual(board2["matched_footprints"], 1)
                self.assertEqual(ipc.live_board(proj1, "M2", 10)["matched_footprints"], 1)
        finally:
            self._cleanup_pids(before_pids)
            session._session_sockets.clear()
            shutil.rmtree(root, ignore_errors=True)

    @unittest.skipUnless(os.environ.get("KICAD_MCP_IPC_TEST_SCHEMATIC"), "Development schematic binding not configured")
    def test_schematic_auto_launch_and_inspect(self):
        cli_binary = os.environ["KICAD_MCP_GUI_TEST_CLI"]
        before_pids = {proc["pid"] for proc in session.running_kicad_processes()}
        session._session_sockets.clear()
        root = Path(tempfile.mkdtemp(prefix="kicad-gui-sch-"))
        try:
            proj = Project.open(root, str(write_review_fixture(root / "s1", "NET_A")))
            cfg_home = root / "cfg"
            series = session.kicad_config_series(root, Path(cli_binary).parent / "eeschema.exe")
            self.assertIsNotNone(series)
            src_cfg_dir = session.kicad_common_config_path(series).parent
            dst_cfg_dir = cfg_home / series
            if src_cfg_dir.is_dir():
                shutil.copytree(src_cfg_dir, dst_cfg_dir)
            else:
                dst_cfg_dir.mkdir(parents=True)
            cfg_file = dst_cfg_dir / "kicad_common.json"
            data = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.is_file() else {}
            data.setdefault("api", {})["enable_server"] = False
            cfg_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

            env_patch = {
                "KICAD_MCP_CLI": cli_binary,
                "KICAD_CONFIG_HOME": str(cfg_home),
                "KICAD_MCP_AUTO_LAUNCH": "true",
                "KICAD_MCP_LAUNCH_TIMEOUT": "45",
            }
            for key in ("KICAD_MCP_PCB_SOCKET", "KICAD_MCP_SCH_SOCKET", "KICAD_API_SOCKET"):
                env_patch[key] = ""

            with patch.dict(os.environ, env_patch):
                first = ipc.connect_editor(proj, "schematic")
                self.assertTrue(first["connected"])
                self.assertTrue(first["launched"])
                self.assertTrue(first["api_config_updated"])
                sch = live_schematic.inspect_schematic(proj, 10, "M2")
                self.assertEqual(sch["matched_symbols"], 1)
                reused = ipc.connect_editor(proj, "schematic")
                self.assertFalse(reused["launched"])
        finally:
            self._cleanup_pids(before_pids)
            session._session_sockets.clear()
            shutil.rmtree(root, ignore_errors=True)
