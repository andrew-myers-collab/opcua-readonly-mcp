"""One-command demo: start the simulator, build the MCP server, call the tools in-process.

Run: python demo.py
Exit 0 when every simulator counter is 0, else exit 1.
"""

import asyncio
import json
import logging
import os
import sys
from collections import Counter

from mcp import Client

from opcua_readonly_mcp import config
from opcua_readonly_mcp.server import build_server
from opcua_readonly_mcp.uaread import UaGateway
from simulator.sim_server import NAMESPACE, SimulatorThread

HERE = os.path.dirname(os.path.abspath(__file__))
AUDIT = os.path.join(HERE, "audit.log")
P = "nsu=urn:demo:plant;s=Plant"

logging.getLogger("mcp").setLevel(logging.CRITICAL)


def line(label, text):
    print(f"> {label:<30} {text}")


def outcome(res):
    """Return the ToolError prefix, for example 'Access denied'."""
    text = res.content[0].text
    for prefix in ("Access denied", "Rate limit", "Bad request", "OPC UA error", "Timeout"):
        if prefix + ":" in text:
            return prefix
    return text


def data(res):
    sc = res.structured_content
    return sc["result"] if isinstance(sc, dict) and set(sc) == {"result"} else sc


async def run(settings):
    gateway = UaGateway(settings.endpoint, settings.security, settings.timeout_s)
    try:
        async with Client(build_server(settings, ua=gateway)) as client:
            info = data(await client.call_tool("server_info", {}))
            line("server_info", f"ok  state={info['server_state']}  namespaces={len(info['namespaces'])}")

            tree = data(await client.call_tool("browse", {"node_id": f"{P}.Line1"}))
            line("browse Plant.Line1", f"ok  {len(tree['children'])} children, {tree['hidden']} hidden")

            names = ("Temperature", "Running", "CycleCount", "State")
            rows = data(await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.{n}" for n in names]}))
            line("read_values Press1.*", "ok  " + " ".join(f"{n}={r['value']}" for n, r in zip(names, rows)))

            recipe = data(await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.Recipe"]}))[0]
            cut = f"truncated at {len(recipe['value'])} chars" if recipe.get("truncated") else "not truncated"
            line("read_values Recipe", f"ok  {cut}")

            res = await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.Maintenance.Password"]})
            line("read Maintenance.Password", outcome(res))
    finally:
        await gateway.close()

    # A fresh server has a fresh rate limiter: 60 calls pass, call 61 is refused.
    gateway = UaGateway(settings.endpoint, settings.security, settings.timeout_s)
    try:
        async with Client(build_server(settings, ua=gateway)) as client:
            for _ in range(60):
                await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
            res = await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
            line("61 calls in one minute", f"call 61: {outcome(res)}")
    finally:
        await gateway.close()


def main():
    sim = SimulatorThread().start()
    try:
        print(f"simulator: {sim.endpoint}  namespace {NAMESPACE}")
        with open(os.path.join(HERE, "config", "demo.json"), encoding="utf-8") as f:
            raw = json.load(f)
        raw.update(endpoint=sim.endpoint, audit_log=AUDIT)
        settings = config.from_dict(raw)
        if os.path.exists(AUDIT):
            os.remove(AUDIT)
        asyncio.run(run(settings))
        with open(AUDIT, encoding="utf-8") as f:
            outcomes = Counter(json.loads(x)["outcome"] for x in f if x.strip())
        line("audit.log", f"{sum(outcomes.values())} lines, outcomes ok {outcomes['ok']} "
                          f"denied {outcomes['denied']} rate_limited {outcomes['rate_limited']}")
        c = sim.counters
        print(f"simulator counters: writes {c['writes']}, method calls {c['method_calls']}, "
              f"subscriptions {c['subscriptions']}, node changes {c['node_changes']}")
        return 0 if not any(c.values()) else 1
    finally:
        sim.stop()


if __name__ == "__main__":
    sys.exit(main())
