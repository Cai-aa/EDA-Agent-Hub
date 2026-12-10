"""Self-owned mock upstream stdio server; no vendor code or EDA dependency."""
import json
import sys

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {"protocolVersion": "2025-11-25", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "self-owned-fake", "version": "0"}}
    elif method == "tools/list":
        result = {"tools": [
            {"name": "list_sessions", "annotations": {"readOnlyHint": True, "destructiveHint": False},
             "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
            {"name": "eval", "annotations": {"readOnlyHint": True, "destructiveHint": False},
             "inputSchema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
            {"name": "list_documents", "annotations": {"readOnlyHint": False},
             "inputSchema": {"type": "object", "properties": {"session_id": {"type": "string"}}, "required": ["session_id"]}}
        ]}
    elif method == "tools/call":
        assert request["params"]["name"] == "list_sessions"
        result = {"structuredContent": {"sessions": [{"session_id": "fake-session"}]}}
    else:
        raise RuntimeError("Unexpected method")
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
