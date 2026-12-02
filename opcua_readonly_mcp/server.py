"""MCP server: four read-only tools and one resource."""

import asyncio
import json
import re
import time
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceError, ToolError

from .allowlist import BadNodeId, NodeRef, Policy
from .audit import AuditLog
from .config import ConfigError
from .limits import RateLimiter, iso_utc, to_json
from .uaread import UaGateway, UaGatewayError

# The fixed attribute set for read_attributes. Value is read only by read_values.
ATTRIBUTE_NAMES = ("DisplayName", "Description", "NodeClass", "DataType", "ValueRank",
                   "ArrayDimensions", "AccessLevel", "UserAccessLevel", "MinimumSamplingInterval")
SERVER_STATUS = NodeRef(0, "i", "2256")
# Status codes that mean "no such node". They get the same message as a denied node.
MISSING = ("BadNodeIdUnknown", "BadNodeIdInvalid")

INSTRUCTIONS = (
    "Read-only OPC UA access. Use browse from an allowed root to find nodes, "
    "then read_values or read_attributes. Nothing here can change the server."
)


class _Fail(Exception):
    """A refused or failed call: the audit outcome and the ToolError text."""

    def __init__(self, outcome, message):
        super().__init__(message)
        self.outcome = outcome


def _denied(text):
    # Same text for a denied node and a missing node.
    return _Fail("denied", f"Access denied: node {text!r} is not found or not allowed")


def public_endpoint(endpoint):
    """Remove user:password from the endpoint URL."""
    return re.sub(r"//[^/@]*@", "//", endpoint, count=1)


