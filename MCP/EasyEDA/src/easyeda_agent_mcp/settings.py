from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from .models import EdaError


@dataclass(frozen=True)
class Settings:
    workspace: Path | None = None
    cli: str | None = None
    transport: str = "auto"
    native_mcp: bool = False
    mode: str = "read_only"
    timeout: float = 15.0
    max_result_bytes: int = 512_000
    max_line_bytes: int = 256_000
    max_file_bytes: int = 16_000_000
    max_total_bytes: int = 64_000_000
    max_records: int = 100_000
    max_files: int = 500
    max_depth: int = 32
    cache_root: Path | None = None
    artifact_root: Path | None = None
    gateway_url: str | None = None
    gateway_token: str | None = None
    gateway_port: int | None = None
    gateway_spawn: bool = False
    gateway_node: str | None = None
    gateway_bridge_script: Path | None = None

    @classmethod
    def from_environment(cls) -> Settings:
        mode = os.getenv("EASYEDA_MCP_MODE", "read_only")
        if mode not in {"read_only", "controlled_write"}:
            raise EdaError("READ_ONLY_MODE", "Only read_only and explicitly configured controlled_write are supported")
        transport = os.getenv("EASYEDA_MCP_TRANSPORT", "auto")
        if transport not in {"auto", "native", "offline", "gateway"}:
            raise EdaError("INVALID_ARGUMENT", "Unknown transport")
        root = os.getenv("EASYEDA_MCP_WORKSPACE")
        cache = os.getenv("EASYEDA_MCP_CACHE")
        artifact = os.getenv("EASYEDA_MCP_ARTIFACT_ROOT")
        gateway_url = os.getenv("EASYEDA_MCP_GATEWAY_URL") or None
        gateway_token = os.getenv("EASYEDA_MCP_GATEWAY_TOKEN") or None
        raw_port = os.getenv("EASYEDA_MCP_GATEWAY_PORT")
        gateway_port: int | None = None
        if raw_port:
            try:
                gateway_port = int(raw_port)
            except ValueError as exc:
                raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_PORT must be an integer in 49620-49629") from exc
            if not (49620 <= gateway_port <= 49629):
                raise EdaError("INVALID_ARGUMENT", "EASYEDA_MCP_GATEWAY_PORT must be in 49620-49629")
        gateway_spawn = os.getenv("EASYEDA_MCP_GATEWAY_SPAWN") == "1"
        gateway_node = os.getenv("EASYEDA_MCP_GATEWAY_NODE") or None
        raw_bridge_script = os.getenv("EASYEDA_MCP_GATEWAY_BRIDGE_SCRIPT")
        gateway_bridge_script = Path(raw_bridge_script) if raw_bridge_script else None
        return cls(workspace=Path(root).absolute() if root else None, mode=mode,
                   cli=os.getenv("EASYEDA_MCP_CLI"), transport=transport,
                   native_mcp=os.getenv("EASYEDA_MCP_NATIVE_MCP") == "1",
                   cache_root=Path(cache).absolute() if cache else None,
                   artifact_root=Path(artifact).absolute() if artifact else None,
                   gateway_url=gateway_url, gateway_token=gateway_token,
                   gateway_port=gateway_port, gateway_spawn=gateway_spawn,
                   gateway_node=gateway_node, gateway_bridge_script=gateway_bridge_script)

    def require_workspace(self) -> Path:
        if self.workspace is None:
            raise EdaError("WORKSPACE_REQUIRED", "Set EASYEDA_MCP_WORKSPACE explicitly")
        return self.workspace
