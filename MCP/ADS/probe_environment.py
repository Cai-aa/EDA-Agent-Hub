from __future__ import annotations

import json

from ads_mcp.environment import detect_environment
from ads_mcp.settings import Settings


if __name__ == "__main__":
    print(json.dumps(detect_environment(Settings.from_environment()), ensure_ascii=False, indent=2))

