from .models import EdaError
from .security import bounded_int
from .session import Sessions


async def search_library(sessions: Sessions, binding_id: str, query: str, limit: int = 50) -> dict:
    if not query.strip() or len(query) > 200:
        raise EdaError("INVALID_ARGUMENT", "Library query must contain 1-200 characters")
    return await sessions.read(binding_id, "search_library", {"query": query, "limit": bounded_int(limit)})


async def inspect_device(sessions: Sessions, binding_id: str, device_id: str) -> dict:
    if not device_id or len(device_id) > 512:
        raise EdaError("INVALID_ARGUMENT", "A bounded device ID is required")
    result = await sessions.read(binding_id, "inspect_library_device", {"device_id": device_id})
    # Measured LIB_Device.get differs from search: references are nested under
    # device.association, not top-level symbol/footprint fields.
    device = result.get("device")
    if not isinstance(device, dict) or device.get("uuid") != device_id:
        raise EdaError("TARGET_MISMATCH", "Library readback did not match the searched device identity")
    return result
