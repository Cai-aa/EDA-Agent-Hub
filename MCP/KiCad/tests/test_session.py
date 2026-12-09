import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from kicad_agent_mcp import ipc, session
from kicad_agent_mcp.project import Project
from test_workflow import write_review_fixture


class _FakeDocument:
    def __init__(self, path: Path):
        self.path = path


class _FakeProject:
    def __init__(self, path: Path):
        self.path = str(path.parent)


class _FakeEditor:
    def __init__(self, path: Path):
        self.name = path.name
        self.document = _FakeDocument(path)


class _FakeVersion:
    def __init__(self, full_version: str = "10.0.1"):
        self.full_version = full_version


class _FakeProcess:
    def __init__(self, returncode=None):
        self._returncode = returncode

    def poll(self):
        return self._returncode


class SessionAutoLaunchTests(unittest.TestCase):
    def setUp(self):
        session._session_sockets.clear()

    def tearDown(self):
        session._session_sockets.clear()

    def _make_fake_kipy(self, handlers: dict[str, list], *, with_schematic: bool = False):
        module = types.ModuleType("kipy")

        class FakeKiCad:
            def __init__(self, socket_path=None, client_name=None, timeout_ms=2000):
                self.socket_path = socket_path
                self.timeout_ms = timeout_ms
                self.closed = False

            def _next_action(self):
                queue = handlers.get(self.socket_path)
                if not queue:
                    return ("unreachable", "Connection refused")
                return queue[0] if len(queue) == 1 else queue.pop(0)

            def ping(self):
                kind, payload = self._next_action()
                self._resolved = (kind, payload)
                if kind == "unreachable":
                    raise RuntimeError(f"Failed to connect to KiCad: {payload}")
                if kind == "starting":
                    raise RuntimeError("KiCad returned error: KiCad is not ready to reply")

            def get_version(self):
                return _FakeVersion()

            def get_project(self, doc):
                return _FakeProject(doc.path)

            def get_board(self):
                kind, payload = self._resolved
                if kind == "pcb":
                    return _FakeEditor(payload)
                raise RuntimeError("no handler available for request of type kiapi.common.commands.GetOpenDocuments")

            def close(self):
                self.closed = True

        if with_schematic:
            def get_schematic(self):
                kind, payload = self._resolved
                if kind == "schematic":
                    return _FakeEditor(payload)
                raise RuntimeError("Expected to be able to retrieve at least one schematic")

            FakeKiCad.get_schematic = get_schematic

        module.KiCad = FakeKiCad
        return module

    def test_connects_directly_when_matching_kicad_is_already_running(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "NET_A")))
            board = project.document("pcb")
            default_sock = "ipc://default/kicad/api.sock"
            fake_kipy = self._make_fake_kipy({default_sock: [("pcb", board)]})

            with (
                patch.dict(sys.modules, {"kipy": fake_kipy}),
                patch.dict(os.environ, {}, clear=False),
                patch.object(session, "explicit_socket", return_value=None),
                patch.object(session, "_default_socket_path", return_value=default_sock),
                patch.object(session, "_scan_active_sockets", return_value=[default_sock]),
                patch.object(session, "_spawn_editor") as spawn_mock,
                patch.object(session, "ensure_api_server_enabled") as cfg_mock,
            ):
                result = ipc.connect_editor(project, "pcb")
                self.assertTrue(result["connected"])
                self.assertFalse(result["launched"])
                self.assertFalse(result["api_config_updated"])
                self.assertEqual(result["socket"], default_sock)
                self.assertEqual(result["kicad_version"], "10.0.1")
                spawn_mock.assert_not_called()
                cfg_mock.assert_not_called()

    def test_auto_launches_enables_api_config_and_reuses_connection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "NET_A")))
            board = project.document("pcb")
            cfg_home = root / "kicad-cfg"
            cfg_file = cfg_home / "10.0" / "kicad_common.json"
            cfg_file.parent.mkdir(parents=True)
            cfg_file.write_text(
                json.dumps({"api": {"enable_server": False, "interpreter_path": "py.exe"}, "appearance": {"theme": 1}}),
                encoding="utf-8",
            )
            fake_editor = root / "KiCad" / "10.0" / "bin" / "pcbnew.exe"
            fake_editor.parent.mkdir(parents=True)
            fake_editor.write_text("", encoding="utf-8")

            default_sock = "ipc://default/kicad/api.sock"
            handlers = {default_sock: [("unreachable", "Connection refused")]}
            fake_kipy = self._make_fake_kipy(handlers)

            def fake_spawn(editor_path, expected, isolated_temp):
                self.assertEqual(editor_path, fake_editor)
                self.assertEqual(expected, board)
                self.assertIsNone(isolated_temp)
                handlers[default_sock] = [("starting", None), ("pcb", board)]
                return _FakeProcess()

            with (
                patch.dict(sys.modules, {"kipy": fake_kipy}),
                patch.dict(os.environ, {"KICAD_CONFIG_HOME": str(cfg_home), "KICAD_MCP_PCB_EDITOR": str(fake_editor)}),
                patch.object(session, "explicit_socket", return_value=None),
                patch.object(session, "_default_socket_path", return_value=default_sock),
                patch.object(session, "_scan_active_sockets", return_value=[]),
                patch.object(session, "running_kicad_processes", return_value=[]),
                patch.object(session, "_spawn_editor", side_effect=fake_spawn) as spawn_mock,
                patch.object(session, "_POLL_INTERVAL_S", 0.01),
            ):
                first = ipc.connect_editor(project, "pcb")
                self.assertTrue(first["launched"])
                self.assertTrue(first["api_config_updated"])
                self.assertEqual(first["socket"], default_sock)
                self.assertEqual(spawn_mock.call_count, 1)

                updated = json.loads(cfg_file.read_text(encoding="utf-8"))
                self.assertTrue(updated["api"]["enable_server"])
                self.assertEqual(updated["api"]["interpreter_path"], "py.exe")
                self.assertEqual(updated["appearance"], {"theme": 1})

                second = ipc.connect_editor(project, "pcb")
                self.assertFalse(second["launched"])
                self.assertFalse(second["api_config_updated"])
                self.assertEqual(spawn_mock.call_count, 1)

    def test_auto_launches_isolated_editor_when_other_project_is_open(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            proj1 = Project.open(root, str(write_review_fixture(root / "p1", "NET_A")))
            proj2 = Project.open(root, str(write_review_fixture(root / "p2", "NET_B")))
            board1 = proj1.document("pcb")
            board2 = proj2.document("pcb")

            cfg_home = root / "kicad-cfg"
            cfg_file = cfg_home / "10.0" / "kicad_common.json"
            cfg_file.parent.mkdir(parents=True)
            cfg_file.write_text(json.dumps({"api": {"enable_server": True}}), encoding="utf-8")
            fake_editor = root / "KiCad" / "10.0" / "bin" / "pcbnew.exe"
            fake_editor.parent.mkdir(parents=True)
            fake_editor.write_text("", encoding="utf-8")

            default_sock = "ipc://default/kicad/api.sock"
            handlers = {default_sock: [("pcb", board1)]}
            fake_kipy = self._make_fake_kipy(handlers)
            spawned_temp: list[Path] = []

            def fake_spawn(editor_path, expected, isolated_temp):
                self.assertIsNotNone(isolated_temp)
                spawned_temp.append(isolated_temp)
                iso_sock = f"ipc://{isolated_temp / 'kicad' / 'api.sock'}"
                handlers[iso_sock] = [("pcb", board2)]
                return _FakeProcess()

            with (
                patch.dict(sys.modules, {"kipy": fake_kipy}),
                patch.dict(os.environ, {"KICAD_CONFIG_HOME": str(cfg_home), "KICAD_MCP_PCB_EDITOR": str(fake_editor)}),
                patch.object(session, "explicit_socket", return_value=None),
                patch.object(session, "_default_socket_path", return_value=default_sock),
                patch.object(session, "_scan_active_sockets", return_value=[default_sock]),
                patch.object(session, "running_kicad_processes", return_value=[{"pid": 999, "name": "pcbnew.exe"}]),
                patch.object(session, "_spawn_editor", side_effect=fake_spawn) as spawn_mock,
                patch.object(session, "_POLL_INTERVAL_S", 0.01),
            ):
                opened = ipc.connect_editor(proj2, "pcb")
                self.assertTrue(opened["launched"])
                self.assertFalse(opened["api_config_updated"])
                self.assertEqual(len(spawned_temp), 1)
                self.assertEqual(opened["socket"], f"ipc://{spawned_temp[0] / 'kicad' / 'api.sock'}")

                reused = ipc.connect_editor(proj2, "pcb")
                self.assertFalse(reused["launched"])
                self.assertEqual(spawn_mock.call_count, 1)

    def test_waits_for_already_starting_kicad_without_launching_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "NET_A")))
            board = project.document("pcb")
            default_sock = "ipc://default/kicad/api.sock"
            fake_kipy = self._make_fake_kipy({default_sock: [("starting", None), ("pcb", board)]})

            with (
                patch.dict(sys.modules, {"kipy": fake_kipy}),
                patch.object(session, "explicit_socket", return_value=None),
                patch.object(session, "_default_socket_path", return_value=default_sock),
                patch.object(session, "_scan_active_sockets", return_value=[default_sock]),
                patch.object(session, "_spawn_editor") as spawn_mock,
                patch.object(session, "_POLL_INTERVAL_S", 0.01),
            ):
                result = ipc.connect_editor(project, "pcb")
                self.assertFalse(result["launched"])
                spawn_mock.assert_not_called()

    def test_refuses_duplicate_launch_when_target_is_locked_without_ipc(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "NET_A")))
            board = project.document("pcb")
            (board.parent / f"~{board.name}.lck").write_text("locked", encoding="utf-8")
            default_sock = "ipc://default/kicad/api.sock"
            fake_kipy = self._make_fake_kipy({default_sock: [("unreachable", "Connection refused")]})

            with (
                patch.dict(sys.modules, {"kipy": fake_kipy}),
                patch.object(session, "explicit_socket", return_value=None),
                patch.object(session, "_default_socket_path", return_value=default_sock),
                patch.object(session, "_scan_active_sockets", return_value=[]),
                patch.object(session, "running_kicad_processes", return_value=[{"pid": 123, "name": "kicad.exe"}]),
                patch.object(session, "_spawn_editor") as spawn_mock,
            ):
                with self.assertRaisesRegex(ValueError, "Enable KiCad API"):
                    ipc.connect_editor(project, "pcb")
                spawn_mock.assert_not_called()

    def test_respects_auto_launch_disabled_and_pinned_sockets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "NET_A")))
            default_sock = "ipc://default/kicad/api.sock"
            fake_kipy = self._make_fake_kipy({default_sock: [("unreachable", "Connection refused")]})

            with (
                patch.dict(sys.modules, {"kipy": fake_kipy}),
                patch.dict(os.environ, {"KICAD_MCP_AUTO_LAUNCH": "false"}),
                patch.object(session, "explicit_socket", return_value=None),
                patch.object(session, "_default_socket_path", return_value=default_sock),
                patch.object(session, "_scan_active_sockets", return_value=[]),
                patch.object(session, "_spawn_editor") as spawn_mock,
            ):
                with self.assertRaisesRegex(ValueError, "auto-launch is disabled"):
                    ipc.connect_editor(project, "pcb")
                spawn_mock.assert_not_called()

            pinned_sock = "ipc://pinned/api.sock"
            fake_kipy_pinned = self._make_fake_kipy({pinned_sock: [("unreachable", "Connection refused")]})
            with (
                patch.dict(sys.modules, {"kipy": fake_kipy_pinned}),
                patch.dict(os.environ, {"KICAD_MCP_PCB_SOCKET": pinned_sock, "KICAD_MCP_AUTO_LAUNCH": "true"}),
                patch.object(session, "_spawn_editor") as spawn_mock,
            ):
                with self.assertRaisesRegex(ValueError, "IPC request failed"):
                    ipc.connect_editor(project, "pcb")
                spawn_mock.assert_not_called()

    def test_schematic_binding_check_fails_before_launching_editor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = Project.open(root, str(write_review_fixture(root / "demo", "NET_A")))
            fake_kipy = self._make_fake_kipy({}, with_schematic=False)

            with (
                patch.dict(sys.modules, {"kipy": fake_kipy}),
                patch.object(session, "_spawn_editor") as spawn_mock,
            ):
                with self.assertRaisesRegex(ValueError, "KiCad 11 development IPC binding"):
                    ipc.connect_editor(project, "schematic")
                spawn_mock.assert_not_called()

    def test_ensure_api_server_enabled_creates_missing_config_and_skips_when_true(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            cfg_home = root / "cfg"
            fake_editor = root / "KiCad" / "10.99" / "bin" / "eeschema.exe"
            fake_editor.parent.mkdir(parents=True)
            fake_editor.write_text("", encoding="utf-8")

            with patch.dict(os.environ, {"KICAD_CONFIG_HOME": str(cfg_home)}):
                path, changed = session.ensure_api_server_enabled(root, fake_editor)
                self.assertTrue(changed)
                self.assertEqual(path, cfg_home / "10.99" / "kicad_common.json")
                self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"api": {"enable_server": True}})

                path2, changed2 = session.ensure_api_server_enabled(root, fake_editor)
                self.assertFalse(changed2)
                self.assertEqual(path2, path)


if __name__ == "__main__":
    unittest.main()
