"""Shared test helpers: settings, a stub gateway, and tool-call helpers."""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone

from opcua_readonly_mcp import config
from opcua_readonly_mcp.uaread import UaGatewayError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO_CONFIG = os.path.join(ROOT, "config", "demo.json")
NAMESPACES = ["http://opcfoundation.org/UA/", "urn:freeopcua:python:server", "urn:demo:plant"]
P = "ns=2;s=Plant"

logging.getLogger("mcp").setLevel(logging.CRITICAL)
logging.getLogger("asyncua").setLevel(logging.CRITICAL)


def demo_dict():
    with open(DEMO_CONFIG, encoding="utf-8") as f:
        return json.load(f)


def make_settings(endpoint, audit_path, **overrides):
    data = demo_dict()
    data.update(endpoint=endpoint, audit_log=audit_path)
    data.update(overrides)
    return config.from_dict(data)


def result(res):
    """Return the structured result of a successful tool call."""
    assert not res.is_error, res.content[0].text
    data = res.structured_content
    if isinstance(data, dict) and set(data) == {"result"}:
        return data["result"]
    return data


def error_text(res):
    assert res.is_error, "expected an error"
    return res.content[0].text


def audit_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class StubGateway:
    """Gateway stand-in with no network. Optional sleep or error on read."""

    def __init__(self, sleep=0.0, fail=False):
        self.sleep = sleep
        self.fail = fail
        self.reads = 0

    async def connect(self):
        pass

    async def close(self):
        pass

    async def namespace_array(self):
        return list(NAMESPACES)

    async def browse(self, ref):
        return "Good", []

    async def read(self, items):
        self.reads += 1
        if self.sleep:
            await asyncio.sleep(self.sleep)
        if self.fail:
            raise UaGatewayError("BadCommunicationError: stub")
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        rows = []
        for ref, attr in items:
            value = {"State": "Running", "CurrentTime": now} if ref.ns == 0 else "SECRET-VALUE-42"
            rows.append({"value": value, "data_type": "String", "status": "Good",
                         "source_timestamp": now, "server_timestamp": now})
        return rows
