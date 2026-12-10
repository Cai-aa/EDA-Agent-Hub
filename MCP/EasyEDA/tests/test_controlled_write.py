import asyncio
import copy
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from easyeda_agent_mcp.models import EdaError, Target
from easyeda_agent_mcp.operations import guard
from easyeda_agent_mcp.persistence import (ApplyRequest, ChangeManager, ChangeOperation, _expected_snapshot,
                                         _stable_snapshot, _verify_disk)
from easyeda_agent_mcp.settings import Settings
from easyeda_agent_mcp.transports.native128 import digest


def harness(mode="controlled_write", ttl=300):
    target = Target(project_id="p", document_id="d", session_id="s", transport="native", document_kind="SCH_PAGE",
                    connection_epoch="epoch-1", local_path="unused.eprj3")
    component = {"primitiveId": "c", "designator": "R1", "x": 10, "y": 20, "rotation": 0, "mirror": False,
                 "subPartName": "1", "properties": {"Unique ID": "gge1", "Designator": "R1", "Value": "10k"},
                 "pins": [{"pinId": "c-p1", "pinNumber": "1", "pinName": "1", "x": 0, "y": 20}]}
    raw = {"version": "2.0.0", "projectId": "p", "components": {"gge1": {
        "props": {"Designator": "R1", "Value": "10k"}, "pinInfoMap": {"1": {"number": "1", "net": ""}}}}}
    component_key = ("page.esch2", "d", "COMPONENT", "c")
    value_key = ("page.esch2", "d", "ATTR", "value")
    state = {"snapshot": {"current": {"uuid": "d"}, "identity": {}, "components": [component], "netlist": json.dumps(raw)},
             "atoms": {component_key: {"partId": "1", "x": 10, "y": 20, "rotation": 0, "isMirror": False, "yAxisDirection": "up"},
                       value_key: {"parentId": "c", "key": "Value", "value": "10k", "x": None, "y": None, "yAxisDirection": "up"}},
             "revision": "base", "files": []}
    class Native:
        calls = 0
        fail_write = False
        fail_save = False
        async def write_capabilities(self, target):
            return {"set_component_properties": True, "move_component": True}
        async def mutate(self, target, op, expected, *, expires_at):
            self.calls += 1
            if self.fail_write:
                raise TimeoutError("Execution not interrupted")
            changed = _expected_snapshot(expected, op)
            changed["netlist"] = json.dumps(changed["netlist"])
            state["snapshot"] = changed
            if op["action"] == "move_component":
                state["atoms"][component_key].update(x=op["x"], y=op["y"])
            else:
                state["atoms"][value_key]["value"] = op["properties"]["Value"]
            state["revision"] = "updated"
            return {"primitiveId": "c", "designator": "R1"}
        async def persist(self, target):
            if self.fail_save:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Barrier false")
            return {"saved": True, "persist": {"pendingDocs": [], "pendingManifest": False}, "canvas": {"ok": True}}
    native = Native()
    sessions = SimpleNamespace(settings=Settings(mode=mode), native=native, target=lambda binding: target)
    now = [1.0]
    manager = ChangeManager(sessions, clock=lambda: now[0], ttl=ttl)
    async def capture(binding):
        return copy.deepcopy(state)
    manager._capture = capture
    return manager, state, native, sessions, now


async def plan(manager, action="set_component_properties"):
    operation = (ChangeOperation(action=action, component_id="c", properties={"Value": "12k"})
                 if action == "set_component_properties" else ChangeOperation(action=action, component_id="c", x=30, y=40))
    preview = await manager.preview("binding", operation)
    request = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
    return preview, request


