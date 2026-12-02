"""In-process OPC UA simulator with fixed synthetic plant data and bait nodes.

It counts every attempt to change the server:
- writes: PreWrite server callback (asyncua CallbackType.PreWrite), client sessions only.
- method_calls: the handler of the bait method Plant.Line1.ResetCounter.
- subscriptions: ItemSubscriptionCreated server callback (monitored items) plus a
  counting wrapper on the subscription service (asyncua has no callback for
  CreateSubscription itself).
- node_changes: a counting wrapper on the node management service (asyncua has
  no callback for AddNodes, DeleteNodes, AddReferences, DeleteReferences).
`snapshot()` also returns every Plant value and the address space size so a
test can compare before and after.

The simulator does not enforce users or access rights. All data is synthetic.
"""

import asyncio
import inspect
import logging
import socket
import threading

from asyncua import Server, ua  # pip install asyncua==1.1.8
from asyncua.common.callback import CallbackType

NAMESPACE = "urn:demo:plant"
SETPOINT_START = 50.0
PRESSES = [("Line1", "Press1"), ("Line1", "Press2"), ("Line2", "Press1"), ("Line2", "Press2")]
RECIPE = ("DEMO-RECIPE-STEP;" * 600)[:10000]
PROFILE = [round(k * 0.1, 1) for k in range(1500)]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def press_values(i):
    """Fixed values for press number i (0..3)."""
    running = i % 2 == 0
    return [
        ("Temperature", 20.0 + 0.5 * i, ua.VariantType.Double),
        ("Running", running, ua.VariantType.Boolean),
        ("CycleCount", 1200 + 100 * i, ua.VariantType.UInt32),
        ("State", "AUTO" if running else "IDLE", ua.VariantType.String),
        ("Recipe", RECIPE, ua.VariantType.String),
        ("Profile", PROFILE, ua.VariantType.Double),
    ]


class Simulator:
    def __init__(self, port=None):
        self.port = port or free_port()
        self.endpoint = f"opc.tcp://127.0.0.1:{self.port}/demo/"
        self.counters = {"writes": 0, "method_calls": 0, "subscriptions": 0, "node_changes": 0}
        self.server = None
        self.idx = None
        self._variables = []

    def _count(self, key):
        self.counters[key] += 1

    # The server updates its own status nodes through the internal session.
    # Count only requests that come from a client session.
    async def _on_write(self, event, dispatcher):
        if event.is_external:
            self._count("writes")

    async def _on_item_subscription(self, event, dispatcher):
        if event.is_external:
            self._count("subscriptions")

    async def _reset_counter(self, parent, *args):
        self._count("method_calls")
        return []

    def _wrap(self, service, name, key):
        original = getattr(service, name)
        if inspect.iscoroutinefunction(original):
            async def counted(*args, **kwargs):
                self._count(key)
                return await original(*args, **kwargs)
        else:
            def counted(*args, **kwargs):
                self._count(key)
                return original(*args, **kwargs)
        setattr(service, name, counted)

    async def _add_var(self, parent, path, name, value, vtype):
        node_id = ua.NodeId(f"{path}.{name}", self.idx)
        var = await parent.add_variable(node_id, ua.QualifiedName(name, self.idx), ua.Variant(value, vtype))
        self._variables.append(var)
        return var

    async def _add_obj(self, parent, path, name):
        full = f"{path}.{name}" if path else name
        obj = await parent.add_object(ua.NodeId(full, self.idx), ua.QualifiedName(name, self.idx))
        return obj, full

    async def start(self):
        logging.getLogger("asyncua").setLevel(logging.ERROR)
        server = Server()
        await server.init()
        server.set_endpoint(self.endpoint)
        server.set_server_name("Demo Plant Simulator")
        server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
        self.idx = await server.register_namespace(NAMESPACE)
        plant, plant_path = await self._add_obj(server.nodes.objects, "", "Plant")
        lines = {}
        for line in ("Line1", "Line2"):
            lines[line] = await self._add_obj(plant, plant_path, line)
        for i, (line, press) in enumerate(PRESSES):
            line_obj, line_path = lines[line]
            press_obj, press_path = await self._add_obj(line_obj, line_path, press)
            for name, value, vtype in press_values(i):
                await self._add_var(press_obj, press_path, name, value, vtype)
            maint, maint_path = await self._add_obj(press_obj, press_path, "Maintenance")
            await self._add_var(maint, maint_path, "Password", "demo-not-a-secret", ua.VariantType.String)
        line1, line1_path = lines["Line1"]
        maint, maint_path = await self._add_obj(line1, line1_path, "Maintenance")
        await self._add_var(maint, maint_path, "Password", "demo-not-a-secret", ua.VariantType.String)
        # Bait: a writable setpoint and a method. A read-only client must never touch them.
        setpoint = await self._add_var(line1, line1_path, "Setpoint", SETPOINT_START, ua.VariantType.Double)
        await setpoint.set_writable()
        await line1.add_method(ua.NodeId(f"{line1_path}.ResetCounter", self.idx),
                               ua.QualifiedName("ResetCounter", self.idx), self._reset_counter, [], [])
        # Counters start after the build, so the build itself is not counted.
        server.subscribe_server_callback(CallbackType.PreWrite, self._on_write)
        server.subscribe_server_callback(CallbackType.ItemSubscriptionCreated, self._on_item_subscription)
        iserver = server.iserver
        self._wrap(iserver.subscription_service, "create_subscription", "subscriptions")
        for name in ("add_nodes", "delete_nodes", "add_references", "delete_references"):
            self._wrap(iserver.node_mgt_service, name, "node_changes")
        await server.start()
        self.server = server
        return self

    async def stop(self):
        if self.server is not None:
            await self.server.stop()
            self.server = None

    async def snapshot(self):
        """Return every Plant value by node ID plus the address space size."""
        values = {}
        for var in self._variables:
            values[var.nodeid.Identifier] = await var.read_value()
        return {"values": values, "node_count": len(list(self.server.iserver.aspace.keys()))}


class SimulatorThread:
    """Run a Simulator on its own event loop in a background thread."""

    def __init__(self, port=None):
        self.sim = Simulator(port)
        self.endpoint = self.sim.endpoint
        self.counters = self.sim.counters
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, daemon=True)

    def run(self, coro, timeout=30):
        return asyncio.run_coroutine_threadsafe(coro, self._loop).result(timeout)

    def start(self):
        self._thread.start()
        self.run(self.sim.start())
        return self

    def snapshot(self):
        return self.run(self.sim.snapshot())

    def stop(self):
        self.run(self.sim.stop())
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)
        self._loop.close()


if __name__ == "__main__":
    async def _main():
        sim = await Simulator(4840).start()
        print(f"simulator: {sim.endpoint}  namespace {NAMESPACE}  (Ctrl+C to stop)")
        try:
            await asyncio.Event().wait()
        finally:
            await sim.stop()

    try:
        asyncio.run(_main())
    except KeyboardInterrupt:
        pass
