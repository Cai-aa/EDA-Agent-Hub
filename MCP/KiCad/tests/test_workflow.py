import asyncio
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from kicad_agent_mcp.project import Project, patch_footprint, patch_value
from kicad_agent_mcp.review import review_design


FOOTPRINT = "11111111-1111-4111-8111-111111111111"
SYMBOL = "22222222-2222-4222-8222-222222222222"
BOARD = f"""(kicad_pcb (version 20240108) (generator "kicad_mcp_test")
  (general (thickness 1.6))
  (paper "A4")
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal)
    (37 "F.SilkS" user "F.Silkscreen") (44 "Edge.Cuts" user))
  (setup (pad_to_mask_clearance 0))
  (footprint "Demo:Marker" (layer "F.Cu") (uuid "{FOOTPRINT}") (at 20 25 0)
    (property "Reference" "M1" (at 0 0 0) (layer "F.SilkS")
      (effects (font (size 1 1) (thickness 0.15))))
    (attr exclude_from_pos_files exclude_from_bom board_only))
  (gr_rect (start 10 10) (end 60 50)
    (stroke (width 0.05) (type default)) (fill none) (layer "Edge.Cuts"))
)
"""
SCHEMATIC = f"""(kicad_sch (version 20250114) (generator "kicad_mcp_test")
  (uuid "33333333-3333-4333-8333-333333333333")
  (paper "A4")
  (lib_symbols
    (symbol "Demo:Marker"
      (pin_names (offset 0))
      (exclude_from_sim no) (in_bom yes) (on_board no)
      (property "Reference" "M" (at 0 0 0) (effects (font (size 1 1))))
      (property "Value" "Marker" (at 0 -2 0) (effects (font (size 1 1))))
      (symbol "Marker_0_1"
        (circle (center 0 0) (radius 1)
          (stroke (width 0.15) (type default)) (fill (type none))))))
  (symbol (lib_id "Demo:Marker") (at 50 50 0) (unit 1)
    (exclude_from_sim no) (in_bom yes) (on_board no) (dnp no)
    (uuid "{SYMBOL}")
    (property "Reference" "M2" (at 50 48 0) (effects (font (size 1 1))))
    (property "Value" "Marker" (at 50 52 0) (effects (font (size 1 1))))
    (instances (project "fixture"
      (path "/33333333-3333-4333-8333-333333333333" (reference "M2") (unit 1)))))
)
"""

CONNECTED_SYMBOL = """(symbol "Marker_1_1"
  (pin passive line (at -2.54 0 0) (length 2.54)
    (name "INPUT" (effects (font (size 1 1))))
    (number "1" (effects (font (size 1 1))))))"""


def write_review_fixture(directory: Path, net: str) -> Path:
    directory.mkdir()
    project = directory / "fixture.kicad_pro"
    project.write_text("{}")
    schematic = SCHEMATIC.replace("(on_board no)", "(on_board yes)").replace(
        "(fill (type none))))))", f"(fill (type none)))) {CONNECTED_SYMBOL}))",
    ).replace("(at 50 50 0)", "(at 50.8 50.8 0)").replace(
        '    (instances (project "fixture"',
        '    (property "Footprint" "Demo:Marker" (at 50.8 50.8 0) (effects (font (size 1 1))))\n'
        '    (instances (project "fixture"',
    )
    schematic = schematic.rstrip()[:-1] + f"""
  (wire (pts (xy 45.72 50.8) (xy 48.26 50.8))
    (stroke (width 0) (type default)) (uuid "44444444-4444-4444-8444-444444444444"))
  (label "{net}" (at 45.72 50.8 0)
    (effects (font (size 1 1)) (justify left bottom))
    (uuid "55555555-5555-4555-8555-555555555555"))
)"""
    project.with_suffix(".kicad_sch").write_text(schematic, encoding="utf-8")
    # Both versions intentionally retain the baseline pad assignment.
    board = BOARD.replace('  (footprint "Demo:Marker"', '  (net 1 "/REVIEW_A")\n  (footprint "Demo:Marker"')
    board = board.replace('"Reference" "M1"', '"Reference" "M2"').replace(
        "(attr exclude_from_pos_files exclude_from_bom board_only))",
        f'''(path "/33333333-3333-4333-8333-333333333333/{SYMBOL}")
    (property "Value" "Marker" (at 0 1 0) (layer "F.SilkS")
      (effects (font (size 1 1) (thickness 0.15))))
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 1 "/REVIEW_A") (uuid "66666666-6666-4666-8666-666666666666")))''',
    )
    project.with_suffix(".kicad_pcb").write_text(board, encoding="utf-8")
    return project


