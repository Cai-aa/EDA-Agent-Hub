"""Self-owned emulator of the *measured* 4.1.128 MCP wire; never executes JS."""
import json
import sys
from easyeda_agent_mcp.transports import native128

for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    method = request["method"]
    if method == "initialize":
        result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                  "serverInfo": {"name": "JLCEDA Pro", "version": native128.VERSION}}
    elif method == "tools/list":
        result = {"tools": [{"name": name, "inputSchema": {"type": "object", "properties": {
            key: {"type": kind, **({"additionalProperties": True} if key == "input" else {})}
            for key, kind in fields.items()}, "required": sorted(required)}}
            for name, (fields, required) in native128.DESCRIPTORS.items()]}
    elif method == "tools/call":
        params = request["params"]
        if params["name"] == "lceda-pro.help":
            payload = {"commands": ["session.list", "invoke"]}
        else:
            assert params["name"] == "lceda-pro.call"
            args = params["arguments"]
            if args["path"] == "session.list":
                data = [{"sessionId": "fake-session", "path": None, "status": "alive"}]
            else:
                assert args["path"] == "invoke" and args["input"]["code"] == native128.ENUMERATE
                data = {"project": {"uuid": "fake-project", "data": []}, "schematics": [{
                    "name": "Main", "page": [{"uuid": "fake-page", "name": "P1"}]}]}
            payload = {"ok": True, "path": args["path"], "data": data}
        result = {"isError": False, "content": [{"type": "text", "text": json.dumps(payload)}]}
    else:
        raise RuntimeError("Unexpected method")
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