def test_local_saved_path_must_match_measured_project_identity(tmp_path):
    from unittest.mock import AsyncMock
    async def run():
        root = tmp_path / "local.eprj3"
        root.mkdir()
        (root / "project.eprj3").write_text("{}", encoding="utf-8")
        target = Target(project_id="unrelated-project", document_id="d", session_id="s", transport="native",
                        connection_epoch="epoch", local_path=str(root))
        sessions = SimpleNamespace(settings=Settings(workspace=tmp_path), target=lambda _: target, read=AsyncMock())
        manager = ChangeManager(sessions)
        with pytest.raises(EdaError) as exc:
            await manager._capture("binding")
        assert exc.value.code == "UNSUPPORTED_CAPABILITY" and sessions.read.await_count == 0
    asyncio.run(run())


@pytest.mark.parametrize("value", [False, 1, "true", "True", None])
def test_exact_boolean_confirmation(value):
    with pytest.raises(ValidationError):
        ApplyRequest(preview_id="p", target_digest="d", base_revision="r", confirm=value)


@pytest.mark.parametrize("name", ["apply_change", "save_and_verify"])
def test_mode_and_confirmation_guards(name):
    with pytest.raises(EdaError) as exc:
        guard(name, confirm=True)
    assert exc.value.code == "READ_ONLY_MODE"
    with pytest.raises(EdaError) as exc:
        guard(name, mode="controlled_write")
    assert exc.value.code == "CONFIRMATION_REQUIRED"
    guard(name, mode="controlled_write", confirm=True)


@pytest.mark.parametrize("action", ["set_component_properties", "move_component"])
def test_two_phase_success_and_consumption(action):
    async def run():
        m, state, native, _, _ = harness()
        before = copy.deepcopy(state)
        preview, request = await plan(m, action)
        assert state == before and native.calls == 0
        assert preview["operations_hash"] == digest(m.plans[request.preview_id].operation)
        assert preview["target"]["connection_epoch"] == "epoch-1" and preview["source_modified"] is False
        applied = await m.apply("binding", request)
        assert applied["persistence_status"] == "unverified" and native.calls == 1
        verified = await m.save("binding", request)
        assert verified["persistence_status"] == "verified" and verified["engineering_check_status"] == "unavailable"
        assert "fresh_readback" in verified["stages"]
        with pytest.raises(EdaError) as exc:
            await m.apply("binding", request)
        assert exc.value.code == "STALE_PREVIEW" and native.calls == 1
    asyncio.run(run())


def test_read_only_manager_never_mutates():
    async def run():
        m, _, native, _, _ = harness(mode="read_only")
        _, request = await plan(m)
        with pytest.raises(EdaError) as exc:
            await m.apply("binding", request)
        assert exc.value.code == "READ_ONLY_MODE" and native.calls == 0
    asyncio.run(run())


@pytest.mark.parametrize("tamper", ["expired", "digest", "revision", "operation", "epoch", "page", "source"])
def test_prewrite_drift_and_tamper(tamper):
    async def run():
        m, state, native, sessions, now = harness(ttl=10)
        _, request = await plan(m)
        if tamper == "expired": now[0] = 12
        if tamper == "digest": request = request.model_copy(update={"target_digest": "wrong"})
        if tamper == "revision": request = request.model_copy(update={"base_revision": "wrong"})
        if tamper == "operation": m.plans[request.preview_id].operation["properties"] = {"Value": "changed"}
        if tamper in {"epoch", "page"}:
            target = sessions.target("binding")
            sessions.target = lambda _: target.model_copy(update={"connection_epoch": "epoch-2"} if tamper == "epoch" else {"document_id": "other-page"})
        if tamper == "source": state["revision"] = "external-change"
        with pytest.raises(EdaError) as exc:
            await m.apply("binding", request)
        assert exc.value.code in {"STALE_PREVIEW", "TARGET_MISMATCH", "SOURCE_CHANGED"} and native.calls == 0
    asyncio.run(run())


def test_preview_expiring_during_preflight_never_writes():
    async def run():
        m, state, native, _, now = harness(ttl=10)
        _, req = await plan(m)
        async def slow_capture(_):
            now[0] = 12
            return copy.deepcopy(state)
        m._capture = slow_capture
        with pytest.raises(EdaError) as exc:
            await m.apply("binding", req)
        assert exc.value.code == "STALE_PREVIEW" and native.calls == 0
    asyncio.run(run())


