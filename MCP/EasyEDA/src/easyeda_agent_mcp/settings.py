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
        return cls(workspace=Path(root).absolute() if root else None, mode=mode,
                   cli=os.getenv("EASYEDA_MCP_CLI"), transport=transport,
                   native_mcp=os.getenv("EASYEDA_MCP_NATIVE_MCP") == "1",
                   cache_root=Path(cache).absolute() if cache else None,
                   artifact_root=Path(artifact).absolute() if artifact else None)

    def require_workspace(self) -> Path:
        if self.workspace is None:
            raise EdaError("WORKSPACE_REQUIRED", "Set EASYEDA_MCP_WORKSPACE explicitly")
        return self.workspace
