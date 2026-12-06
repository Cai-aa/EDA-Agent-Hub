from __future__ import annotations

import unittest
from unittest.mock import patch

from ads_addon.ads_mcp_addon import dds_ops


class DdsOpsTests(unittest.TestCase):
    def test_info_treats_no_open_dds_session_as_empty(self) -> None:
        with patch.object(dds_ops, "_exec", return_value=None):
            result = dds_ops.info({})
        self.assertEqual(result, {"count": 0, "files": []})


if __name__ == "__main__":
    unittest.main()
