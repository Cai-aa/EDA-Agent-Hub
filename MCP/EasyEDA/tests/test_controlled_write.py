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


def extended_harness(mode="controlled_write", ttl=300, *, import_new_lib=True,
                     pin_net_a="", pin_net_b="", pin_net_c="MCP_TEST"):
    target = Target(project_id="p", document_id="d", session_id="s", transport="native", document_kind="SCH_PAGE",
                    connection_epoch="epoch-1", local_path="unused.eprj3")
    comp1 = {"primitiveId": "c1", "designator": "R1", "x": 100, "y": 100, "rotation": 0, "mirror": False,
             "subPartName": "RES.1", "properties": {"Unique ID": "gge1", "Designator": "R1", "Value": "10k"},
             "pins": [{"pinId": "c1-p1", "pinNumber": "1", "pinName": "1", "x": 80, "y": 100},
                      {"pinId": "c1-p2", "pinNumber": "2", "pinName": "2", "x": 120, "y": 100}]}
    comp2 = {"primitiveId": "c2", "designator": "R2", "x": 200, "y": 100, "rotation": 0, "mirror": False,
             "subPartName": "RES.1", "properties": {"Unique ID": "gge2", "Designator": "R2", "Value": "10k"},
             "pins": [{"pinId": "c2-p1", "pinNumber": "1", "pinName": "1", "x": 180, "y": 100},
                      {"pinId": "c2-p2", "pinNumber": "2", "pinName": "2", "x": 220, "y": 100}]}
    raw = {"version": "2.0.0", "projectId": "p", "components": {
        "gge1": {"props": {"Designator": "R1", "Value": "10k"},
                 "pinInfoMap": {"1": {"number": "1", "net": pin_net_c}, "2": {"number": "2", "net": pin_net_a}}},
        "gge2": {"props": {"Designator": "R2", "Value": "10k"},
                 "pinInfoMap": {"1": {"number": "1", "net": pin_net_b}, "2": {"number": "2", "net": ""}}},
    }}
    atoms = {
        ("page.esch2", "d", "DOCHEAD", "d"): {"docType": "SCH_PAGE", "uuid": "d"},
        ("page.esch2", "sym_old", "DOCHEAD", "sym_old"): {"docType": "SYMBOL", "uuid": "sym_old"},
        ("page.esch2", "sym_old", "META", "META"): {"title": "RES", "source": "src_sym_old|lib1"},
        ("page.esch2", "dev_old", "DOCHEAD", "dev_old"): {"docType": "DEVICE", "uuid": "dev_old"},
        ("page.esch2", "dev_old", "META", "META"): {"title": "RES", "source": "src_dev_old|lib1",
                                                    "attributes": {"Symbol": "sym_old"}},
        ("page.esch2", "d", "COMPONENT", "c1"): {"partId": "RES.1", "x": 100, "y": 100, "rotation": 0, "isMirror": False, "yAxisDirection": "up"},
        ("page.esch2", "d", "COMPONENT", "c2"): {"partId": "RES.1", "x": 200, "y": 100, "rotation": 0, "isMirror": False, "yAxisDirection": "up"},
    }
    state = {"snapshot": {"current": {"uuid": "d"}, "identity": {}, "components": [comp1, comp2], "netlist": json.dumps(raw)},
             "atoms": atoms, "revision": "base", "live_revision": "live-base", "files": []}
    lib_device = {
        "uuid": "dev-uuid-1", "libraryUuid": "lib-uuid-1", "name": "CAP_0402",
        "association": {
            "symbol": {"type": 2, "uuid": "sym-uuid-1", "libraryUuid": "lib-uuid-1"},
            "footprint": {"uuid": "fp-uuid-1", "libraryUuid": "lib-uuid-1"},
        },
        "subPartNames": ["CAP_0402.1"],
    }
    lib_geometry = {
        "uuid": "sym-uuid-1",
        "pins": [
            {"pinId": "e1", "pinNumber": "1", "pinName": "1", "x": -20, "y": 10, "side": "left"},
            {"pinId": "e2", "pinNumber": "2", "pinName": "2", "x": 20, "y": 10, "side": "right"},
        ],
    }
    pin_geoms = {
        "c1": [{"pinId": "c1-p1", "pinNumber": "1", "pinName": "1", "x": 80, "y": 100, "side": "left"},
               {"pinId": "c1-p2", "pinNumber": "2", "pinName": "2", "x": 120, "y": 100, "side": "right"}],
        "c2": [{"pinId": "c2-p1", "pinNumber": "1", "pinName": "1", "x": 180, "y": 100, "side": "left"},
               {"pinId": "c2-p2", "pinNumber": "2", "pinName": "2", "x": 220, "y": 100, "side": "right"}],
    }

    class Native:
        calls = 0
        fail_write = False
        fail_save = False
        caps = {"set_component_properties": True, "move_component": True, "place_component": True, "connect_pins": True}
        wire_seq = 0
        async def write_capabilities(self, target):
            return dict(self.caps)
        async def mutate(self, target, op, expected, *, expires_at):
            self.calls += 1
            if self.fail_write:
                raise TimeoutError("Execution not interrupted")
            if op["action"] == "place_component":
                new_id = "c_new"
                des = op.get("designator") or "C1"
                rot, mir = op.get("rotation", 0), op.get("mirror", False)
                from easyeda_agent_mcp.transports.native128 import transform_pin
                new_pins = []
                for p in lib_geometry["pins"]:
                    px, py = transform_pin(p["x"], p["y"], op["x"], op["y"], rot, mir)
                    new_pins.append({"pinId": f"{new_id}-{p['pinId']}", "pinNumber": p["pinNumber"],
                                     "pinName": p["pinName"], "x": px, "y": py})
                local_sym = "sym_new" if import_new_lib else "sym_old"
                local_dev = "dev_new" if import_new_lib else "dev_old"
                local_fp = "fp_new" if import_new_lib else None
                props = {"Unique ID": "gge3", "Designator": des, "Symbol": local_sym, "Device": local_dev,
                         **({"Footprint": local_fp} if local_fp else {"Footprint": "fp_existing"}),
                         **(op.get("properties") or {})}
                state["snapshot"]["components"].append({
                    "primitiveId": new_id, "designator": des, "x": op["x"], "y": op["y"],
                    "rotation": rot, "mirror": mir, "subPartName": "CAP_0402.1",
                    "properties": props, "pins": new_pins,
                })
                nl = json.loads(state["snapshot"]["netlist"])
                nl["components"]["gge3"] = {
                    "props": {"Designator": des, **(op.get("properties") or {})},
                    "pinInfoMap": {p["pinNumber"]: {"number": p["pinNumber"], "net": ""} for p in new_pins},
                }
                state["snapshot"]["netlist"] = json.dumps(nl)
                if import_new_lib:
                    state["atoms"][("page.esch2", local_sym, "DOCHEAD", local_sym)] = {"docType": "SYMBOL", "uuid": local_sym}
                    state["atoms"][("page.esch2", local_sym, "META", "META")] = {"title": "CAP_0402", "source": "sym-uuid-1|lib-uuid-1"}
                    state["atoms"][("page.esch2", local_sym, "PIN", "e1")] = {"x": -20, "y": 10}
                    state["atoms"][("page.esch2", local_sym, "PIN", "e2")] = {"x": 20, "y": 10}
                    state["atoms"][("page.esch2", local_fp, "DOCHEAD", local_fp)] = {"docType": "FOOTPRINT", "uuid": local_fp}
                    state["atoms"][("page.esch2", local_fp, "META", "META")] = {"title": "C0402", "source": "fp-uuid-1|lib-uuid-1"}
                    state["atoms"][("page.esch2", local_fp, "PAD", "p1")] = {"num": "1"}
                    state["atoms"][("page.esch2", local_dev, "DOCHEAD", local_dev)] = {"docType": "DEVICE", "uuid": local_dev}
                    state["atoms"][("page.esch2", local_dev, "META", "META")] = {
                        "title": "CAP_0402", "source": "dev-uuid-1|lib-uuid-1",
                        "attributes": {"Symbol": local_sym, "Footprint": local_fp},
                    }
                state["atoms"][("page.esch2", "d", "COMPONENT", new_id)] = {
                    "partId": "CAP_0402.1", "x": op["x"], "y": op["y"],
                    "rotation": rot, "isMirror": mir, "yAxisDirection": "up",
                }
                for idx, (k, v) in enumerate([("Designator", des), ("Unique ID", "gge3"), ("Symbol", local_sym),
                                              ("Device", local_dev), *list((op.get("properties") or {}).items())]):
                    state["atoms"][("page.esch2", "d", "ATTR", f"a_new_{idx}")] = {
                        "parentId": new_id, "key": k, "value": v, "yAxisDirection": "up",
                    }
                state["revision"] = "placed"
                return {"primitiveId": new_id, "designator": des}
            if op["action"] == "connect_pins":
                created = []
                nl = json.loads(state["snapshot"]["netlist"])
                assigned_net = None
                for wire in op["wires"]:
                    self.wire_seq += 1
                    wid = f"w_{self.wire_seq}"
                    wnet = (wire.get("net") or "").upper()
                    assigned_net = wnet or assigned_net or "$1N1"
                    created.append({"primitiveId": wid, "net": wnet})
                    state["atoms"][("page.esch2", "d", "WIRE", wid)] = {"groupId": "", "locked": False}
                    pts = wire["line"]
                    for seg_i, (a, b) in enumerate(zip(pts, pts[1:])):
                        state["atoms"][("page.esch2", "d", "LINE", f"{wid}_l{seg_i}")] = {
                            "lineGroup": wid, "startX": a[0], "startY": a[1], "endX": b[0], "endY": b[1], "yAxisDirection": "up",
                        }
                    if wnet:
                        state["atoms"][("page.esch2", "d", "ATTR", f"{wid}_net")] = {
                            "parentId": wid, "key": "NET", "value": wnet, "yAxisDirection": "up",
                        }
                # Update netlist for any pin touched by wire endpoints.
                touched = {(pt[0], pt[1]) for w in op["wires"] for pt in (w["line"][0], w["line"][-1])}
                for comp in state["snapshot"]["components"]:
                    uid = comp["properties"]["Unique ID"]
                    for pin in comp["pins"]:
                        if (pin["x"], pin["y"]) in touched:
                            nl["components"][uid]["pinInfoMap"][pin["pinNumber"]]["net"] = assigned_net
                state["snapshot"]["netlist"] = json.dumps(nl)
                state["revision"] = "connected"
                return {"wires": created}
            raise AssertionError(f"Unexpected action {op}")
        async def persist(self, target):
            if self.fail_save:
                raise EdaError("PERSISTENCE_UNVERIFIED", "Barrier false")
            return {"saved": True, "persist": {"pendingDocs": [], "pendingManifest": False}, "canvas": {"ok": True}}

    native = Native()
    async def read(binding, operation, params=None):
        params = params or {}
        if operation == "inspect_library_device":
            if params.get("device_id") != lib_device["uuid"] or params.get("library_id") != lib_device["libraryUuid"]:
                raise EdaError("TARGET_MISMATCH", "Library device not found in session search")
            return {"device": copy.deepcopy(lib_device), "geometry": copy.deepcopy(lib_geometry),
                    "revision": state["live_revision"]}
        if operation == "inspect_pins":
            cid = params["component_id"]
            if cid not in pin_geoms:
                raise EdaError("TARGET_MISMATCH", "Unknown component")
            return {"pins": copy.deepcopy(pin_geoms[cid]), "revision": state["live_revision"]}
        raise AssertionError(f"Unexpected read {operation}")

    sessions = SimpleNamespace(settings=Settings(mode=mode), native=native, target=lambda binding: target, read=read)
    now = [1.0]
    manager = ChangeManager(sessions, clock=lambda: now[0], ttl=ttl)
    async def capture(binding):
        return copy.deepcopy(state)
    manager._capture = capture
    return manager, state, native, lib_device, lib_geometry, pin_geoms, now


