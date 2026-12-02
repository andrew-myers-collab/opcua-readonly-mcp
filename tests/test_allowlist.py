import unittest
from types import SimpleNamespace

from opcua_readonly_mcp.allowlist import NS0_URI, Policy
from tests.simcase import SimCase
from tests.support import NAMESPACES, P, error_text, result

ALLOW = ["nsu=urn:demo:plant;s=Plant", "nsu=urn:demo:plant;s=Plant.*"]
DENY = ["nsu=urn:demo:plant;s=Plant.*.Maintenance*"]


def policy(allow=ALLOW, deny=DENY):
    s = SimpleNamespace(allow=allow, deny=deny, roots=["nsu=urn:demo:plant;s=Plant"])
    return Policy.resolve(s, NAMESPACES)


class PolicyTests(unittest.TestCase):
    def test_allow_match(self):
        p = policy()
        self.assertTrue(p.allowed(p.lookup("ns=2;s=Plant.Line1.Press1.Temperature")))
        self.assertFalse(p.allowed(p.lookup("ns=2;s=Other.Tag")))

    def test_deny_wins(self):
        p = policy()
        self.assertFalse(p.allowed(p.lookup("ns=2;s=Plant.Line1.Press1.Maintenance.Password")))
        self.assertFalse(p.allowed(p.lookup("ns=2;s=Plant.Line1.Maintenance")))

    def test_namespace0_denied_unless_explicit(self):
        p = policy(allow=ALLOW + ["nsu=urn:demo:plant;i=*"])
        self.assertFalse(p.allowed(p.lookup("i=2253")))
        self.assertFalse(p.allowed(p.lookup("ns=0;i=2256")))
        p2 = policy(allow=ALLOW + [f"nsu={NS0_URI};i=2256"])
        self.assertTrue(p2.allowed(p2.lookup("i=2256")))
        self.assertFalse(p2.allowed(p2.lookup("i=2253")))

    def test_star_in_caller_id_is_literal(self):
        p = policy(allow=["nsu=urn:demo:plant;s=Plant", "nsu=urn:demo:plant;s=Plant.Line1"], deny=[])
        self.assertFalse(p.allowed(p.lookup("ns=2;s=Plant.Line*")))
        self.assertFalse(p.allowed(p.lookup("ns=2;s=*")))
        self.assertEqual(p.lookup("ns=2;s=Plant.*").ident, "Plant.*")

    def test_ns_and_nsu_forms_give_same_answer(self):
        p = policy()
        for tail in ("s=Plant.Line1", "s=Plant.Line1.Maintenance.Password", "s=Other", "i=5"):
            a, b = p.lookup(f"ns=2;{tail}"), p.lookup(f"nsu=urn:demo:plant;{tail}")
            self.assertEqual(a, b)
            self.assertEqual(p.allowed(a), p.allowed(b))


class BrowseFilterTests(SimCase):
    async def test_browse_hides_children(self):
        data = result(await self.call("browse", {"node_id": f"{P}.Line1"}))
        names = {c["display_name"] for c in data["children"]}
        self.assertEqual(names, {"Press1", "Press2", "Setpoint", "ResetCounter"})
        self.assertNotIn("Maintenance", names)

    async def test_hidden_count(self):
        data = result(await self.call("browse", {"node_id": f"{P}.Line1.Press1"}))
        self.assertEqual(data["hidden"], 1)
        self.assertEqual(len(data["children"]), 6)

    async def test_missing_and_denied_give_same_message(self):
        def own_text(res, node_id):
            # Drop the SDK prefix "Error executing tool <name>: " and the node ID.
            text = error_text(res)
            return text[text.index("Access denied:"):].replace(node_id, "<id>")

        cases = {
            "denied": f"{P}.Line1.Maintenance.Password",
            "missing": f"{P}.Line9.NoSuchTag",
            "star": f"{P}.Line1.Press1.*",
            "unknown_ns": "nsu=urn:not:here;s=Plant",
        }
        texts = {k: own_text(await self.call("read_values", {"node_ids": [v]}), v) for k, v in cases.items()}
        for k in ("denied", "missing"):
            texts[f"browse_{k}"] = own_text(await self.call("browse", {"node_id": cases[k]}), cases[k])
        self.assertEqual(len(set(texts.values())), 1, texts)


if __name__ == "__main__":
    unittest.main()
