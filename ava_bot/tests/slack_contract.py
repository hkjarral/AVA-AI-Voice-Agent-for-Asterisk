# SPDX-License-Identifier: Elastic-2.0
"""Scripted Slack frames for the same transport contract as Telegram and fake."""

from collections import deque

from ava_bot.channels.base import ButtonPress, SentRef
from ava_bot.channels.fake import FakePeer
from ava_bot.channels.slack import SlackChannel, SlackInstallation

INSTALL = SlackInstallation("T123", "A123", "U999")
PROOF = "contract installation verification"


class Response(dict):
    headers = {
        "x-oauth-scopes": "chat:write,app_mentions:read,im:history,users:read,"
        "channels:read,groups:read,channels:history,groups:history"
    }


class NativeAPI(FakePeer):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.headers = deque()
        self.ids = {}
        self.cards = {}
        self.messages = []

    async def auth_test(self):
        await super().connect()
        return Response(ok=True, team_id="T123", user_id="U999", bot_id="B12")

    def message(self, key, at, room, user, text, bot=False):
        group = room.startswith("C")
        event = {
            "type": "app_mention" if group else "message",
            "channel": room,
            "user": user,
            "channel_type": "channel" if group else "im",
            "ts": f"{at:.6f}",
            "text": text,
        }
        if bot:
            event["bot_id"] = "B456"
        return {
            "type": "events_api",
            "envelope_id": key,
            "payload": {
                "type": "event_callback",
                "event_id": "Ev" + key,
                "event_time": int(at),
                "authorizations": [
                    {
                        "team_id": "T123",
                        "user_id": "U999",
                        "is_bot": True,
                        "is_enterprise_install": False,
                    }
                ],
                "team_id": "T123",
                "api_app_id": "A123",
                "event": event,
            },
        }

    async def connect(self):
        self.headers.append({"type": "hello", "connection_info": {"app_id": "A123"}})
        self.headers.append(self.message("proof", self.clock[0], "D999", "U111", PROOF))

    async def receive(self):
        if self.headers:
            return self.headers.popleft()
        value = await self._incoming.get()
        if value is None:
            raise ConnectionError
        return value

    async def ack(self, key):
        if key != "proof":
            self.acks.append(key)

    def offer(self, key, t, bot, event):
        if isinstance(event, ButtonPress):
            ref, button = self.cards[event.conversation]
            frame = {
                "type": "interactive",
                "envelope_id": key,
                "payload": {
                    "type": "block_actions",
                    "api_app_id": "A123",
                    "team": {"id": "T123"},
                    "user": {"id": event.user, "team_id": "T123"},
                    "channel": {"id": event.conversation},
                    "container": {
                        "type": "message",
                        "channel_id": event.conversation,
                        "message_ts": ref.id,
                    },
                    "message": {"ts": ref.id, "bot_id": "B12"},
                    "actions": [
                        {
                            "type": "button",
                            "action_id": button["action_id"],
                            "value": button["value"],
                            "action_ts": f"{t:.6f}",
                        }
                    ],
                },
            }
        else:
            frame = self.message(key, t, event.conversation, event.user, event.text, bot)
        self._incoming.put_nowait(frame)

    async def chat_postMessage(self, **params):
        room = params["channel"]
        self.sent.append((room, params["text"]))
        ref = SentRef(room, f"{len(self.sent)}.000000")
        self.messages.append(params)
        for block in params["blocks"]:
            if block["type"] == "actions":
                self.cards[room] = (ref, block["elements"][0])
        return Response(ok=True, channel=room, ts=ref.id)

    async def chat_update(self, **params):
        ref = SentRef(params["channel"], params["ts"])
        self.edits.append((ref, params["text"]))
        return Response(ok=True, channel=ref.conversation, ts=ref.id)


def slack_harness(clock):
    api = NativeAPI(clock)
    channel = SlackChannel(
        installation=INSTALL, clients=lambda: (api, api), clock=lambda: clock[0], sleep=api.sleep
    )
    start = channel.start

    async def start_with_proof(on_event):
        async def handle(event):
            if getattr(event, "text", None) != PROOF:
                await on_event(event)

        await start(handle)

    channel.start = start_with_proof
    return channel, api
