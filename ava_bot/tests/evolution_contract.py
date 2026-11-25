# SPDX-License-Identifier: Elastic-2.0
"""Script Evolution's native message frames and authenticated REST responses in memory."""

from ava_bot.channels.base import ButtonPress
from ava_bot.channels.evolution import BAILEYS, EvolutionChannel
from ava_bot.channels.fake import FakePeer


class EvolutionDriver(FakePeer):
    instance_id = "00000000-0000-4000-8000-000000000001"

    async def request(self, method, path, **options):
        if path == "/instance/fetchInstances":
            assert method == "GET" and options["params"]["instanceName"] == "contract"
            return [
                {
                    "name": "contract",
                    "id": self.instance_id,
                    "integration": BAILEYS,
                    "ownerJid": "15550001001@s.whatsapp.net",
                }
            ]
        assert method == "POST" and path == "/message/sendText/contract"
        body = options["json"]
        result = await self.send(body["number"], body["text"])
        return {"key": {"remoteJid": result.conversation, "fromMe": True, "id": result.id}}

    def offer(self, key, when, bot, event):
        text = "1" if isinstance(event, ButtonPress) else event.text
        msg = {"text": text}
        if event.reply_to:
            msg["contextInfo"] = {"stanzaId": event.reply_to}
        self._incoming.put_nowait(
            (
                "messages.upsert",
                {
                    "event": "messages.upsert",
                    "instance": "contract",
                    "data": {
                        "instanceId": self.instance_id,
                        "key": {"id": key, "remoteJid": event.conversation, "fromMe": bot},
                        "message": {"extendedTextMessage": msg},
                        "messageTimestamp": when,
                    },
                },
            )
        )

    async def get(self):
        # Evolution Socket.IO emits server notifications without an application ACK.
        # The check shared with ACK-based protocols tracks when our receiver dequeued a frame.
        frame = await self._incoming.get()
        if frame is None:
            return "disconnect", None
        self.acks.append(frame[1]["data"]["key"]["id"])
        return frame


def evolution_harness(clock):
    driver = EvolutionDriver()
    channel = EvolutionChannel(
        url="http://127.0.0.1",
        instance="contract",
        mode=BAILEYS,
        sending_number="15550001001",
        api_key="test-only",
        clock=lambda: clock[0],
        sleep=driver.sleep,
    )
    peer = channel._peer

    async def connect():
        await driver.connect()
        peer.queue = driver
        await peer._connected()

    async def close():
        await driver.close()
        peer.verified = None
        peer.choices.clear()

    peer.connect, peer.close, peer._request = connect, close, driver.request
    return channel, driver
