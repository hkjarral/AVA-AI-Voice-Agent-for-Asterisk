# SPDX-License-Identifier: Elastic-2.0
"""One Slack SDK socket per authenticated connection, with bounded ordered reads."""

import asyncio
import json
import logging


def sdk_clients(app_token, bot_token):
    from slack_sdk.socket_mode.aiohttp import SocketModeClient
    from slack_sdk.socket_mode.response import SocketModeResponse
    from slack_sdk.web.async_client import AsyncWebClient

    # The SDK's debug traces include complete event bodies and WebSocket URLs.
    logger = logging.Logger("ava_bot.slack_transport")
    logger.disabled = True
    web = AsyncWebClient(token=bot_token, timeout=10, retry_handlers=[], logger=logger)

    class OrderedSocket(SocketModeClient):
        def __init__(self):
            self.frames = asyncio.Queue(maxsize=64)
            super().__init__(
                app_token=app_token, web_client=web, logger=logger, auto_reconnect_enabled=False
            )

        async def enqueue_message(self, message):
            # The default SDK dispatch starts one asynchronous task per frame and
            # reconnects on 'disconnect'. Our owner rechecks identity on each socket.
            if len(message) > 256 * 1024:
                await self.frames.put(None)
                return
            try:
                frame = json.loads(message)
            except (ValueError, RecursionError):
                frame = None
            await self.frames.put(frame)

        async def receive(self):
            while True:
                try:
                    frame = await asyncio.wait_for(self.frames.get(), timeout=2)
                except TimeoutError:
                    if await self.is_connected():
                        continue
                    raise ConnectionError("slack_disconnected") from None
                if not isinstance(frame, dict) or frame.get("type") == "disconnect":
                    raise ConnectionError("slack_disconnected")
                return frame

        async def ack(self, envelope_id):
            await self.send_socket_mode_response(SocketModeResponse(envelope_id=envelope_id))

    return web, OrderedSocket()
