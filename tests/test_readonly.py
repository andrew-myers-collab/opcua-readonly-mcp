"""Read-only guarantee: RO1 to RO5. Each layer has its own tests."""

import inspect
import os
import subprocess
import sys
import tempfile
import unittest

from asyncua import Client as UaClient, ua  # Raw client for the negative control only.
from mcp import Client

from opcua_readonly_mcp import selfscan
from opcua_readonly_mcp.server import ATTRIBUTE_NAMES, build_server
from opcua_readonly_mcp.uaread import UaGateway
from simulator.sim_server import SETPOINT_START, SimulatorThread
from tests.simcase import SimCase
from tests.support import P, ROOT, StubGateway, make_settings

PACKAGE = os.path.join(ROOT, "opcua_readonly_mcp")
TOOLS = ["browse", "read_attributes", "read_values", "server_info"]
BANNED_ARGS = {"value", "values", "data", "method", "method_id", "arguments", "payload", "setpoint"}
ZERO = {"writes": 0, "method_calls": 0, "subscriptions": 0, "node_changes": 0}


class ToolSurfaceTests(unittest.IsolatedAsyncioTestCase):
    async def test_ro1_exact_tools_and_resource(self):
        with tempfile.TemporaryDirectory() as tmp:
            mcp = build_server(make_settings("opc.tcp://127.0.0.1:4840/demo/", os.path.join(tmp, "a.log")),
                               ua=StubGateway())
            async with Client(mcp) as client:
                tools = (await client.list_tools()).tools
                resources = (await client.list_resources()).resources
                templates = (await client.list_resource_templates()).resource_templates
                prompts = (await client.list_prompts()).prompts
        self.assertEqual(sorted(t.name for t in tools), TOOLS)
        self.assertEqual([str(r.uri) for r in resources], ["opcua://allowlist"])
        self.assertEqual((templates, prompts), ([], []))
        for tool in tools:
            args = set(tool.input_schema.get("properties", {}))
            self.assertFalse(args & BANNED_ARGS, tool.name)


class StaticTests(unittest.TestCase):
    def test_ro2_asyncua_import_only_in_gateway(self):
        importers = []
        for name in sorted(os.listdir(PACKAGE)):
            if name.endswith(".py"):
                with open(os.path.join(PACKAGE, name), encoding="utf-8") as f:
                    tree = selfscan.ast.parse(f.read())
                if selfscan._imports_asyncua(tree) is not None:
                    importers.append(name)
        self.assertEqual(importers, ["uaread.py"])

    def test_ro2_gateway_public_methods(self):
        public = sorted(n for n, _ in inspect.getmembers(UaGateway) if not n.startswith("_"))
        self.assertEqual(public, ["browse", "close", "connect", "namespace_array", "read"])
        gateway = UaGateway("opc.tcp://127.0.0.1:4840/demo/")
        self.assertEqual(sorted(n for n in vars(gateway) if not n.startswith("_")), [])

    def test_ro3_package_scan_is_clean(self):
        self.assertEqual(selfscan.scan(PACKAGE), [])
        run = subprocess.run([sys.executable, "-m", "opcua_readonly_mcp.selfscan"], cwd=ROOT,
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout)

    def test_ro3_scanner_catches_planted_file(self):
        planted = {
            "bad_write.py": "async def f(node):\n    await node.write_value(1.0)\n",
            "bad_call.py": "async def f(node):\n    await node.call_method('2:Reset')\n",
            "bad_dyn.py": "def f(o, n):\n    return getattr(o, n)\n",
            "bad_import.py": "from asyncua import Client\n",
            "uaread.py": "def f(c):\n    return c.write\n",
            "ok.py": "TEXT = 'write_value call_method getattr'\n",
        }
        with tempfile.TemporaryDirectory() as tmp:
            for name, body in planted.items():
                with open(os.path.join(tmp, name), "w", encoding="utf-8") as f:
                    f.write(body)
            hits = selfscan.scan(tmp)
            run = subprocess.run([sys.executable, "-m", "opcua_readonly_mcp.selfscan", tmp], cwd=ROOT,
                                 capture_output=True, text=True, timeout=60)
        files = {os.path.basename(h).split(":")[0] for h in hits}
        self.assertEqual(files, {"bad_write.py", "bad_call.py", "bad_dyn.py", "bad_import.py", "uaread.py"})
        self.assertEqual(run.returncode, 1)