@pytest.mark.parametrize("import_new_lib,rotation,mirror", [(True, 90, False), (True, 270, True), (False, 0, False)])
def test_place_component_full_lifecycle_and_library_imports(import_new_lib, rotation, mirror):
    async def run():
        m, state, native, _, _, _, _ = extended_harness(import_new_lib=import_new_lib)
        before = copy.deepcopy(state)
        op = ChangeOperation(action="place_component", library_uuid="lib-uuid-1", device_uuid="dev-uuid-1",
                             x=350, y=220, rotation=rotation, mirror=mirror, designator="C9", properties={"Value": "100nF"})
        preview = await m.preview("b", op)
        assert state == before and native.calls == 0 and preview["source_modified"] is False
        assert len(preview["expected_difference"]["expected_pins"]) == 2
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        applied = await m.apply("b", req)
        assert applied["execution_status"] == "executed" and applied["persistence_status"] == "unverified"
        saved = await m.save("b", req)
        assert saved["persistence_status"] == "verified"
        assert saved["placed_component"]["designator"] == "C9"
        if import_new_lib:
            assert set(saved["placed_component"]["imported_library_scopes"]) == {"dev_new", "sym_new", "fp_new"}
        else:
            assert saved["placed_component"]["imported_library_scopes"] == []
        with pytest.raises(EdaError) as exc:
            await m.apply("b", req)
        assert exc.value.code == "STALE_PREVIEW"
    asyncio.run(run())


