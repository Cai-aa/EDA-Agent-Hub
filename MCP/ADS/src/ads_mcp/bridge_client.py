from __future__ import annotations

from typing import Any

from .bridge_protocol import request
from .settings import Settings


class ADSBridgeClient:
    def __init__(self, settings: Settings):
        self.settings = settings

    def call(self, method: str, params: dict[str, Any] | None = None, timeout: float | None = None) -> dict[str, Any]:
        return request(
            self.settings.bridge_host,
            self.settings.bridge_port,
            method,
            params,
            token=self.settings.bridge_token,
            timeout=timeout or self.settings.bridge_timeout,
            max_bytes=self.settings.max_message_bytes,
        )

    def ping(self) -> dict[str, Any]:
        return self.call("ping", timeout=min(self.settings.bridge_timeout, 10.0))

