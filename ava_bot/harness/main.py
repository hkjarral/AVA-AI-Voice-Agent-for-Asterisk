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

DEFAULT_LISTEN = "172.31.248.2:3010"


def package_listen():
    return f"{os.getenv('AVA_CHAT_BOT_PEER_IP', '172.31.248.2').strip()}:3010"


def parse_listen(value):
    host, sep, port = (value or package_listen()).rpartition(":")
    if not sep:
        raise ValueError("invalid_listen")
    address = ipaddress.IPv4Address(host)
    port = int(port)
    if not 1 <= port <= 65535 or address.is_unspecified:
        raise ValueError("invalid_listen")
    return str(address), port


async def run(stop, *, key=None, store=None, core=None, verifier=None, listen=None, on_agent=None):
    if os.getenv("AVA_AGENT_ENABLED", "true").strip().lower() not in {"true", "1", "yes", "on"}:
        await stop.wait()
        return
    # Own resources from their first successful acquisition, including setup failure.
    key = key or AgentKey()
    runner = agent = None
    try:
        await asyncio.to_thread(key.ensure)
        store = store or await asyncio.to_thread(Store, STATE / "agent.db")
        core = core or CoreClient(key)
        agent = Agent(key, store, core)
        if on_agent is not None:
            on_agent(agent)
        host, port = parse_listen(listen or package_listen())
        runner = web.AppRunner(make_app(agent, verifier or RequestVerifier(TrustStore())), access_log=None)
        await runner.setup()
        await web.TCPSite(runner, host, port).start()
        await agent.run(stop)
    finally:
        async def cleanup():
            if agent is not None:
                agent.status = "stopping"
                await agent.cleanup()
            if runner is not None:
                await runner.cleanup()
            if agent is not None:
                await agent.store.settle()
            if store is not None:
                await asyncio.to_thread(store.close)
            if core is not None:
                await core.close()

        # A stuck task/thread must never coexist with a new generation.
        task = asyncio.create_task(cleanup())
        elapsed = (asyncio.get_running_loop().time() - agent.cleanup_started
                   if agent is not None and agent.cleanup_started is not None else 0)
        done, _ = await asyncio.wait({task}, timeout=max(0, 30 - elapsed))
        if not done:
            os._exit(1)
        try:
            task.result()
        except BaseException:
            os._exit(1)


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
