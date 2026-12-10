from copy import deepcopy
from easyeda_agent_mcp.models import PinExpectation
from easyeda_agent_mcp.review import review_netlist


def endpoint(**changes):
    return {"page": "page-a", "component": "c1", "pin": "1", "unit": "1", "net": "VCC", **changes}


def evidence(endpoints):
    return {"source": "authoritative_netlist", "api": "eda.sch_Netlist", "authoritative": True,
            "complete": True, "revision": "sha256-rev", "target": {"document_id": "doc-a"}, "endpoints": endpoints}


def check(**changes):
    return {"source": "native_check", "complete": True, "status": "passed", "revision": "sha256-rev",
            "target": {"document_id": "doc-a"}, **changes}


def test_four_endpoint_statuses():
    actuals = [endpoint(), endpoint(pin="2", net="GND"), endpoint(pin="4"), endpoint(pin="4")]
    expectations = [PinExpectation(**endpoint(pin=str(i))) for i in range(1, 5)]
    result = review_netlist(evidence(actuals), expectations, check())
    assert [r["status"] for r in result["results"]] == ["matched", "wrong_net", "missing_endpoint", "ambiguous_endpoint"]
    assert result["status"] == "findings"


def test_cross_page_and_multiunit_do_not_collide():
    actuals = [endpoint(), endpoint(page="page-b", net="GND"), endpoint(unit="2", net="AUX")]
    expected = [PinExpectation(**actual) for actual in actuals]
    result = review_netlist(evidence(actuals), expected, check())
    assert result["status"] == "passed"
    assert all(item["status"] == "matched" for item in result["results"])


def test_offline_never_authoritative():
    netlist = evidence([endpoint()])
    netlist.update(source="offline_records", authoritative=False)
    result = review_netlist(netlist, [PinExpectation(**endpoint())], check())
    assert result["status"] == "unavailable" and result["authoritative"] is False


def test_incomplete_does_not_infer_missing():
    netlist = evidence([])
    netlist["complete"] = False
    result = review_netlist(netlist, [PinExpectation(**endpoint())])
    assert result["status"] == "incomplete" and result["results"] == []


def test_check_failure_not_pass():
    expected = [PinExpectation(**endpoint())]
    assert review_netlist(evidence([endpoint()]), expected, {"status": "check_error"})["status"] == "check_error"
    assert review_netlist(evidence([endpoint()]), expected)["status"] == "incomplete"
    assert review_netlist(None, expected)["status"] == "unavailable"


def test_check_revision_and_target_must_match():
    expected = [PinExpectation(**endpoint())]
    for changes in ({"revision": "other"}, {"target": {"document_id": "other"}}, {"complete": False}):
        assert review_netlist(evidence([endpoint()]), expected, check(**changes))["status"] == "incomplete"


def test_malformed_native_data_is_check_error():
    netlist = evidence([{"pin": "1", "net": "VCC"}])
    assert review_netlist(netlist, [PinExpectation(**endpoint())])["status"] == "check_error"
