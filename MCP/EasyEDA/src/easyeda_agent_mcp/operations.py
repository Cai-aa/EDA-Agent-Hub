"""Closed operation registry: no method names, JS, shell or eval from the client."""
from dataclasses import dataclass
from enum import Enum
from .models import EdaError


class Effect(str, Enum):
    READ = "read"
    BIND = "server_binding"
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
    "get_api_doc", "inspect_project", "inspect_document", "inspect_pins", "search_library",
    "inspect_library_device", "check_design", "review_design", "compare_designs")}
OPERATIONS["bind_target"] = Operation("bind_target", Effect.BIND)
OPERATIONS["query_schematic_nets"] = Operation("query_schematic_nets", Effect.READ, "eda.sch_Netlist")
for name, effect in (("apply_change", Effect.WRITE), ("preview_change", Effect.WRITE),
                     ("save", Effect.SAVE), ("save_and_verify", Effect.SAVE),
                     ("reload", Effect.RELOAD), ("submit_routing_job", Effect.SOLVE)):
    OPERATIONS[name] = Operation(name, effect)


def guard(name: str, *, confirm: bool = False) -> Operation:
    operation = OPERATIONS.get(name)
    if operation is None:
        raise EdaError("UNSUPPORTED_CAPABILITY", "Operation is not in the fixed registry")
    if operation.effect not in {Effect.READ, Effect.BIND}:
        raise EdaError("READ_ONLY_MODE", "Design writes, save, reload and solve are closed in MVP, even with confirm=true")
    return operation
