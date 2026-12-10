"""Bounded internal stdio client. Only a closed, typed, read-only adapter profile.

No generic execute/run-api tool is allowed, even if the vendor advertises it.
Unknown upstream schemas fail closed; profile availability is not a build claim.
"""
from __future__ import annotations

import asyncio
import json
import uuid
from ..models import EdaError, Target
from ..eprj3.records import check_depth
from ..operations import guard
from ..security import bounded_result
from ..settings import Settings
from .native_cli import NativeCLI

PROFILE = {
    "list_sessions": ("list_sessions", set()),
    "list_documents": ("list_documents", {"session_id"}),
    "inspect_project": ("inspect_project", {"target"}),
    "inspect_document": ("inspect_document", {"target"}),
    "inspect_pins": ("inspect_pins", {"target", "component_id"}),
    "search_library": ("search_library", {"target", "query", "limit"}),
    "inspect_library_device": ("inspect_library_device", {"target", "device_id"}),
    "query_schematic_nets": ("query_schematic_nets", {"target"}),
    "check_design": ("check_design", {"target"}),
}


def checked_payload(value: dict) -> dict:
    if not isinstance(value, dict):
        raise EdaError("CHECK_ERROR", "Native result must be an object")
    if value.get("isError"):
        raise EdaError("CHECK_ERROR", "Native MCP tool reported an error")
    payload = value.get("structuredContent")
    if payload is None:
        content = value.get("content", [])
        if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
                or content[0].get("type") != "text"):
            raise EdaError("CHECK_ERROR", "Native result has no single structured payload")
        try:
            payload = json.loads(content[0]["text"])
        except (KeyError, TypeError, ValueError) as exc:
            raise EdaError("CHECK_ERROR", "Native result contains invalid JSON") from exc
    if not isinstance(payload, dict):
        raise EdaError("CHECK_ERROR", "Native payload is not an object")
    def failures(node):
        if isinstance(node, dict):
            if node.get("success") is False or node.get("ok") is False or node.get("error") or node.get("status") in {"failed", "error", "accepted", "pending", "running"}:
                return True
            return any(failures(v) for v in node.values())
        if isinstance(node, list):
            return any(failures(v) for v in node)
        return False
    if failures(payload):
        raise EdaError("CHECK_ERROR", "Native payload contains a nested failure")
    if payload.get("status") in {"accepted", "pending", "running"}:
        raise EdaError("CHECK_ERROR", "Async Source is not complete; no verified task polling profile is available")
    return payload


