import json
import os
import subprocess
import sys
import tempfile
import unittest

from opcua_readonly_mcp import config
from opcua_readonly_mcp.allowlist import Policy
from opcua_readonly_mcp.config import ConfigError
from simulator.sim_server import SimulatorThread
from tests.support import NAMESPACES, ROOT, demo_dict


def settings(**overrides):
    data = demo_dict()
    data.update(overrides)
    return config.from_dict(data)


class ConfigTests(unittest.TestCase):
    def assert_code(self, code, fn):
        with self.assertRaises(ConfigError) as ctx:
            fn()
        self.assertEqual(ctx.exception.code, code)

    def test_cfg001_unknown_key(self):
        self.assert_code("CFG001", lambda: settings(write_enabled=True))

    def test_cfg002_bad_pattern(self):
        s = settings(allow=["ns=2;s=Plant*"])
        self.assert_code("CFG002", lambda: Policy.resolve(s, NAMESPACES))
        self.assert_code("CFG002", lambda: Policy.resolve(settings(roots=["ns=2;x=Plant"]), NAMESPACES))

    def test_cfg003_unknown_namespace_uri(self):
        s = settings(allow=["nsu=urn:other:site;s=Plant*"])
        self.assert_code("CFG003", lambda: Policy.resolve(s, NAMESPACES))

    def test_cfg004_limit_not_positive_integer(self):
        self.assert_code("CFG004", lambda: settings(rate_per_minute=0))
        self.assert_code("CFG004", lambda: settings(timeout_s="5"))
        self.assert_code("CFG004", lambda: settings(max_nodes_per_read=True))

    def test_cfg005_root_not_allowed(self):
        s = settings(roots=["nsu=urn:demo:plant;s=Plant.Line1.Maintenance"])
        self.assert_code("CFG005", lambda: Policy.resolve(s, NAMESPACES))

    def test_nsu_resolves_to_index(self):
        policy = Policy.resolve(settings(), NAMESPACES)
        ref = policy.lookup("nsu=urn:demo:plant;s=Plant.Line1")
        self.assertEqual(ref.ns, 2)
        self.assertEqual(policy.canonical(ref), "nsu=urn:demo:plant;s=Plant.Line1")


class CheckCommandTests(unittest.TestCase):
    """--check exits 0 on a good config and 2 on a config error."""

    def run_check(self, path):
        return subprocess.run([sys.executable, "-m", "opcua_readonly_mcp", "--config", path, "--check"],
                              cwd=ROOT, capture_output=True, text=True, timeout=60)

    def test_check_ok_and_config_error(self):
        sim = SimulatorThread().start()
        try:
            with tempfile.TemporaryDirectory() as tmp:
                good = os.path.join(tmp, "good.json")
                bad = os.path.join(tmp, "bad.json")
                data = demo_dict()
                data.update(endpoint=sim.endpoint, audit_log=os.path.join(tmp, "a.log"))
                with open(good, "w", encoding="utf-8") as f:
                    f.write(json.dumps(data))
                data["allow"] = ["nsu=urn:missing;s=*"]
                with open(bad, "w", encoding="utf-8") as f:
                    f.write(json.dumps(data))
                ok = self.run_check(good)
                self.assertEqual(ok.returncode, 0, ok.stderr)
                self.assertIn("urn:demo:plant", ok.stdout)
                err = self.run_check(bad)
                self.assertEqual(err.returncode, 2)
                self.assertIn("CFG003", err.stderr)
        finally:
            sim.stop()

    def test_check_connect_error_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "c.json")
            data = demo_dict()
            data.update(endpoint="opc.tcp://127.0.0.1:1/demo/", timeout_s=2)
            with open(path, "w", encoding="utf-8") as f:
                f.write(json.dumps(data))
            self.assertEqual(self.run_check(path).returncode, 2)


if __name__ == "__main__":
    unittest.main()