def test_timeout_fences_without_retry():
    async def run():
        m, _, native, _, _ = harness()
        _, request = await plan(m)
        native.fail_write = True
        for _ in range(2):
            with pytest.raises(EdaError) as exc:
                await m.apply("binding", request)
            assert exc.value.code == "OUTCOME_UNKNOWN"
        assert native.calls == 1
        with pytest.raises(EdaError):
            await plan(m)
    asyncio.run(run())


def test_unknown_outcome_blocks_other_documents_and_save_without_retry():
    async def run():
        m, _, native, sessions, _ = harness()
        _, req = await plan(m)
        native.fail_write = True
        with pytest.raises(EdaError):
            await m.apply("first", req)
        old_target = sessions.target("first")
        sessions.target = lambda _: old_target.model_copy(update={"document_id": "different-document"})
        for action in (m.apply, m.save):
            with pytest.raises(EdaError) as exc:
                await action("other", req)
            assert exc.value.code == "OUTCOME_UNKNOWN"
        assert native.calls == 1
    asyncio.run(run())


def test_queued_other_document_write_is_fenced_after_timeout():
    async def run():
        m, _, native, sessions, _ = harness()
        _, request = await plan(m)
        first_target = sessions.target("first")
        other_target = first_target.model_copy(update={"document_id": "other"})
        other = copy.deepcopy(m.plans[request.preview_id])
        other.preview = other.preview.model_copy(update={"preview_id": "other-preview", "target": other_target,
                                                          "target_digest": digest(other_target.model_dump())})
        m.plans[other.preview.preview_id] = other
        second = request.model_copy(update={"preview_id": other.preview.preview_id, "target_digest": other.preview.target_digest})
        sessions.target = lambda binding: first_target if binding == "first" else other_target
        async def timeout(*_, **__):
            native.calls += 1
            await asyncio.sleep(0.01)
            raise TimeoutError("May still execute")
        native.mutate = timeout
        values = await asyncio.gather(m.apply("first", request), m.apply("second", second), return_exceptions=True)
        assert all(isinstance(v, EdaError) and v.code == "OUTCOME_UNKNOWN" for v in values)
        assert native.calls == 1  # second request was queued but never sent
    asyncio.run(run())


@pytest.mark.parametrize("failure", ["barrier", "fresh_readback", "unplanned_atom"])
def test_persistence_failure_fences(failure):
    async def run():
        m, state, native, _, _ = harness()
        _, request = await plan(m)
        await m.apply("binding", request)
        if failure == "barrier": native.fail_save = True
        if failure == "fresh_readback": state["snapshot"]["components"][0]["x"] += 1
        if failure == "unplanned_atom": state["atoms"][("other.epcb2", "pcb", "PAD", "unknown")] = {"net": "wrong"}
        with pytest.raises(EdaError) as exc:
            await m.save("binding", request)
        assert exc.value.code == "PERSISTENCE_UNVERIFIED"
        with pytest.raises(EdaError):
            await m.apply("binding", request)
        assert native.calls == 1
    asyncio.run(run())


@pytest.mark.parametrize("action", ["set_component_properties", "move_component"])
def test_save_and_barrier_success_cannot_mask_unchanged_disk_target(action):
    async def run():
        m, state, _, _, _ = harness()
        _, req = await plan(m, action)
        disk_before = copy.deepcopy(state["atoms"])
        await m.apply("binding", req)
        # Source cache claims success and both barriers report success, but the
        # actual fresh disk target never changed: persistence must not pass.
        state["atoms"] = disk_before
        with pytest.raises(EdaError) as exc:
            await m.save("binding", req)
        assert exc.value.code == "PERSISTENCE_UNVERIFIED"
    asyncio.run(run())