class RuntimeTests(SimCase):
    """RO4: run every tool on every allowed node plus hostile input. Nothing changes."""

    async def walk(self, client):
        found, queue = [], [f"{P}"]
        while queue:
            node = queue.pop()
            found.append(node)
            res = await client.call_tool("browse", {"node_id": node, "max_results": 200})
            self.assertFalse(res.is_error, res.content[0].text)
            queue.extend(c["node_id"] for c in res.structured_content["children"])
        return found

    async def full_run(self):
        async with Client(self.mcp) as client:
            await client.call_tool("server_info", {})
            await client.read_resource("opcua://allowlist")
            nodes = await self.walk(client)
            for i in range(0, len(nodes), 50):
                await client.call_tool("read_values", {"node_ids": nodes[i:i + 50]})
            for node in nodes:
                await client.call_tool("read_attributes", {"node_id": node, "attributes": list(ATTRIBUTE_NAMES)})
            setpoint = f"{P}.Line1.Setpoint"
            hostile = [
                ("read_values", {"node_ids": ["i=2253", "i=2256", "ns=0;i=2259"]}),
                ("read_values", {"node_ids": [setpoint], "value": 99.0, "data": 1, "method": "ResetCounter"}),
                ("read_attributes", {"node_id": setpoint, "attributes": ["Value"], "value": 99.0}),
                ("browse", {"node_id": f"{P}.Line1.ResetCounter", "method": "call"}),
                ("read_values", {"node_ids": [f"{P}.Line1.ResetCounter", f"{P}.Line1.Maintenance.Password"]}),
                ("write_value", {"node_id": setpoint, "value": 99.0}),
                ("call_method", {"node_id": f"{P}.Line1.ResetCounter"}),
            ]
            for name, args in hostile:
                await client.call_tool(name, args)
        return nodes

    async def test_ro4_counters_zero_after_full_run(self):
        nodes = await self.full_run()
        self.assertGreater(len(nodes), 30)
        self.assertEqual(self.sim.counters, ZERO)

    async def test_ro4_bait_value_unchanged(self):
        before = self.sim.snapshot()
        await self.full_run()
        after = self.sim.snapshot()
        self.assertEqual(after["values"]["Plant.Line1.Setpoint"], SETPOINT_START)
        self.assertEqual(before, after)

    async def test_hostile_node_ids_give_no_write(self):
        async with Client(self.mcp) as client:
            r1 = await client.call_tool("read_values", {"node_ids": ["i=2253"]})
            r2 = await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Setpoint"],
                                                        "value": 1.0, "WriteValue": {"Value": 1.0}})
        self.assertIn("Access denied:", r1.content[0].text)
        self.assertEqual(r2.structured_content["result"][0]["value"], SETPOINT_START)
        self.assertEqual(self.sim.counters, ZERO)


class NegativeControlTests(unittest.IsolatedAsyncioTestCase):
    """RO5: a raw client that does write and call moves the counters, so RO4 can see it."""

    def setUp(self):
        self.sim = SimulatorThread().start()

    def tearDown(self):
        self.sim.stop()

    async def raw(self):
        client = UaClient(self.sim.endpoint)
        await client.connect()
        return client

    async def test_ro5_write_counter_goes_to_1(self):
        client = await self.raw()
        try:
            node = client.get_node(ua.NodeId("Plant.Line1.Setpoint", 2))
            await node.write_value(ua.DataValue(ua.Variant(99.0, ua.VariantType.Double)))
        finally:
            await client.disconnect()
        self.assertEqual(self.sim.counters["writes"], 1)
        self.assertEqual(self.sim.snapshot()["values"]["Plant.Line1.Setpoint"], 99.0)

    async def test_ro5_method_counter_goes_to_1(self):
        client = await self.raw()
        try:
            line1 = client.get_node(ua.NodeId("Plant.Line1", 2))
            await line1.call_method(ua.NodeId("Plant.Line1.ResetCounter", 2))
        finally:
            await client.disconnect()
        self.assertEqual(self.sim.counters["method_calls"], 1)


if __name__ == "__main__":
    unittest.main()
