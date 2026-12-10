"""V1 reservation, NOT an enabled persistence implementation.

Future MCP confirm=true authorizes editing the current project (no separate
approval system and no disposable-copy-only restriction), but never bypasses
preview/target/revision bindings or the save -> Barrier -> reload -> fresh readback
checks. V4.1.118+ with complete capability probes is the future native baseline.
"""
from typing import Literal
from pydantic import Field
from .models import StrictModel, Target
from .operations import guard


class ChangePreview(StrictModel):
    preview_id: str
    target: Target
    target_digest: str
    base_revision: str
    operations_hash: str
    expires_at: str


class ApplyRequest(StrictModel):
    preview_id: str
    target_digest: str
    base_revision: str
    confirm: Literal[True]


class PersistenceState(StrictModel):
    execution_status: str = "not_started"
    verification_status: str = "unavailable"
    persistence_status: str = "unavailable"
    engineering_check_status: str = "unavailable"
    stages: list[str] = Field(default_factory=lambda: ["save", "barrier", "reload", "fresh_readback"])


def save_and_verify(*, confirm: bool = False):
    guard("save_and_verify", confirm=confirm)