class ChildMCPTransport:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.cli = NativeCLI(settings)
        self.process = None
        self.epoch = str(uuid.uuid4())
        self.tools: set[str] = set()
        self.sequence = 0
        self.lock = asyncio.Lock()

    async def connect(self):
        if self.process is not None:
            if self.process.returncode is not None:
                raise EdaError("TARGET_MISMATCH", "Native child disconnected; rebind in a fresh server session")
            return
        if not self.settings.native_mcp:
            raise EdaError("UNSUPPORTED_CAPABILITY", "Native child launch requires explicit EASYEDA_MCP_NATIVE_MCP=1; probe never launches it")
        if "--mcp" not in await asyncio.to_thread(self.cli.help):
            raise EdaError("UNSUPPORTED_CAPABILITY", "CLI help does not advertise --mcp")
        self.process = await asyncio.create_subprocess_exec(
            self.cli.installation["exe"], "--mcp", stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
            limit=self.settings.max_result_bytes + 1)
        self.epoch = str(uuid.uuid4())
        try:
            await self._request("initialize", {"protocolVersion": "2025-11-25", "capabilities": {},
                                               "clientInfo": {"name": "easyeda-agent-read-only", "version": "0.1.0"}})
            await self._notify("notifications/initialized", {})
            result = await self._request("tools/list", {})
            if result.get("nextCursor"):
                raise EdaError("UNSUPPORTED_CAPABILITY", "Paginated upstream tool discovery is not in the verified profile")
            for item in result.get("tools", []):
                for operation, (name, parameters) in PROFILE.items():
                    schema = item.get("inputSchema", {})
                    annotations = item.get("annotations", {})
                    if (item.get("name") == name and annotations.get("readOnlyHint") is True
                            and annotations.get("destructiveHint") is False
                            and schema.get("type") == "object" and schema.get("additionalProperties") is False
                            and set(schema.get("properties", {})) == parameters
                            and set(schema.get("required", [])) == parameters):
                        self.tools.add(operation)
        except BaseException:
            await self.close()
            raise

    async def _notify(self, method, params):
        assert self.process and self.process.stdin
        self.process.stdin.write((json.dumps({"jsonrpc": "2.0", "method": method, "params": params}) + "\n").encode())
        await self.process.stdin.drain()

    async def _request(self, method, params):
        assert self.process and self.process.stdin and self.process.stdout
        self.sequence += 1
        request_id = self.sequence
        try:
            async with asyncio.timeout(self.settings.timeout):
                self.process.stdin.write((json.dumps({"jsonrpc": "2.0", "id": request_id,
                                                      "method": method, "params": params}) + "\n").encode())
                await self.process.stdin.drain()
                for _ in range(32):
                    line = await self.process.stdout.readline()
                    if len(line) > self.settings.max_result_bytes:
                        raise EdaError("RESULT_TOO_LARGE", "Native MCP frame exceeds limit")
                    response = json.loads(line)
                    check_depth(response, self.settings.max_depth)
                    if not isinstance(response, dict) or response.get("jsonrpc") != "2.0":
                        raise EdaError("CHECK_ERROR", "Invalid native MCP frame")
                    if "id" not in response:
                        continue
                    if response.get("id") != request_id or response.get("error"):
                        raise EdaError("CHECK_ERROR", "Native MCP response mismatch/error")
                    if not isinstance(response.get("result"), dict):
                        raise EdaError("CHECK_ERROR", "Native MCP result is not an object")
                    return response["result"]
                raise EdaError("CHECK_ERROR", "Native MCP notification limit exceeded")
        except (ValueError, RecursionError) as exc:
            await self.close()
            if "limit" in str(exc).lower() or "chunk" in str(exc).lower():
                raise EdaError("RESULT_TOO_LARGE", "Native MCP frame exceeds limit") from exc
            raise EdaError("CHECK_ERROR", "Malformed native MCP JSON") from exc
        except (TimeoutError, BrokenPipeError, ConnectionError) as exc:
            await self.close()
            raise EdaError("CHECK_ERROR", "Native MCP deadline/disconnection; no automatic retry") from exc
        except EdaError:
            await self.close()
            raise

    async def call(self, operation: str, args: dict) -> dict:
        guard(operation)
        if operation not in PROFILE:
            raise EdaError("UNSUPPORTED_CAPABILITY", "No read-only native profile for this operation")
        async with self.lock:
            await self.connect()
            if operation not in self.tools:
                raise EdaError("UNSUPPORTED_CAPABILITY", "Upstream descriptor does not match the audited read-only adapter profile")
            name, parameters = PROFILE[operation]
            if set(args) != parameters:
                raise EdaError("INVALID_ARGUMENT", "Native arguments do not match the fixed profile")
            result = checked_payload(await self._request("tools/call", {"name": name, "arguments": args}))
            bounded_result(result, self.settings.max_result_bytes)
            return result

    async def list_sessions(self) -> dict:
        return await self.call("list_sessions", {})

    async def list_documents(self, session_id: str) -> dict:
        return await self.call("list_documents", {"session_id": session_id})

    async def read(self, operation: str, target: Target, parameters: dict) -> dict:
        if target.connection_epoch != self.epoch:
            raise EdaError("TARGET_MISMATCH", "Native connection epoch changed; rebind target")
        result = await self.call(operation, {"target": target.model_dump(), **parameters})
        if result.get("target") != target.model_dump():
            raise EdaError("TARGET_MISMATCH", "Native readback did not echo the exact bound target")
        revision = result.get("revision")
        if not isinstance(revision, str) or not revision or len(revision) > 512 or result.get("complete") is not True:
            raise EdaError("CHECK_ERROR", "Native read lacks revision or complete readback evidence")
        return result

    async def close(self):
        if self.process and self.process.returncode is None:
            self.process.kill()
            await self.process.wait()
        self.tools.clear()
        # Do not silently reconnect a dead child or reuse its target epoch.
        self.epoch = str(uuid.uuid4())
