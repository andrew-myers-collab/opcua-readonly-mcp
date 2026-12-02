import os
import shutil
import tempfile
import unittest

from mcp import Client

from opcua_readonly_mcp.audit import AuditLog
from opcua_readonly_mcp.limits import RateLimiter
from opcua_readonly_mcp.server import build_server
from tests.simcase import SimCase
from tests.support import P, StubGateway, audit_lines, error_text, make_settings, result


class StubCase(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        self.audit_path = os.path.join(self.tmp, "audit.log")

    async def asyncTearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def server(self, gateway, **overrides):
        settings = make_settings("opc.tcp://127.0.0.1:4840/demo/", self.audit_path, **overrides)
        return build_server(settings, ua=gateway)


class RateAndTimeoutTests(StubCase):
    async def test_rate_limit_refuses_call_61(self):
        mcp = self.server(StubGateway())
        async with Client(mcp) as client:
            for _ in range(60):
                res = await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
                self.assertFalse(res.is_error)
            res = await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
        self.assertIn("Rate limit:", error_text(res))
        self.assertEqual(audit_lines(self.audit_path)[-1]["outcome"], "rate_limited")

    def test_window_slides(self):
        now = [0.0]
        limiter = RateLimiter(2, clock=lambda: now[0])
        self.assertTrue(limiter.allow())
        self.assertTrue(limiter.allow())
        self.assertFalse(limiter.allow())
        now[0] = 59.9
        self.assertFalse(limiter.allow())
        now[0] = 60.0
        self.assertTrue(limiter.allow())

    async def test_timeout_with_sleeping_stub(self):
        mcp = self.server(StubGateway(sleep=5), timeout_s=1)
        async with Client(mcp) as client:
            res = await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
        self.assertIn("Timeout:", error_text(res))
        self.assertEqual(audit_lines(self.audit_path)[-1]["outcome"], "timeout")

    async def test_outcome_values(self):
        mcp_ok = self.server(StubGateway())
        mcp_fail = self.server(StubGateway(fail=True))
        async with Client(mcp_ok) as client:
            await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
            await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Maintenance.Password"]})
            await client.call_tool("read_values", {"node_ids": ["bad id"]})
        async with Client(mcp_fail) as client:
            res = await client.call_tool("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
        self.assertIn("OPC UA error:", error_text(res))
        outcomes = [line["outcome"] for line in audit_lines(self.audit_path)]
        self.assertEqual(outcomes, ["ok", "denied", "bad_request", "ua_error"])
        with self.assertRaises(ValueError):
            AuditLog(self.audit_path).record("x", [], "maybe", 0, 0)


class AuditTests(SimCase):
    async def test_one_audit_line_per_call(self):
        await self.call("server_info")
        await self.call("browse", {"node_id": P})
        await self.call("read_values", {"node_ids": [f"{P}.Line1.Press1.State"]})
        await self.call("read_attributes", {"node_id": P, "attributes": ["DisplayName"]})
        await self.call("read_attributes", {"node_id": P, "attributes": ["Value"]})
        lines = audit_lines(self.audit_path)
        self.assertEqual([x["tool"] for x in lines],
                         ["server_info", "browse", "read_values", "read_attributes", "read_attributes"])
        self.assertEqual(set(lines[0]), {"ts", "tool", "node_ids", "outcome", "n", "ms"})
        self.assertEqual(lines[2]["n"], 1)

    async def test_no_values_in_audit_file(self):
        ids = [f"{P}.Line1.Press1.{n}" for n in ("State", "Recipe", "Temperature")]
        rows = result(await self.call("read_values", {"node_ids": ids}))
        self.assertEqual(rows[0]["value"], "AUTO")
        await self.call("read_values", {"node_ids": [f"{P}.Line1.Maintenance.Password"]})
        with open(self.audit_path, encoding="utf-8") as f:
            text = f.read()
        for secret in ("AUTO", "DEMO-RECIPE", "demo-not-a-secret", '"value"'):
            self.assertNotIn(secret, text)

    async def test_node_ids_logged(self):
        ids = [f"{P}.Line1.Press1.State", "nsu=urn:demo:plant;s=Plant.Line2"]
        await self.call("read_values", {"node_ids": ids})
        await self.call("browse", {"node_id": f"{P}.Line1"})
        lines = audit_lines(self.audit_path)
        self.assertEqual(lines[0]["node_ids"], ids)
        self.assertEqual(lines[1]["node_ids"], [f"{P}.Line1"])


if __name__ == "__main__":
    unittest.main()