@pytest.mark.parametrize("bad_case", [
    "unknown_device", "wrong_library", "multipart", "non_electrical", "empty_pins",
    "duplicate_designator", "invalid_designator", "pin_collision", "reserved_prop",
])
def test_place_component_rejections(bad_case):
    async def run():
        m, state, native, lib_dev, lib_geom, _, _ = extended_harness()
        kwargs = dict(action="place_component", library_uuid="lib-uuid-1", device_uuid="dev-uuid-1", x=350, y=220)
        expected_code = "UNSUPPORTED_CAPABILITY"
        if bad_case == "unknown_device":
            kwargs["device_uuid"] = "fake-dev"
            expected_code = "TARGET_MISMATCH"
        elif bad_case == "wrong_library":
            kwargs["library_uuid"] = "wrong-lib"
            expected_code = "TARGET_MISMATCH"
        elif bad_case == "multipart":
            lib_dev["subPartNames"] = ["U1.A", "U1.B"]
        elif bad_case == "non_electrical":
            lib_dev["association"]["symbol"]["type"] = 18  # NET_FLAG
        elif bad_case == "empty_pins":
            lib_geom["pins"] = []
        elif bad_case == "duplicate_designator":
            kwargs["designator"] = "R1"
            expected_code = "TARGET_MISMATCH"
        elif bad_case == "invalid_designator":
            kwargs["designator"] = "R?"
            expected_code = "INVALID_ARGUMENT"
        elif bad_case == "pin_collision":
            # Pin 1 of CAP_0402 is at (-20, 10) -> placing at (100, 90) lands Pin 1 directly on c1-p1 (80, 100)
            kwargs["x"], kwargs["y"] = 100, 90
        elif bad_case == "reserved_prop":
            kwargs["properties"] = {"Unique ID": "gge99"}
            expected_code = "INVALID_ARGUMENT"
        with pytest.raises(EdaError) as exc:
            await m.preview("b", ChangeOperation(**kwargs))
        assert exc.value.code == expected_code and native.calls == 0
    asyncio.run(run())


