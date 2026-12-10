import copy
import pytest
from easyeda_agent_mcp.models import PinExpectation
from easyeda_agent_mcp.review import review_delta, review_netlist


def report():
    return {"status": "findings", "complete": True, "revision": "r1", "source": "authoritative_netlist",
            "api": "eda.sch_Netlist", "authoritative": True, "engineering_check_status": "findings", "target": {
        "project_id": "p", "document_id": "d", "transport": "native"}, "results": [{
        "endpoint": {"page": "d", "component": "c", "pin": "1", "unit": "A"},
        "expected_net": "SIG", "actual_nets": ["OLD"], "status": "wrong_net"}],
        "native_findings": [{"rule": "CHECKFLOATPIN", "type": "warn", "primitives": [{"primitiveId": "p1"}, {"primitiveId": "p2"}]}]}


def test_delta_separates_history_new_and_resolved():
    before = report()
    after = copy.deepcopy(before)
    after["revision"] = "r2"
    after["native_findings"][0]["primitives"] = [{"primitiveId": "p2"}, {"primitiveId": "p3"}]
    result = review_delta(after, before)
    assert result["status"] == "findings" and result["delta"]["status"] == "complete"
    assert len(result["delta"]["historical"]) == 2  # wrong net and existing p2, not the entire aggregate
    assert len(result["delta"]["introduced"]) == len(result["delta"]["resolved"]) == 1


@pytest.mark.parametrize("problem", ["unavailable", "incomplete", "truncated", "other_target", "different_expectations", "pagination"])
def test_delta_never_passes_incomplete_baseline(problem):
    baseline, current = report(), report()
    current["status"] = "passed"
    if problem in {"unavailable", "incomplete"}: baseline.update(status=problem, complete=False)
    if problem == "truncated": baseline["truncated"] = True
    if problem == "pagination": baseline["next_offset"] = 20
    if problem == "other_target": baseline["target"]["document_id"] = "other"
    if problem == "different_expectations": baseline["results"][0]["expected_net"] = "different"
    result = review_delta(current, baseline)
    assert result["status"] == result["delta"]["status"] == "incomplete"


def test_netlist_or_native_check_truncation_not_passing():
    target = {"document_id": "d"}
    pin = {"page": "d", "component": "c", "pin": "1", "unit": "1", "net": "SIG"}
    netlist = {"source": "authoritative_netlist", "api": "eda.sch_Netlist", "authoritative": True,
               "target": target, "revision": "r", "complete": True, "endpoints": [pin]}
    check = {"source": "native_check", "target": target, "revision": "r", "complete": True, "status": "passed", "truncated": True}
    assert review_netlist(netlist, [PinExpectation(**pin)], check)["status"] == "incomplete"
    netlist["truncated"] = True
    assert review_netlist(netlist, [PinExpectation(**pin)])["status"] == "incomplete"