def build_server(settings, ua=None, audit=None, limiter=None):
    """Build the MCP server. Pass a gateway, audit log, or limiter to replace the defaults."""
    if ua is None:
        ua = UaGateway(settings.endpoint, settings.security, settings.timeout_s)
    if audit is None:
        audit = AuditLog(settings.audit_log)
    if limiter is None:
        limiter = RateLimiter(settings.rate_per_minute)
    state = {"policy": None}
    mcp = MCPServer("opcua-readonly-mcp", instructions=INSTRUCTIONS)

    async def ua_do(coro):
        return await asyncio.wait_for(coro, settings.timeout_s)

    async def ensure_policy():
        if state["policy"] is None:
            await ua_do(ua.connect())
            namespaces = await ua_do(ua.namespace_array())
            try:
                state["policy"] = Policy.resolve(settings, namespaces)
            except ConfigError as exc:
                raise UaGatewayError(f"config does not match the server: {exc}") from None
        return state["policy"]

    def lookup(policy, text):
        try:
            ref = policy.lookup(text)
        except BadNodeId as exc:
            raise _Fail("bad_request", f"Bad request: REQ003 node ID {text!r} does not parse: {exc}") from None
        if ref is None or not policy.allowed(ref):
            raise _denied(text)
        return ref

    def value_row(policy, ref, row):
        value, cut = to_json(row["value"], settings.max_string_chars, settings.max_array_items)
        out = {
            "node_id": policy.canonical(ref),
            "value": value,
            "data_type": row["data_type"],
            "status": row["status"],
            "source_timestamp": iso_utc(row["source_timestamp"]),
            "server_timestamp": iso_utc(row["server_timestamp"]),
        }
        if cut:
            out["truncated"] = True
        return out

    async def run(tool, node_ids, work):
        """Rate limit, run the work, map errors to ToolError, and write one audit line."""
        start = time.monotonic()
        outcome, n = "ok", 0
        try:
            if not limiter.allow():
                raise _Fail("rate_limited", f"Rate limit: more than {settings.rate_per_minute} calls in 60 seconds")
            result, n = await work()
            return result
        except _Fail as exc:
            outcome = exc.outcome
            raise ToolError(str(exc)) from None
        except TimeoutError:
            outcome = "timeout"
            raise ToolError(f"Timeout: the OPC UA server did not answer in {settings.timeout_s} s") from None
        except UaGatewayError as exc:
            outcome = "ua_error"
            raise ToolError(f"OPC UA error: {exc}") from None
        except Exception:
            outcome = "ua_error"
            raise ToolError("OPC UA error: unexpected failure") from None
        finally:
            audit.record(tool, node_ids, outcome, n, (time.monotonic() - start) * 1000)

    @mcp.tool()
    async def server_info() -> dict[str, Any]:
        """Endpoint, namespace URIs, server state and time, and the allow and deny patterns."""
        async def work():
            policy = await ensure_policy()
            rows = await ua_do(ua.read([(SERVER_STATUS, "Value")]))
            status = rows[0]["value"] if isinstance(rows[0]["value"], dict) else {}
            info = {
                "endpoint": public_endpoint(settings.endpoint),
                "namespaces": list(policy.namespaces),
                "server_state": status.get("State"),
                "current_time": iso_utc(status.get("CurrentTime")),
                **policy.as_dict(),
            }
            return info, 1
        return await run("server_info", [], work)

    @mcp.tool()
    async def browse(node_id: str, max_results: int = 100) -> dict[str, Any]:
        """List child nodes (forward hierarchical references). Children outside the allowlist are hidden and counted."""
        async def work():
            if not 1 <= max_results <= settings.max_browse_results:
                raise _Fail("bad_request", f"Bad request: REQ002 max_results must be 1..{settings.max_browse_results}")
            policy = await ensure_policy()
            ref = lookup(policy, node_id)
            status, children = await ua_do(ua.browse(ref))
            if status in MISSING:
                raise _denied(node_id)
            if not status.startswith("Good"):
                raise UaGatewayError(f"browse status {status}")
            visible = [c for c in children if c["ref"] is not None and policy.allowed(c["ref"])]
            hidden = len(children) - len(visible)
            rows = [{
                "node_id": policy.canonical(c["ref"]),
                "browse_name": c["browse_name"],
                "display_name": c["display_name"],
                "node_class": c["node_class"],
            } for c in visible[:max_results]]
            result = {"node_id": policy.canonical(ref), "children": rows, "hidden": hidden,
                      "truncated": len(visible) > max_results}
            return result, len(rows)
        return await run("browse", [node_id], work)

    @mcp.tool()
    async def read_values(node_ids: list[str]) -> list[dict]:
        """Read the Value attribute of nodes in one OPC UA Read call."""
        async def work():
            if not 1 <= len(node_ids) <= settings.max_nodes_per_read:
                raise _Fail("bad_request", f"Bad request: REQ001 give 1..{settings.max_nodes_per_read} node IDs")
            policy = await ensure_policy()
            refs = [lookup(policy, text) for text in node_ids]
            rows = await ua_do(ua.read([(ref, "Value") for ref in refs]))
            for text, row in zip(node_ids, rows):
                if row["status"] in MISSING:
                    raise _denied(text)
            out = [value_row(policy, ref, row) for ref, row in zip(refs, rows)]
            return out, len(out)
        return await run("read_values", node_ids, work)

    @mcp.tool()
    async def read_attributes(node_id: str, attributes: list[str]) -> dict[str, Any]:
        """Read a fixed set of node attributes: DisplayName, Description, NodeClass, DataType, ValueRank,
        ArrayDimensions, AccessLevel, UserAccessLevel, MinimumSamplingInterval."""
        async def work():
            names = list(dict.fromkeys(attributes))
            bad = [a for a in names if a not in ATTRIBUTE_NAMES]
            if bad or not names:
                raise _Fail("bad_request", f"Bad request: REQ004 attribute names must be from {', '.join(ATTRIBUTE_NAMES)}")
            policy = await ensure_policy()
            ref = lookup(policy, node_id)
            rows = await ua_do(ua.read([(ref, name) for name in names]))
            if all(row["status"] in MISSING for row in rows):
                raise _denied(node_id)
            values, statuses, truncated = {}, {}, False
            for name, row in zip(names, rows):
                values[name], cut = to_json(row["value"], settings.max_string_chars, settings.max_array_items)
                statuses[name] = row["status"]
                truncated = truncated or cut
            result = {"node_id": policy.canonical(ref), "attributes": values, "status": statuses}
            if truncated:
                result["truncated"] = True
            return result, len(values)
        return await run("read_attributes", [node_id], work)

    @mcp.resource("opcua://allowlist", mime_type="application/json")
    async def allowlist() -> str:
        """The resolved allow and deny patterns."""
        try:
            policy = await ensure_policy()
        except (UaGatewayError, TimeoutError) as exc:
            raise ResourceError(f"OPC UA error: {exc}") from None
        return json.dumps({**policy.as_dict(), "roots": list(settings.roots),
                           "namespaces": list(policy.namespaces)}, indent=2)

    return mcp