@pytest.mark.parametrize("tamper", ["unchanged_disk", "rogue_lib_scope", "tampered_existing_comp", "unrelated_pcb_file", "shorted_placed_pin"])
def test_place_component_persistence_verification_catches_tamper(tamper):
    async def run():
        m, state, _, _, _, _, _ = extended_harness(import_new_lib=True)
        disk_before = copy.deepcopy(state["atoms"])
        op = ChangeOperation(action="place_component", library_uuid="lib-uuid-1", device_uuid="dev-uuid-1",
                             x=350, y=220, designator="C9", properties={"Value": "100nF"})
        preview = await m.preview("b", op)
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        await m.apply("b", req)
        if tamper == "unchanged_disk":
            state["atoms"] = disk_before
        elif tamper == "rogue_lib_scope":
            state["atoms"][("page.esch2", "rogue_sym", "DOCHEAD", "rogue_sym")] = {"docType": "SYMBOL", "uuid": "rogue_sym"}
        elif tamper == "tampered_existing_comp":
            state["atoms"][("page.esch2", "d", "COMPONENT", "c1")]["x"] = 999
        elif tamper == "unrelated_pcb_file":
            state["atoms"][("pcb/PCB1.epcb2", "pcb", "PAD", "p9")] = {"x": 1}
        elif tamper == "shorted_placed_pin":
            nl = json.loads(state["snapshot"]["netlist"])
            nl["components"]["gge3"]["pinInfoMap"]["1"]["net"] = "MCP_TEST"
            state["snapshot"]["netlist"] = json.dumps(nl)
        with pytest.raises(EdaError) as exc:
            await m.save("b", req)
        assert exc.value.code == "PERSISTENCE_UNVERIFIED"
    asyncio.run(run())


