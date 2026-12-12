"""Internal contracts, not declarations of the vendor's wire protocol."""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class EdaError(RuntimeError):
    def __init__(self, code: str, message: str, *, details: dict[str, Any] | None = None):
        self.code = code
        self.details = details
        super().__init__(message)

    def result(self) -> dict:
        out: dict[str, Any] = {"ok": False, "error": {"code": self.code, "message": str(self)}}
        if isinstance(self.details, dict):
            out.update(self.details)
        return out


class Target(StrictModel):
    project_id: str = Field(min_length=1, max_length=512)
    document_id: str = Field(min_length=1, max_length=512)
    document_kind: str = "unknown"
    session_id: str = Field(min_length=1, max_length=512)
    connection_epoch: str
    transport: Literal["native", "offline", "gateway"]
    local_path: str | None = None


class Capabilities(StrictModel):
    product: str = "unknown"
    build: str = "unverified"
    transport: str = "offline"
    mode: Literal["read_only", "controlled_write"] = "read_only"
    native_netlist: str = "unverified"
    source_async: str = "unverified"
    save_barrier: str = "unverified"
    canvas_barrier: str = "unverified"
    fresh_reload: str = "unverified"
    targeted_write: str = "unsupported"
    gateway: str = "unverified_v2"
    supported_operations: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)


class Endpoint(StrictModel):
    page: str = Field(min_length=1, max_length=512)
    component: str = Field(min_length=1, max_length=512)
    pin: str = Field(min_length=1, max_length=128)
    unit: str = Field(min_length=1, max_length=128)

    def key(self) -> tuple[str, str, str, str]:
        return self.page, self.component, self.pin, self.unit


class PinExpectation(Endpoint):
    # Vendor JLCEDA netlists encode an explicitly unassigned pin as "".
    net: str = Field(min_length=0, max_length=512)


class Evidence(StrictModel):
    source: Literal["offline_records", "authoritative_netlist", "live_api"]
    authoritative: bool = False
    revision: str | None = None
    complete: bool = False
    data: Any = None
    api: str | None = None
