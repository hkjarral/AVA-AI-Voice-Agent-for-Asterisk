# SPDX-License-Identifier: Elastic-2.0
"""Start the agent: key, store, signed server on AVA_AGENT_LISTEN, then bootstrap with Core."""

import asyncio
import ipaddress
import logging
import os
import signal

from aiohttp import web

from .agent import Agent
from .core_client import CoreClient
from .server import make_app
from .signing import STATE, AgentKey, RequestVerifier, TrustStore
from .store import Store

DEFAULT_LISTEN = "172.31.248.3:3010"


def parse_listen(value):
    host, sep, port = (value or DEFAULT_LISTEN).rpartition(":")
    if not sep:
        raise ValueError("invalid_listen")
    address = ipaddress.IPv4Address(host)
    port = int(port)
    if not 1 <= port <= 65535 or address.is_unspecified:
        raise ValueError("invalid_listen")
    return str(address), port


async def run(stop, *, key=None, store=None, core=None, verifier=None, listen=None):
    if os.getenv("AVA_AGENT_ENABLED", "true").strip().lower() not in {"true", "1", "yes", "on"}:
        await stop.wait()
        return
    key = key or AgentKey()
    await asyncio.to_thread(key.ensure)
    store = store or await asyncio.to_thread(Store, STATE / "agent.db")
    core = core or CoreClient(key)
    agent = Agent(key, store, core)
    host, port = parse_listen(listen or os.getenv("AVA_AGENT_LISTEN"))
    runner = web.AppRunner(make_app(agent, verifier or RequestVerifier(TrustStore())), access_log=None)
    await runner.setup()
    await web.TCPSite(runner, host, port).start()
    try:
        await agent.run(stop)
    finally:
        await runner.cleanup()
        await core.close()
        await asyncio.to_thread(store.close)


async def _main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(signum, stop.set)
    await run(stop)


def main():
    asyncio.run(_main())


if __name__ == "__main__":
    main()