def test_place_component_timeout_fences_outcome_unknown():
    async def run():
        m, _, native, _, _, _, _ = extended_harness()
        op = ChangeOperation(action="place_component", library_uuid="lib-uuid-1", device_uuid="dev-uuid-1", x=350, y=220)
        preview = await m.preview("b", op)
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        native.fail_write = True
        with pytest.raises(EdaError) as exc:
            await m.apply("b", req)
        assert exc.value.code == "OUTCOME_UNKNOWN" and native.calls == 1
        with pytest.raises(EdaError) as exc2:
            await m.save("b", req)
        assert exc2.value.code == "OUTCOME_UNKNOWN" and native.calls == 1
    asyncio.run(run())


@pytest.mark.parametrize("case", ["direct_wire_named", "direct_wire_unnamed", "direct_wire_waypoints", "join_existing_net_stub", "two_stubs_net_label"])
def test_connect_pins_full_lifecycle(case):
    async def run():
        pin_net_a = "MCP_TEST" if case == "join_existing_net_stub" else ""
        m, state, native, _, _, _, _ = extended_harness(pin_net_a=pin_net_a)
        before = copy.deepcopy(state)
        kwargs = dict(action="connect_pins",
                      from_pin={"component_id": "c1", "pin": "2", "page": "d"},
                      to_pin={"component_id": "c2", "pin": "1", "page": "d"})
        if case == "direct_wire_named":
            kwargs.update(net="sig_link", strategy="wire")
        elif case == "direct_wire_unnamed":
            kwargs.update(strategy="wire")
        elif case == "direct_wire_waypoints":
            kwargs.update(net="WAY_NET", strategy="wire", waypoints=[(120, 140), (180, 140)])
        elif case == "two_stubs_net_label":
            kwargs.update(net="STUB_NET", strategy="net_label")
        preview = await m.preview("b", ChangeOperation(**kwargs))
        assert state == before and native.calls == 0 and preview["source_modified"] is False
        if case == "join_existing_net_stub":
            assert preview["expected_difference"]["strategy"] == "net_label"
            assert len(preview["expected_difference"]["planned_wires"]) == 1
        elif case == "two_stubs_net_label":
            assert len(preview["expected_difference"]["planned_wires"]) == 2
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        applied = await m.apply("b", req)
        assert applied["execution_status"] == "executed" and applied["persistence_status"] == "unverified"
        saved = await m.save("b", req)
        assert saved["persistence_status"] == "verified"
        assert saved["connectivity_verified"]["authoritative"] is True
        assert saved["connectivity_verified"]["api"] == "eda.sch_Netlist"
        if case == "direct_wire_named":
            assert saved["connectivity_verified"]["net"] == "SIG_LINK"
        elif case == "join_existing_net_stub":
            assert saved["connectivity_verified"]["net"] == "MCP_TEST"
    asyncio.run(run())