class DocumentTests(unittest.TestCase):
    def test_footprint_patch_preserves_other_bytes_and_rejects_locked_footprint(self):
        edited, _ = patch_footprint(BOARD, FOOTPRINT, "25.2", "28")
        self.assertEqual(edited, BOARD.replace("(at 20 25 0)", "(at 25.200000 28.000000 0)"))
        locked = BOARD.replace("(layer \"F.Cu\") (uuid", "(layer \"F.Cu\") (locked yes) (uuid")
        with self.assertRaisesRegex(ValueError, "locked"):
            patch_footprint(locked, FOOTPRINT, "25.2", "28")

    def test_value_patch_preserves_reference_and_escapes_value(self):
        data = f'(kicad_sch (symbol (uuid "{SYMBOL}") (property "Reference" "R1") (property "Value" "10k")))'
        edited, summary = patch_value(data, SYMBOL, '10k "A"')
        self.assertEqual(summary["reference"], "R1")
        self.assertEqual(edited, data.replace('"10k"', r'"10k \"A\""'))

    def test_project_cannot_escape_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            outside = parent / "outside.kicad_pro"
            outside.write_text("{}")
            inside = parent / "inside"
            inside.mkdir()
            with self.assertRaisesRegex(ValueError, "outside"):
                Project.open(inside, "../outside.kicad_pro")

    def test_review_rejects_changes_to_a_child_sheet_during_checks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "fixture.kicad_pro"
            project.write_text("{}")
            project.with_suffix(".kicad_sch").write_text(
                '(kicad_sch (sheet (property "Sheetfile" "child.kicad_sch")))',
                encoding="utf-8",
            )
            child = root / "child.kicad_sch"
            child.write_text("(kicad_sch)", encoding="utf-8")

            def edit_during_check(*args):
                child.write_text("(kicad_sch (version 20250114))", encoding="utf-8")
                return {"check": "erc", "status": "passed"}

            target = Project.open(root, project.name)
            with patch("kicad_agent_mcp.cli.check", side_effect=edit_during_check):
                with self.assertRaisesRegex(ValueError, "inputs changed"):
                    review_design(target, "schematic", [], 25)


