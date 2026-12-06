from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def _call(session: ClientSession, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    result = await session.call_tool(name, arguments or {})
    if result.is_error:
        message = result.content[0].text if result.content else f"{name} failed"
        raise RuntimeError(message)
    if not result.content or result.content[0].type != "text":
        raise RuntimeError(f"{name} returned no text result")
    value = json.loads(result.content[0].text)
    if not isinstance(value, dict):
        raise RuntimeError(f"{name} returned a non-object result")
    return value


async def smoke() -> None:
    root = Path(__file__).resolve().parent
    environment = dict(os.environ)
    environment.update({"PYTHONPATH": str(root / "src"), "PYTHONUTF8": "1"})
    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ads_mcp"],
        cwd=str(root),
        env=environment,
    )
    async with stdio_client(parameters) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            environment_info = await _call(session, "ads_detect_environment")
            ping = await _call(session, "ads_bridge_ping")
            session_info = await _call(session, "ads_bridge_session_info")
            workspace = await _call(session, "ads_bridge_workspace_info")
            writable = workspace.get("writable_libraries") or []
            library_name = os.environ.get("ADS_MCP_SMOKE_LIBRARY") or (writable[0] if writable else "")
            cells = await _call(session, "ads_bridge_list_cells", {"library_name": library_name}) if library_name else None
            summary = {
                "mcp_token_configured": environment_info.get("bridge", {}).get("token_configured"),
                "ads_processes": environment_info.get("running_ads_processes"),
                "ping": ping,
                "session": session_info,
                "workspace": workspace,
                "cells": cells,
            }
            print(json.dumps(summary, ensure_ascii=False, indent=2))
            if not summary["mcp_token_configured"]:
                raise SystemExit("MCP bridge token is not configured")
            if not ping.get("token_configured") or not ping.get("workspace_open"):
                raise SystemExit("Authenticated ADS bridge or workspace is not ready")
            print("live_bridge_smoke_ok=true")


if __name__ == "__main__":
    asyncio.run(smoke())
