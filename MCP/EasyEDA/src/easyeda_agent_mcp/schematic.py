from pydantic import ValidationError
from .models import EdaError, PinExpectation
from .session import Sessions


async def query_nets(sessions: Sessions, binding_id: str) -> dict:
    result = await sessions.read(binding_id, "query_schematic_nets")
    if (result.get("source") != "authoritative_netlist" or result.get("api") != "eda.sch_Netlist"
            or result.get("authoritative") is not True):
        raise EdaError("UNSUPPORTED_CAPABILITY", "Only official eda.sch_Netlist is authoritative connectivity")
    endpoints = result.get("endpoints")
    if not isinstance(endpoints, list) or len(endpoints) > sessions.settings.max_records:
        raise EdaError("CHECK_ERROR", "Native netlist endpoint collection is invalid")
    try:
        for endpoint in endpoints:
            PinExpectation.model_validate(endpoint)
    except ValidationError as exc:
        raise EdaError("CHECK_ERROR", "Native netlist endpoint identity is invalid") from exc
    return result


async def inspect_pins(sessions: Sessions, binding_id: str, component_id: str) -> dict:
    if not component_id or len(component_id) > 512:
        raise EdaError("INVALID_ARGUMENT", "A bounded component identity is required")
    return await sessions.read(binding_id, "inspect_pins", {"component_id": component_id})