@unittest.skipUnless(os.environ.get("KICAD_MCP_TEST_CLI"), "Native KiCad CLI not configured")
class NativeWorkflowTests(unittest.TestCase):
    def test_stdio_native_checks_and_revision_bound_candidate(self):
        asyncio.run(self.exercise())

    async def exercise(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "fixture.kicad_pro"
            project.write_text("{}")
            board = project.with_suffix(".kicad_pcb")
            board.write_bytes(BOARD.encode())
            project.with_suffix(".kicad_sch").write_bytes(SCHEMATIC.encode())
            env = {**os.environ, "KICAD_MCP_WORKSPACE": directory,
                   "KICAD_MCP_CLI": os.environ["KICAD_MCP_TEST_CLI"]}
            command = StdioServerParameters(
                command=sys.executable, args=["-B", "-m", "kicad_agent_mcp.server"], env=env,
            )
            async with stdio_client(command) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    tool_names = [t.name for t in (await session.list_tools()).tools]
                    self.assertIn("stage_project_change", tool_names)
                    self.assertIn("connect_live_editor", tool_names)
                    project_args = {"project_file": project.name}
                    env_info = await self.call(session, "get_kicad_environment", project_args)
                    self.assertTrue(env_info["auto_launch_enabled"])
                    self.assertIn("active_ipc_sockets", env_info)
                    payload = await self.call(session, "inspect_project", project_args)
                    self.assertEqual(payload["pcb"]["footprints"][0]["uuid"], FOOTPRINT)
                    self.assertEqual(payload["schematic"]["symbols"][0]["uuid"], SYMBOL)
                    nets = await self.call(session, "query_schematic_nets", project_args)
                    self.assertEqual(nets["net_count"], 0)
                    change = {"operation": "move_footprint", "uuid": FOOTPRINT,
                              "x_mm": "25.2", "y_mm": "28"}
                    args = {**project_args, "change": change}
                    preview = await self.call(session, "preview_project_change", args)
                    board.write_bytes(BOARD.replace("20 25 0", "21 25 0").encode())
                    stage_args = {**args, "source_revision": preview["source_revision"],
                                  "preview_id": preview["preview_id"]}
                    stale = await session.call_tool("stage_project_change", stage_args)
                    self.assertTrue(stale.is_error)
                    self.assertIn("source revision changed", stale.content[0].text)
                    self.assertEqual(list(root.glob("kicad-candidate-*")), [])
                    board.write_bytes(BOARD.encode())
                    changed_args = {**stage_args, "change": {**change, "x_mm": "26"}}
                    mismatch = await session.call_tool("stage_project_change", changed_args)
                    self.assertTrue(mismatch.is_error)
                    self.assertIn("does not match the preview", mismatch.content[0].text)
                    self.assertEqual(list(root.glob("kicad-candidate-*")), [])
                    staged = await self.call(session, "stage_project_change", stage_args)
                    self.assertEqual(board.read_bytes(), BOARD.encode())
                    updated = Path(staged["candidate_project"]).with_suffix(".kicad_pcb")
                    self.assertIn("(at 25.200000 28.000000 0)", updated.read_text())
                    self.assertEqual([item["check"] for item in staged["checks"]], ["erc", "parity"])
                    for check in staged["checks"]:
                        self.assertIn(check["status"], ("passed", "findings"), check)
                        self.assertTrue(Path(check["report_file"]).is_file(), check)
                    value_change = {"operation": "set_symbol_value", "uuid": SYMBOL, "value": "Updated"}
                    value_args = {**project_args, "change": value_change}
                    value_preview = await self.call(session, "preview_project_change", value_args)
                    new_value = await self.call(session, "stage_project_change", {
                        **value_args, "source_revision": value_preview["source_revision"],
                        "preview_id": value_preview["preview_id"],
                    })
                    reopened = await self.call(session, "inspect_project", {
                        "project_file": new_value["candidate_project"],
                    })
                    self.assertEqual(reopened["schematic"]["symbols"][0]["value"], "Updated")
                    self.assertEqual(project.with_suffix(".kicad_sch").read_bytes(), SCHEMATIC.encode())
                    self.assertIn(new_value["checks"][0]["status"], ("passed", "findings"))
                    await self.exercise_review(session, root)
                    await self.exercise_fabrication(session, root)

    async def exercise_review(self, session, root):
        baseline = write_review_fixture(root / "baseline", "REVIEW_A")
        candidate = write_review_fixture(root / "candidate", "REVIEW_B")
        intent = {"reference": "M2", "pin": "1", "expected_net": "/REVIEW_B"}
        checked = await self.call(session, "review_saved_design", {
            "project_file": str(candidate), "pin_expectations": [
                intent, {"reference": "M2", "pin": "99", "expected_net": "/REVIEW_B"},
            ],
        })
        self.assertEqual(checked["status"], "findings", checked)
        self.assertEqual([item["check"] for item in checked["native_checks"]], ["erc", "parity"])
        parity = checked["native_checks"][1]
        self.assertEqual(parity["status"], "findings", parity)
        self.assertTrue(any(item["type"] == "net_conflict" for item in parity["findings"]), parity)
        self.assertEqual(checked["pin_checks"], [
            {**intent, "actual_nets": ["/REVIEW_B"], "status": "matched"},
            {**intent, "pin": "99", "actual_nets": [], "status": "missing_endpoint"},
        ])
        baseline_check = await self.call(session, "review_saved_design", {
            "project_file": str(baseline), "scope": "schematic", "pin_expectations": [intent],
        })
        self.assertEqual(baseline_check["pin_checks"][0]["status"], "wrong_net")
        compare = await self.call(session, "compare_schematic_connectivity", {
            "baseline_project_file": str(baseline), "candidate_project_file": str(candidate),
        })
        self.assertEqual(compare["total_changes"], 1)
        self.assertEqual(compare["changes"], [{
            "reference": "M2", "pin": "1", "kind": "changed_nets",
            "before_nets": ["/REVIEW_A"], "after_nets": ["/REVIEW_B"],
        }])
        self.assertNotEqual(compare["baseline_revision"], compare["candidate_revision"])

    async def exercise_fabrication(self, session, root):
        bom_project = root / "bom.kicad_pro"
        bom_project.write_text("{}")
        start, end = SCHEMATIC.index("  (symbol (lib_id"), SCHEMATIC.rfind("\n)")
        instance = SCHEMATIC[start:end]
        instances = []
        for index in range(2, 6):
            symbol = instance.replace("M2", f"M{index}").replace(SYMBOL, f"{index:08}-2222-4222-8222-222222222222")
            symbol = symbol.replace(
                '    (instances (project "fixture"',
                '    (property "Mfg" "Acme" (at 50 50 0) (effects (font (size 1 1))))\n'
                '    (property "Part Number" "PIN,01" (at 50 50 0) (effects (font (size 1 1))))\n'
                '    (instances (project "bom"',
            )
            if index == 3:
                symbol = symbol.replace('(property "Value" "Marker"', '(property "Value" "Different"')
            if index == 4:
                symbol = symbol.replace("(dnp no)", "(dnp yes)")
            if index == 5:
                symbol = symbol.replace("(in_bom yes)", "(in_bom no)")
            instances.append(symbol)
        bom_project.with_suffix(".kicad_sch").write_text(
            SCHEMATIC[:start] + "\n".join(instances) + SCHEMATIC[end:], encoding="utf-8",
        )
        bom_args = {"project_file": str(bom_project), "manufacturer_field": "Mfg", "mpn_field": "Part Number"}
        audit = await self.call(session, "audit_bom", {**bom_args, "limit": 1})
        self.assertEqual(audit["component_count"], 2, audit)
        self.assertEqual(audit["next_offset"], 1)
        self.assertEqual(audit["counts_by_type"], {"missing_fields": 2, "part_design_mismatch": 1})
        self.assertEqual(audit["rows"][0]["Reference"], "M2")
        self.assertEqual(audit["rows"][0]["MPN"], "PIN,01")
        later = await self.call(session, "audit_bom", {**bom_args, "offset": 1, "limit": 2})
        self.assertEqual([row["Reference"] for row in later["rows"]], ["M3"])
        self.assertEqual(later["findings"][-1]["references"], ["M2", "M3"])
        self.assertIsNone(later["next_offset"])

        target = write_review_fixture(root / "fabrication", "REVIEW_A")
        board = target.with_suffix(".kicad_pcb")
        multilayer = board.read_text(encoding="utf-8").replace(
            '(0 "F.Cu" signal) (31 "B.Cu" signal)',
            '(0 "F.Cu" signal) (1 "In1.Cu" signal) (2 "In2.Cu" signal) (31 "B.Cu" signal)'
            ' (35 "F.Paste" user) (39 "F.Mask" user)',
        )
        board.write_text(multilayer, encoding="utf-8")
        files = {path.name: path.read_bytes() for path in target.parent.iterdir()}
        args = {"project_file": str(target)}
        review = await self.call(session, "review_saved_design", args)
        stale = await session.call_tool("build_fabrication_package", {**args, "source_revision": "0" * 64})
        self.assertTrue(stale.is_error, stale)
        self.assertEqual(list(target.parent.glob("kicad-fabrication-*")), [])
        output = await self.call(session, "build_fabrication_package", {
            **args, "source_revision": review["source_revision"],
        })
        self.assertEqual(output["status"], "created", output)
        self.assertEqual(output["blocker_count"], 0)
        self.assertEqual(output["component_count"], 1)
        self.assertEqual(output["placement_count"], 1)
        package = Path(output["package"])
        self.assertEqual(hashlib.sha256(package.read_bytes()).hexdigest(), output["package_sha256"])
        with ZipFile(package) as bundle:
            manifest = json.loads(bundle.read("manifest.json"))
            self.assertEqual(manifest["source_revision"], review["source_revision"])
            self.assertEqual(set(manifest["files"]) | {"manifest.json"}, set(bundle.namelist()))
            self.assertEqual(output["artifact_count"], len(manifest["files"]))
            self.assertIn("In1.Cu", manifest["gerber_layers"])
            self.assertIn("In2.Cu", manifest["gerber_layers"])
            self.assertIn("gerbers/fixture-Edge_Cuts.gbr", manifest["files"])
            self.assertIn("drill/fixture-PTH.drl", manifest["files"])
            self.assertIn("drill/fixture-NPTH.drl", manifest["files"])
            self.assertIn(b'"M2"', bundle.read("assembly/bom.csv"))
            self.assertIn(b'"M2"', bundle.read("assembly/placement.csv"))
            for path, properties in manifest["files"].items():
                data = bundle.read(path)
                self.assertEqual(len(data), properties["bytes"], path)
                self.assertEqual(hashlib.sha256(data).hexdigest(), properties["sha256"], path)
        self.assertEqual(files, {name: (target.parent / name).read_bytes() for name in files})

        candidate = root / "candidate" / "fixture.kicad_pro"
        blocked = await self.call(session, "build_fabrication_package", {
            "project_file": str(candidate), "limit": 1,
        })
        self.assertEqual(blocked["status"], "blocked", blocked)
        self.assertEqual(blocked["blockers"][0]["type"], "net_conflict")
        self.assertIsNone(blocked["package"])
        self.assertEqual(list(candidate.parent.glob("kicad-fabrication-*")), [])
        self.assertEqual(list(candidate.parent.glob(".kicad-mcp-fab-*")), [])

    async def call(self, session, name, args):
        result = await session.call_tool(name, args)
        self.assertFalse(result.is_error, result)
        data = result.structured_content
        return data.get("result", data)