@pytest.mark.parametrize("bad_case", [
    "missing_component", "missing_pin", "wrong_page", "cross_page", "wrong_unit",
    "multipart", "duplicate_pin", "self_connect", "already_connected", "net_conflict",
    "requested_net_conflict", "auto_net_endpoint", "invalid_net_name", "diagonal_waypoint",
    "colliding_waypoint", "net_label_missing_net",
])
def test_connect_pins_rejections(bad_case):
    async def run():
        kw_h = {}
        if bad_case == "already_connected":
            kw_h = {"pin_net_a": "NET_X", "pin_net_b": "NET_X"}
        elif bad_case == "net_conflict":
            kw_h = {"pin_net_a": "NET_X", "pin_net_b": "NET_Y"}
        elif bad_case == "requested_net_conflict":
            kw_h = {"pin_net_a": "NET_X"}
        elif bad_case == "auto_net_endpoint":
            kw_h = {"pin_net_a": "$1N9"}
        m, state, native, _, _, pin_geoms, _ = extended_harness(**kw_h)
        kwargs = dict(action="connect_pins",
                      from_pin={"component_id": "c1", "pin": "2"},
                      to_pin={"component_id": "c2", "pin": "1"})
        expected_code = "UNSUPPORTED_CAPABILITY"
        if bad_case == "missing_component":
            kwargs["to_pin"] = {"component_id": "c999", "pin": "1"}
            expected_code = "TARGET_MISMATCH"
        elif bad_case == "missing_pin":
            kwargs["to_pin"] = {"component_id": "c2", "pin": "99"}
            expected_code = "TARGET_MISMATCH"
        elif bad_case == "wrong_page":
            kwargs["from_pin"]["page"] = "other-page"
            expected_code = "TARGET_MISMATCH"
        elif bad_case == "cross_page":
            kwargs["from_pin"]["page"] = "d"
            kwargs["to_pin"]["page"] = "d2"
        elif bad_case == "wrong_unit":
            kwargs["from_pin"]["unit"] = "WRONG.2"
            expected_code = "TARGET_MISMATCH"
        elif bad_case == "multipart":
            state["snapshot"]["components"][0]["properties"]["Multi-Part Group"] = "grp1"
        elif bad_case == "duplicate_pin":
            state["snapshot"]["components"][0]["pins"].append({"pinId": "c1-p2-dup", "pinNumber": "2", "pinName": "2", "x": 120, "y": 110})
            pin_geoms["c1"].append({"pinId": "c1-p2-dup", "pinNumber": "2", "pinName": "2", "x": 120, "y": 110, "side": "right"})
        elif bad_case == "self_connect":
            kwargs["to_pin"] = {"component_id": "c1", "pin": "2"}
            expected_code = "INVALID_ARGUMENT"
        elif bad_case == "already_connected":
            expected_code = "INVALID_ARGUMENT"
        elif bad_case == "requested_net_conflict":
            kwargs["net"] = "OTHER_NET"
        elif bad_case == "invalid_net_name":
            kwargs["net"] = "$AUTO"
            expected_code = "INVALID_ARGUMENT"
        elif bad_case == "diagonal_waypoint":
            kwargs["waypoints"] = [(150, 130)]
            expected_code = "INVALID_ARGUMENT"
        elif bad_case == "colliding_waypoint":
            # Waypoint passes right through c1-p1 at (80, 100)
            kwargs["waypoints"] = [(120, 120), (80, 120), (80, 80), (180, 80)]
        elif bad_case == "net_label_missing_net":
            kwargs["strategy"] = "net_label"
            expected_code = "INVALID_ARGUMENT"
        with pytest.raises(EdaError) as exc:
            await m.preview("b", ChangeOperation(**kwargs))
        assert exc.value.code == expected_code and native.calls == 0
    asyncio.run(run())


