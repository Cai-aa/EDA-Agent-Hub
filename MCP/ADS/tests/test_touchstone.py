from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ads_mcp.touchstone import read_touchstone_trace


class TouchstoneTests(unittest.TestCase):
    def test_reads_two_port_ri_trace_in_touchstone_order(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "network.s2p"
            path.write_text(
                "# GHz S RI R 50\n"
                "1.0 1 0 2 0 3 0 4 0\n"
                "2.0 5 0 6 0 7 0 8 0\n",
                encoding="utf-8",
            )
            trace = read_touchstone_trace(path, row=2, column=1)
            self.assertEqual(trace["parameter"], "S[2,1]")
            self.assertEqual(trace["total_points"], 2)
            self.assertEqual(trace["values"][0]["frequency_hz"], 1.0e9)
            self.assertEqual(trace["values"][0]["real"], 2.0)
            self.assertEqual(trace["values"][1]["real"], 6.0)

    def test_reads_db_format_and_bounds_points(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "return_loss.s1p"
            path.write_text("# MHz S DB R 75\n100 -20 180\n200 -10 0\n", encoding="utf-8")
            trace = read_touchstone_trace(path, row=1, column=1, max_points=1)
            self.assertEqual(trace["reference_ohms"], 75.0)
            self.assertEqual(trace["total_points"], 2)
            self.assertEqual(trace["returned_points"], 1)
            self.assertTrue(trace["truncated"])
            self.assertAlmostEqual(trace["values"][0]["magnitude"], 0.1)

    def test_rejects_touchstone_v2_syntax(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "network.s2p"
            path.write_text("[Version] 2.0\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "2.x"):
                read_touchstone_trace(path, row=1, column=1)


if __name__ == "__main__":
    unittest.main()
