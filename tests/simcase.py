"""Base test case: one simulator per test class, a fresh MCP server per test."""

import os
import shutil
import tempfile
import unittest

from mcp import Client

from opcua_readonly_mcp.server import build_server
from opcua_readonly_mcp.uaread import UaGateway
from simulator.sim_server import SimulatorThread
from tests.support import make_settings


class SimCase(unittest.IsolatedAsyncioTestCase):
    overrides = {}

    @classmethod
    def setUpClass(cls):
        cls.sim = SimulatorThread().start()

    @classmethod
    def tearDownClass(cls):
        cls.sim.stop()

    async def asyncSetUp(self):
        self.tmp = tempfile.mkdtemp()
        self.audit_path = os.path.join(self.tmp, "audit.log")
        self.settings = make_settings(self.sim.endpoint, self.audit_path, **self.overrides)
        self.gateway = UaGateway(self.settings.endpoint, None, self.settings.timeout_s)
        self.mcp = build_server(self.settings, ua=self.gateway)

    async def asyncTearDown(self):
        await self.gateway.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    async def call(self, name, args=None):
        async with Client(self.mcp) as client:
            return await client.call_tool(name, args or {})
