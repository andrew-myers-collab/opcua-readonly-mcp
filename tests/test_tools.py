import base64
import json
import unittest
from datetime import datetime, timedelta, timezone

from mcp import Client

from opcua_readonly_mcp.limits import to_json
from tests.simcase import SimCase
from tests.support import P, error_text, result

PRESS1 = f"{P}.Line1.Press1"


class ToolTests(SimCase):
    async def test_server_info(self):
        data = result(await self.call("server_info"))
        self.assertEqual(data["server_state"], "Running")
        self.assertEqual(len(data["namespaces"]), 3)
        self.assertIn("urn:demo:plant", data["namespaces"])
        self.assertEqual(data["endpoint"], self.sim.endpoint)
        self.assertEqual(data["deny"], ["nsu=urn:demo:plant;s=Plant.*.Maintenance*"])
        self.assertTrue(data["current_time"].endswith("Z"))

    async def test_browse(self):
        data = result(await self.call("browse", {"node_id": "nsu=urn:demo:plant;s=Plant"}))
        self.assertEqual(data["node_id"], "nsu=urn:demo:plant;s=Plant")
        self.assertEqual([c["node_id"] for c in data["children"]],
                         ["nsu=urn:demo:plant;s=Plant.Line1", "nsu=urn:demo:plant;s=Plant.Line2"])
        self.assertEqual(data["children"][0]["node_class"], "Object")
        self.assertEqual(data["hidden"], 0)
        limited = result(await self.call("browse", {"node_id": f"{PRESS1}", "max_results": 2}))
        self.assertEqual(len(limited["children"]), 2)
        self.assertTrue(limited["truncated"])

    async def test_read_values(self):
        ids = [f"{PRESS1}.{n}" for n in ("Temperature", "Running", "CycleCount", "State")]
        rows = result(await self.call("read_values", {"node_ids": ids}))
        self.assertEqual([r["value"] for r in rows], [20.0, True, 1200, "AUTO"])
        self.assertEqual([r["data_type"] for r in rows], ["Double", "Boolean", "UInt32", "String"])
        self.assertTrue(all(r["status"] == "Good" for r in rows))
        self.assertEqual(rows[0]["node_id"], "nsu=urn:demo:plant;s=Plant.Line1.Press1.Temperature")
        temps = result(await self.call("read_values", {"node_ids": [f"{P}.Line2.Press2.Temperature"]}))
        self.assertEqual(temps[0]["value"], 21.5)

    async def test_read_attributes(self):
        data = result(await self.call("read_attributes", {
            "node_id": f"{P}.Line1.Setpoint",
            "attributes": ["DisplayName", "NodeClass", "DataType", "ValueRank", "AccessLevel"]}))
        attrs = data["attributes"]
        self.assertEqual(attrs["DisplayName"], "Setpoint")
        self.assertEqual(attrs["NodeClass"], "Variable")
        self.assertEqual(attrs["DataType"], "i=11")
        self.assertEqual(attrs["ValueRank"], -1)
        self.assertEqual(attrs["AccessLevel"] & 2, 2)  # The bait is writable on the server.

    async def test_req001_too_many_nodes(self):
        ids = [f"{PRESS1}.Temperature"] * 51
        self.assertIn("Bad request: REQ001", error_text(await self.call("read_values", {"node_ids": ids})))
        self.assertIn("Bad request: REQ001", error_text(await self.call("read_values", {"node_ids": []})))

    async def test_req002_max_results_range(self):
        for bad in (0, 201, -1):
            text = error_text(await self.call("browse", {"node_id": f"{P}", "max_results": bad}))
            self.assertIn("Bad request: REQ002", text)

    async def test_req003_bad_node_id(self):
        for bad in ("ns=2;x=Plant", "Plant.Line1", "ns=2;i=notanumber", "ns=2;g=not-a-guid", ""):
            text = error_text(await self.call("read_values", {"node_ids": [bad]}))
            self.assertIn("Bad request: REQ003", text)

    async def test_req004_attribute_not_in_set(self):
        for bad in (["Value"], ["BrowseName"], ["DisplayName", "Executable"], []):
            text = error_text(await self.call("read_attributes", {"node_id": f"{P}", "attributes": bad}))
            self.assertIn("Bad request: REQ004", text)

    async def test_truncation_of_string_and_array(self):
        rows = result(await self.call("read_values", {"node_ids": [f"{PRESS1}.Recipe", f"{PRESS1}.Profile"]}))
        recipe, profile = rows
        self.assertEqual(len(recipe["value"]), 4096)
        self.assertTrue(recipe["truncated"])
        self.assertEqual(len(profile["value"]), 1000)
        self.assertTrue(profile["truncated"])
        self.assertEqual(profile["value"][:3], [0.0, 0.1, 0.2])

    async def test_resource_allowlist(self):
        async with Client(self.mcp) as client:
            res = await client.read_resource("opcua://allowlist")
        data = json.loads(res.contents[0].text)
        self.assertEqual(data["allow"], self.settings.allow)
        self.assertEqual(data["deny"], self.settings.deny)


class EncodingTests(unittest.TestCase):
    def test_datetime_and_bytestring(self):
        aware = datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone(timedelta(hours=2)))
        self.assertEqual(to_json(aware, 100, 10), ("2026-03-04T03:06:07Z", False))
        self.assertEqual(to_json(datetime(2026, 1, 1), 100, 10), ("2026-01-01T00:00:00Z", False))
        raw = b"\x00\x01DEMO\xff"
        self.assertEqual(to_json(raw, 100, 10), (base64.b64encode(raw).decode(), False))
        data, cut = to_json(b"x" * 300, 8, 10)
        self.assertEqual((len(data), cut), (8, True))

    def test_unknown_structure_is_capped(self):
        class Demo:
            def __str__(self):
                return "Z" * 50
        self.assertEqual(to_json(Demo(), 10, 10), ({"type": "Demo", "repr": "Z" * 10}, True))


if __name__ == "__main__":
    unittest.main()
