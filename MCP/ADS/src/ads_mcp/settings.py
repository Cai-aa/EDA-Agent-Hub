from __future__ import annotations

import os
import json
from dataclasses import dataclass
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_CONFIG = PACKAGE_ROOT / ".runtime" / "bridge_config.json"


def _runtime_config() -> dict[str, object]:
    configured = os.environ.get("ADS_MCP_BRIDGE_CONFIG", "").strip()
    path = Path(configured).expanduser() if configured else RUNTIME_CONFIG
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


@dataclass(frozen=True)
class Settings:
    workspace_root: Path
    install_root: Path | None
    bridge_host: str
    bridge_port: int
    bridge_token: str
    bridge_timeout: float
    max_message_bytes: int
    max_result_points: int
    max_log_lines: int

    @classmethod
    def from_environment(cls) -> "Settings":
        runtime = _runtime_config()
        configured_workspace = os.environ.get("ADS_MCP_WORKSPACE") or runtime.get("workspace_root")
        workspace_root = Path(configured_workspace) if configured_workspace else PACKAGE_ROOT / "workspace"
        configured_install = os.environ.get("ADS_INSTALL_ROOT") or os.environ.get("HPEESOF_DIR")
        configured_token = os.environ.get("ADS_MCP_TOKEN", "").strip()
        return cls(
            workspace_root=workspace_root.expanduser().resolve(),
            install_root=Path(configured_install).expanduser().resolve() if configured_install else None,
            bridge_host=os.environ.get("ADS_MCP_HOST", str(runtime.get("host") or "127.0.0.1")),
            bridge_port=int(os.environ.get("ADS_MCP_PORT", str(runtime.get("port") or "48326"))),
            bridge_token=configured_token or str(runtime.get("token") or "").strip(),
            bridge_timeout=float(os.environ.get("ADS_MCP_TIMEOUT", str(runtime.get("timeout") or "60"))),
            max_message_bytes=int(
                os.environ.get("ADS_MCP_MAX_MESSAGE_BYTES", str(runtime.get("max_message_bytes") or 16 * 1024 * 1024))
            ),
            max_result_points=int(os.environ.get("ADS_MCP_MAX_RESULT_POINTS", "5000")),
            max_log_lines=int(os.environ.get("ADS_MCP_MAX_LOG_LINES", "2000")),
        )

    def ensure_workspace(self) -> Path:
        self.workspace_root.mkdir(parents=True, exist_ok=True)
        return self.workspace_root
