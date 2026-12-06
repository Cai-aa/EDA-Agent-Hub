from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from ads_mcp.security import validate_ads_name, validate_dataset_name, validate_job_id, within


class SecurityTests(unittest.TestCase):
    def test_relative_path_is_resolved_under_workspace(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.assertEqual(within("case/input.ckt", root), (root / "case" / "input.ckt").resolve())

    def test_parent_escape_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(ValueError, "outside"):
                within("../escape.ckt", temporary)

    def test_dataset_name_is_restricted(self) -> None:
        self.assertEqual(validate_dataset_name("filter_SP1"), "filter_SP1")
        with self.assertRaises(ValueError):
            validate_dataset_name("bad name; --flag")

    def test_job_id_is_restricted(self) -> None:
        value = "a" * 32
        self.assertEqual(validate_job_id(value), value)
        with self.assertRaises(ValueError):
            validate_job_id("../job")

    def test_ads_identifiers_are_restricted(self) -> None:
        self.assertEqual(validate_ads_name("My_Filter-1", field="cell"), "My_Filter-1")
        with self.assertRaises(ValueError):
            validate_ads_name("bad:name", field="cell")


if __name__ == "__main__":
    unittest.main()