@pytest.mark.parametrize("tamper", ["not_connected_in_netlist", "third_pin_shorted", "unchanged_disk", "wrong_line_coords", "wrong_net_attr", "unplanned_atom"])
def test_connect_pins_persistence_and_netlist_verification(tamper):
    async def run():
        m, state, _, _, _, _, _ = extended_harness()
        disk_before = copy.deepcopy(state["atoms"])
        op = ChangeOperation(action="connect_pins",
                             from_pin={"component_id": "c1", "pin": "2"},
                             to_pin={"component_id": "c2", "pin": "1"},
                             net="SIG_OK", strategy="wire")
        preview = await m.preview("b", op)
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        await m.apply("b", req)
        if tamper == "not_connected_in_netlist":
            nl = json.loads(state["snapshot"]["netlist"])
            nl["components"]["gge2"]["pinInfoMap"]["1"]["net"] = ""
            state["snapshot"]["netlist"] = json.dumps(nl)
        elif tamper == "third_pin_shorted":
            nl = json.loads(state["snapshot"]["netlist"])
            nl["components"]["gge2"]["pinInfoMap"]["2"]["net"] = "SIG_OK"
            state["snapshot"]["netlist"] = json.dumps(nl)
        elif tamper == "unchanged_disk":
            state["atoms"] = disk_before
        elif tamper == "wrong_line_coords":
            state["atoms"][("page.esch2", "d", "LINE", "w_1_l0")]["endX"] = 999
        elif tamper == "wrong_net_attr":
            state["atoms"][("page.esch2", "d", "ATTR", "w_1_net")]["value"] = "WRONG_NET"
        elif tamper == "unplanned_atom":
            state["atoms"][("page.esch2", "d", "WIRE", "extra_wire")] = {"groupId": ""}
        with pytest.raises(EdaError) as exc:
            await m.save("b", req)
        assert exc.value.code == "PERSISTENCE_UNVERIFIED"
    asyncio.run(run())


def test_connect_pins_expiry_drift_and_timeout():
    async def run():
        m, state, native, _, _, _, now = extended_harness(ttl=10)
        op = ChangeOperation(action="connect_pins",
                             from_pin={"component_id": "c1", "pin": "2"},
                             to_pin={"component_id": "c2", "pin": "1"}, net="SIG_T")
        preview = await m.preview("b", op)
        req = ApplyRequest(**{k: preview[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        now[0] = 15
        with pytest.raises(EdaError) as exc:
            await m.apply("b", req)
        assert exc.value.code == "STALE_PREVIEW" and native.calls == 0

        now[0] = 1.0
        preview2 = await m.preview("b", op)
        req2 = ApplyRequest(**{k: preview2[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        state["revision"] = "external-drift"
        with pytest.raises(EdaError) as exc2:
            await m.apply("b", req2)
        assert exc2.value.code == "SOURCE_CHANGED" and native.calls == 0

        preview3 = await m.preview("b", op)
        req3 = ApplyRequest(**{k: preview3[k] for k in ("preview_id", "target_digest", "base_revision")}, confirm=True)
        native.fail_write = True
        with pytest.raises(EdaError) as exc3:
            await m.apply("b", req3)
        assert exc3.value.code == "OUTCOME_UNKNOWN" and native.calls == 1
    asyncio.run(run())
