"""Review only the vendor sch_Netlist evidence, never offline inferred connectivity."""
from __future__ import annotations

from collections import defaultdict
from pydantic import ValidationError
from .models import EdaError, Endpoint, PinExpectation


def review_netlist(netlist: dict | None, expectations: list[PinExpectation], check: dict | None = None) -> dict:
    if not expectations or len(expectations) > 200:
        raise EdaError("INVALID_ARGUMENT", "Provide between 1 and 200 scoped pin expectations")
    base = {"source": "authoritative_netlist", "api": "eda.sch_Netlist", "authoritative": False,
            "results": [], "engineering_check_status": "unavailable"}
    if netlist is None:
        return {**base, "status": "unavailable", "reason": "Native eda.sch_Netlist evidence is unavailable"}
    if (netlist.get("source") != "authoritative_netlist" or netlist.get("api") != "eda.sch_Netlist"
            or netlist.get("authoritative") is not True):
        return {**base, "status": "unavailable", "reason": "Offline/other sources cannot establish actual pin networks"}
    base.update(authoritative=True, revision=netlist.get("revision"), target=netlist.get("target"))
    if not netlist.get("revision") or netlist.get("complete") is not True:
        return {**base, "status": "incomplete", "reason": "Netlist coverage or revision is incomplete; missing pins were not inferred"}
    actuals = defaultdict(list)
    try:
        endpoints = netlist["endpoints"]
        if not isinstance(endpoints, list) or len(endpoints) > 100_000:
            raise ValueError("Invalid endpoints")
        for item in endpoints:
            if not isinstance(item, dict) or set(item) != {"page", "component", "pin", "unit", "net"}:
                raise ValueError("Invalid endpoint")
            endpoint = PinExpectation.model_validate(item)
            actuals[endpoint.key()].append(endpoint.net)
    except (KeyError, TypeError, ValueError, ValidationError):
        return {**base, "status": "check_error", "reason": "Malformed authoritative endpoint data"}
    results = []
    for expected in expectations:
        actual = actuals[expected.key()]
        status = ("missing_endpoint" if not actual else "ambiguous_endpoint" if len(actual) > 1
                  else "matched" if actual[0] == expected.net else "wrong_net")
        results.append({"endpoint": Endpoint(**expected.model_dump(exclude={"net"})).model_dump(),
                        "expected_net": expected.net, "actual_nets": actual, "status": status})
    engineering = (check or {}).get("status", "unavailable")
    if engineering not in {"passed", "findings", "check_error", "incomplete", "unavailable"}:
        engineering = "check_error"
    if check and engineering in {"passed", "findings"}:
        # A check on another document or another saved/live revision is not usable.
        if (check.get("source") != "native_check" or check.get("revision") != netlist["revision"]
                or check.get("target") != netlist.get("target") or check.get("complete") is not True):
            engineering = "incomplete"
    if engineering == "check_error":
        status = "check_error"
    elif any(item["status"] != "matched" for item in results) or engineering == "findings":
        status = "findings"
    elif engineering != "passed":
        status = "incomplete"
    else:
        status = "passed"
    return {**base, "results": results, "status": status, "engineering_check_status": engineering,
            "scope": "Requested scoped pin expectations and available native checks only; not manufacturing sign-off"}
