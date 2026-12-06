# SPDX-License-Identifier: Elastic-2.0
"""Scripted Telegram API for the channel-independent delivery contract."""
import asyncio

from ava_bot.channels.base import ButtonPress, SentRef
from ava_bot.channels.fake import FakePeer
from ava_bot.channels.telegram import TelegramChannel


class NativeAPI(FakePeer):
    def __init__(self):
        super().__init__()
        self.ids = {}
        self.retained = {}
        self.ack_ids = set()
        self.messages = []
        self.keyboards = {}

    def offer(self, key, occurred_at, from_bot, event):
        uid = self.ids.setdefault(key, len(self.ids) + 100)
        chat = {"id": int(event.conversation), "type": "group" if event.group else "private"}
        sender = {"id": int(event.user), "is_bot": from_bot}
        if isinstance(event, ButtonPress):
            post, keyboard = self.keyboards[event.conversation]
            cb = keyboard["inline_keyboard"][0][0]["callback_data"]
            obj = {"callback_query":{"id":str(uid),"from":sender,"data":cb,"message":{"message_id":post,"chat":chat}}}
        else:
            msg = {"message_id":uid,"date":occurred_at,"chat":chat,"from":sender,"text":event.text}
            if event.reply_to:
                msg["reply_to_message"] = {"message_id":int(event.reply_to)}
            obj = {"message":msg}
        self._incoming.put_nowait((key, {"update_id":uid, **obj}))

    async def call(self, method, **params):
        if method == "getMe":
            await self.connect()
            return {"is_bot":True, "id":12345}
        if method == "getUpdates":
            incoming = []
            while not self._incoming.empty():
                incoming.append(self._incoming.get_nowait())
            if not incoming and not self.retained and params["timeout"]:
                try:
                    async with asyncio.timeout(.02):
                        incoming.append(await self._incoming.get())
                except TimeoutError:
                    pass
            for item in incoming:
                if item is None:
                    raise ConnectionError
                key, native = item
                uid = native["update_id"]
                if uid not in self.ack_ids:
                    self.retained[uid] = (key, native)
            offset = params.get("offset", 0)
            for uid in sorted(list(self.retained)):
                if uid < offset:
                    self.acks.append(self.retained.pop(uid)[0])
                    self.ack_ids.add(uid)
            return [self.retained[uid][1] for uid in sorted(self.retained)][:params["limit"]]
        if method == "answerCallbackQuery":
            return True
        room = params["chat_id"]
        post = params.get("message_id", len(self.sent) + 1)
        if method == "sendMessage":
            self.sent.append((room, params["text"]))
        elif method == "editMessageText":
            self.edits.append((SentRef(room, str(post)), params["text"]))
        else:
            raise AssertionError(method)
        self.messages.append(params)
        if params.get("reply_markup"):
            self.keyboards[room] = post, params["reply_markup"]
        return {"chat":{"id":int(room)},"message_id":post}


def telegram_harness(clock):
    api = NativeAPI()
    channel = TelegramChannel(api=api, clock=lambda:clock[0], sleep=api.sleep)
    return channel, api
