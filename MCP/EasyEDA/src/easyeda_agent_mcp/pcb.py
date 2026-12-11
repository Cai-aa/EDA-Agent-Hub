"""PCB reads share the bound document reader; routing and modification are closed."""
from .models import EdaError
from .session import Sessions


async def inspect_pcb(sessions: Sessions, binding_id: str) -> dict:
    if sessions.target(binding_id).document_kind not in {"epcb2", "pcb", "PCB"}:
        raise EdaError("TARGET_MISMATCH", "Bound document is not a PCB")
    return await sessions.read(binding_id, "inspect_document")
