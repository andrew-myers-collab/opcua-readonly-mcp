"""Run: python -m opcua_readonly_mcp --config CONFIG.json [--check]"""

import argparse
import asyncio
import json
import logging
import sys

from . import config
from .allowlist import Policy
from .server import build_server, public_endpoint
from .uaread import UaGateway, UaGatewayError


async def _start(settings):
    """Connect and resolve namespaces. Return (gateway, policy)."""
    gateway = UaGateway(settings.endpoint, settings.security, settings.timeout_s)
    await asyncio.wait_for(gateway.connect(), settings.timeout_s)
    namespaces = await asyncio.wait_for(gateway.namespace_array(), settings.timeout_s)
    return gateway, Policy.resolve(settings, namespaces)


async def _check(settings):
    gateway, policy = await _start(settings)
    try:
        print(json.dumps({"endpoint": public_endpoint(settings.endpoint), "namespaces": policy.namespaces,
                          "roots": settings.roots, **policy.as_dict()}, indent=2))
    finally:
        await gateway.close()


async def _serve(settings):
    gateway, _ = await _start(settings)
    try:
        await build_server(settings, ua=gateway).run_stdio_async()
    finally:
        await gateway.close()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="opcua_readonly_mcp", description="Read-only OPC UA MCP server (stdio).")
    parser.add_argument("--config", required=True, help="path to the JSON config file")
    parser.add_argument("--check", action="store_true", help="connect, resolve namespaces, print the allowlist, exit")
    args = parser.parse_args(argv)
    # Keep asyncua info logs off stderr; stdout carries the MCP protocol.
    logging.getLogger("asyncua").setLevel(logging.WARNING)
    try:
        settings = config.load(args.config)
        asyncio.run(_check(settings) if args.check else _serve(settings))
    except config.ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2
    except (UaGatewayError, TimeoutError, OSError) as exc:
        print(f"connect error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
