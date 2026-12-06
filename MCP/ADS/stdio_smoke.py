from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def smoke() -> None:
    root = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="ads-mcp-stdio-") as temporary:
        environment = dict(os.environ)
        environment.update(
            {
                "ADS_MCP_WORKSPACE": str(Path(temporary) / "workspace"),
                "PYTHONPATH": str(root / "src"),
                "PYTHONUTF8": "1",
            }
        )
        parameters = StdioServerParameters(
            command=sys.executable,
            args=["-m", "ads_mcp"],
            cwd=str(root),
            env=environment,
        )
        async with stdio_client(parameters) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                tools = await session.list_tools()
                result = await session.call_tool("ads_detect_environment", {})
                print(f"stdio_ok=true tools={len(tools.tools)}")
                print(result.content[0].text)


if __name__ == "__main__":
    asyncio.run(smoke())