def test_single_document_serializes_alias_bindings():
    async def run():
        m, _, native, _, _ = harness()
        _, a = await plan(m)
        _, b = await plan(m)
        outcomes = await asyncio.gather(m.apply("alias-one", a), m.apply("alias-two", b), return_exceptions=True)
        assert native.calls == 1
        assert sum(isinstance(v, dict) and v.get("execution_status") == "executed" for v in outcomes) == 1
        assert any(isinstance(v, EdaError) and v.code == "PERSISTENCE_UNVERIFIED" for v in outcomes)
    asyncio.run(run())


@pytest.mark.parametrize("action", ["place_component", "connect_pins"])
def test_unverified_actions_explicitly_unsupported(action):
    async def run():
        m, _, native, _, _ = harness()
        with pytest.raises(EdaError) as exc:
            await m.preview("binding", ChangeOperation(action=action, component_id="c"))
        assert exc.value.code == "UNSUPPORTED_CAPABILITY" and native.calls == 0
    asyncio.run(run())


@pytest.mark.parametrize("properties", [{"Symbol": "wrong"}, {"Unique ID": "wrong"}, {"@Update Time": "wrong"}, {"__proto__": "wrong"}, {}])
def test_reserved_or_empty_properties_rejected(properties):
    async def run():
        m, _, native, _, _ = harness()
        with pytest.raises(EdaError) as exc:
            await m.preview("binding", ChangeOperation(action="set_component_properties", component_id="c", properties=properties))
        assert exc.value.code == "INVALID_ARGUMENT" and native.calls == 0
    asyncio.run(run())


def test_connected_component_move_not_silently_rerouted():
    async def run():
        m, state, native, _, _ = harness()
        netlist = json.loads(state["snapshot"]["netlist"])
        netlist["components"]["gge1"]["pinInfoMap"]["1"]["net"] = "CONNECTED"
        state["snapshot"]["netlist"] = json.dumps(netlist)
        with pytest.raises(EdaError) as exc:
            await plan(m, "move_component")
        assert exc.value.code == "UNSUPPORTED_CAPABILITY" and native.calls == 0
    asyncio.run(run())


def test_property_preview_requires_actual_netlist_component_association():
    async def run():
        m, state, native, _, _ = harness()
        raw = json.loads(state["snapshot"]["netlist"])
        raw["components"] = {}
        state["snapshot"]["netlist"] = json.dumps(raw)
        with pytest.raises(EdaError) as exc:
            await plan(m)
        assert exc.value.code == "UNSUPPORTED_CAPABILITY" and native.calls == 0
    asyncio.run(run())


@pytest.mark.parametrize("case", ["multipart_marker", "shared_identity", "missing_real_pins"])
def test_uncertified_group_or_pin_coverage_does_not_enable_move(case):
    async def run():
        m, state, native, _, _ = harness()
        c = state["snapshot"]["components"][0]
        if case == "multipart_marker": c["properties"]["Multi-Part Group"] = ""
        if case == "shared_identity":
            duplicate = copy.deepcopy(c)
            duplicate["primitiveId"] = "other-unit"
            state["snapshot"]["components"].append(duplicate)
        if case == "missing_real_pins": c["pins"] = []
        with pytest.raises(EdaError) as exc:
            await plan(m, "move_component")
        assert exc.value.code == "UNSUPPORTED_CAPABILITY" and native.calls == 0
    asyncio.run(run())


def test_full_atom_verify_allows_only_planned_materialization():
    async def run():
        m, _, _, _, _ = harness()
        _, req = await plan(m)
        p = m.plans[req.preview_id]
        key = ("page.esch2", "d", "ATTR", "value")
        old = {"parentId": "c", "key": "Value", "value": None, "x": None, "y": None, "yAxisDirection": "up"}
        before = {**p.baseline["atoms"], key: old}
        _verify_disk(before, {**before, key: {**old, "value": "12k"}}, p)
        with pytest.raises(EdaError):
            _verify_disk(before, {**before, key: {**old, "value": "12k", "x": 123}}, p)
        with pytest.raises(EdaError):
            _verify_disk(before, {**before, key: {**old, "parentId": "other", "value": "12k"}}, p)
    asyncio.run(run())
