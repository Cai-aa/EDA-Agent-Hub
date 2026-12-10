"""Read-only help/search/doc probe; no MCP child, GUI, config or project changes."""
from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from easyeda_agent_mcp.environment import detect_environment
from easyeda_agent_mcp.models import EdaError
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports.native_cli import NativeCLI


def probe(settings: Settings) -> dict:
    report = {"observed_at": datetime.now(timezone.utc).isoformat(),
              "scope": "Passive discovery, help/search/targeted doc and --mcp --help only; no MCP server, GUI or project operation",
              "gateway": "unverified_v2", "native_live": "unverified"}
    try:
        environment = detect_environment(settings)
        report.update(environment)
        if environment["installations"]:
            report["probe"] = NativeCLI(settings).probe()
        else:
            report["probe"] = {"status": "not_installed", "build": "unverified",
                               "help": "unverified", "search": "unverified", "doc": "unverified"}
    except EdaError as exc:
        report.update(status="unverified", error=exc.result()["error"])
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, help="Optional explicit report destination (not user configuration)")
    args = parser.parse_args()
    report = probe(Settings.from_environment())
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
