"""Closed operation registry: no method names, JS, shell or eval from the client."""
from dataclasses import dataclass
from enum import Enum
from .models import EdaError


class Effect(str, Enum):
    READ = "read"
    BIND = "server_binding"
    ARTIFACT_WRITE = "artifact_write"
    WRITE = "design_write"
    SAVE = "save"
    RELOAD = "reload"
    SOLVE = "solve"


@dataclass(frozen=True)
class Operation:
    name: str
    effect: Effect
    api: str | None = None


OPERATIONS = {name: Operation(name, Effect.READ) for name in (
    "detect_environment", "get_capabilities", "list_sessions", "list_documents", "search_docs",
    "get_api_doc", "inspect_project", "inspect_document", "inspect_pins",
    "inspect_pcb_pad_neighborhood", "inspect_pcb_open_connections", "get_pcb_routing_history",
    "search_library", "inspect_library_device", "check_design", "review_design", "compare_designs")}
OPERATIONS["bind_target"] = Operation("bind_target", Effect.BIND)
OPERATIONS["preview_change"] = Operation("preview_change", Effect.READ)
OPERATIONS["query_schematic_nets"] = Operation("query_schematic_nets", Effect.READ, "eda.sch_Netlist")
OPERATIONS["build_fabrication_package"] = Operation("build_fabrication_package", Effect.ARTIFACT_WRITE, "eda.pcb_ManufactureData")
for name, effect in (("apply_change", Effect.WRITE),
                     ("save", Effect.SAVE), ("save_and_verify", Effect.SAVE),
                     ("reload", Effect.RELOAD), ("submit_routing_job", Effect.SOLVE)):
    OPERATIONS[name] = Operation(name, effect)


def guard(name: str, *, confirm: bool = False, mode: str = "read_only") -> Operation:
    operation = OPERATIONS.get(name)
    if operation is None:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Operation is not in the fixed registry")
    if operation.effect not in {Effect.READ, Effect.BIND, Effect.ARTIFACT_WRITE}:
        if mode != "controlled_write":
            raise EdaError("READ_ONLY_MODE", "Explicit EASYEDA_MCP_MODE=controlled_write is required")
        if name not in {"apply_change", "save_and_verify"}:
            raise EdaError("UNSUPPORTED_CAPABILITY", "No independent save/reload/solve write path is exposed")
        if confirm is not True:
            raise EdaError("CONFIRMATION_REQUIRED", "confirm=true is required; a preview alone is not approval")
    return operation
