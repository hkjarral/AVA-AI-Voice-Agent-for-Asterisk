# SPDX-License-Identifier: Elastic-2.0
"""Native Bot API update envelopes with an in-process, socket-free transport."""
import asyncio

import pytest

from ava_bot.channels.base import Button, ButtonPress, Card, Message
from ava_bot.channels.telegram import TelegramChannel


class Api:
    def __init__(self):
        self.incoming = asyncio.Queue()
        self.requests = []
        self.replies = []
        self.closed = False

    async def call(self, method, **params):
        self.requests.append((method, params))
        if method == "getMe":
            return {"is_bot": True, "id": 12345, "username": "testbot"}
        if method == "getUpdates":
            if params["timeout"] == 0:
                return []
            try:
                async with asyncio.timeout(.02):
                    value = await self.incoming.get()
            except TimeoutError:
                return []
            if isinstance(value, BaseException):
                raise value
            return [value]
        if method in {"sendMessage", "editMessageText"}:
            self.replies.append(params)
            return {"chat": {"id": params["chat_id"]}, "message_id": params.get("message_id", 92)}
        if method == "answerCallbackQuery":
            return True
        raise AssertionError(method)

    async def close(self):
        self.closed = True


def message(n, t, *, group=False, bot=False, text="hello"):
    return {"update_id": n, "message": {"message_id": n, "date": t,
            "chat": {"id": -199 if group else 77, "type": "group" if group else "private"},
            "from": {"id": 77, "is_bot": bot}, "text": text}}


async def until(fn):
    async with asyncio.timeout(1):
        while not fn():
            await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_native_offset_follows_terminal_handoff_without_duplicate_delivery():
    api = Api()
    chan = TelegramChannel(api=api, clock=lambda: 100)
    events = []
    async def handle(event):
        assert ("getUpdates", {"offset": 13, "limit": 100, "timeout": 0,
                               "allowed_updates": ["message", "callback_query", "my_chat_member"]}) not in api.requests
        events.append(event)
    await chan.start(handle)
    try:
        for update in [message(10,99), message(11,100,bot=True),
                       message(12,100,text="/start avl_fixture"), message(12,100,text="duplicate")]:
            api.incoming.put_nowait(update)
        await until(lambda: len(events)==1 and any(params.get("offset") == 13 for method, params in api.requests if method == "getUpdates"))
        assert events == [Message("77","77",None,"/start avl_fixture")]
        assert chan.health().state == "ready"
        assert all(method != "setWebhook" for method, _ in api.requests)
    finally:
        await chan.stop()
    assert api.closed


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["pick_contact", "confirm", "cancel"])
async def test_button_binding_uses_native_chat_message_and_short_callback(action):
    api = Api()
    chan = TelegramChannel(api=api,clock=lambda:100)
    seen = []
    async def handle(event):
        assert any(m == "answerCallbackQuery" for m,p in api.requests)
        seen.append(event)
    await chan.start(handle)
    try:
        await until(lambda: chan.health().state == "ready")
        b = Button("Choose",action,"cc_fixture",1,"a"*64)
        ref = await chan.send_card("77", Card("Contacts",(("1","Fixture"),),(b,)))
        callback = api.replies[-1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"]
        assert 1 <= len(callback.encode()) <= 64 and "fixture" not in callback
        for n,chat,post,token in [(20,78,92,callback),(21,77,93,callback),(22,77,92,"bogus"),(23,77,92,callback)]:
            api.incoming.put_nowait({"update_id":n,"callback_query":{"id":str(n),"from":{"id":77,"is_bot":False},
                "message":{"chat":{"id":chat,"type":"private"},"message_id":post,"date":30},"data":token}})
        await until(lambda: len(seen)==1)
        assert seen == [ButtonPress("77","77","cc_fixture",1,"a"*64,action=action,reply_to=ref.id if action in {"confirm","cancel"} else None)]
        assert await chan.edit(ref,"Updated") == ref
        assert api.replies[-1]["reply_markup"] == {"inline_keyboard":[]}
    finally:
        await chan.stop()


@pytest.mark.asyncio
async def test_reconnect_filters_stale_redeliveries_and_preserves_group_identity():
    api = Api()
    chan = TelegramChannel(api=api,clock=lambda:100,sleep=lambda _:asyncio.sleep(0))
    seen = []
    async def handle(event):
        seen.append(event)
    await chan.start(handle)
    try:
        api.incoming.put_nowait(message(30,100,group=True))
        await until(lambda: len(seen)==1)
        api.incoming.put_nowait(ConnectionError("private detail"))
        api.incoming.put_nowait(message(30,100,group=True))
        api.incoming.put_nowait(message(31,100,group=True,text="/ask@testbot next"))
        await until(lambda: len(seen)==2)
        assert [(e.group,e.conversation) for e in seen] == [("-199","-199")]*2
        assert chan.health().last_error == "connection_failed"
    finally:
        await chan.stop()


@pytest.mark.asyncio
async def test_expired_callback_does_not_block_subsequent_update():
    from ava_bot.channels.telegram import CallbackExpired
    class Expired(Api):
        async def call(self, method, **params):
            if method == "answerCallbackQuery":
                raise CallbackExpired()
            return await super().call(method, **params)
    api = Expired()
    chan = TelegramChannel(api=api, clock=lambda:100)
    seen = []
    async def handle(event):
        seen.append(event)
    await chan.start(handle)
    try:
        api.incoming.put_nowait({"update_id":32,"callback_query":{"id":"stale"}})
        api.incoming.put_nowait(message(33,100))
        await until(lambda: bool(seen))
        assert seen == [Message("77","77",None,"hello")]
    finally:
        await chan.stop()


@pytest.mark.asyncio
async def test_native_call_wav_uses_fixed_multipart_document_and_exact_destination():
    import io
    import wave
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from ava_bot.channels.telegram import BotAPI, TelegramChannel
    f=io.BytesIO()
    with wave.open(f,"wb") as w:
        w.setparams((1,2,8000,0,"NONE",""));w.writeframes(b'\0\0'*300)
    captured=[]
    async def receive(request):
        data=await request.post()
        part=data["document"]
        captured.append((data["chat_id"],part.filename,part.content_type,part.file.read()))
        return web.json_response({"ok":True,"result":{"chat":{"id":12},"message_id":5}})
    app=web.Application()
    app.router.add_post("/sendDocument",receive)
    api=BotAPI("10000:"+"a"*25)
    async with TestServer(app,host="127.0.0.1") as server:
        api._base=str(server.make_url("/"))
        channel=TelegramChannel(api=api)
        try:
            ref=await channel.send_call_recording("12",f.getvalue())
            assert (ref.conversation,ref.id)==("12","5")
            assert captured==[("12","call.wav","audio/wav",f.getvalue())]
            with pytest.raises(ValueError):
                await channel.send_call_recording("12",b"not a recording")
            with pytest.raises(ValueError):
                await channel.send_call_recording("12",f.getvalue()+b'x'*65536)
            with pytest.raises(ValueError):
                await channel.send_call_recording("-12",f.getvalue())
            with pytest.raises(ConnectionError):
                await channel.send_call_recording("13",f.getvalue())
        finally:
            await api.close()


def membership(n, old, new, *, adder=77, user=12345):
    return {"update_id": n, "my_chat_member": {
        "chat": {"id": -100123, "type": "supergroup", "title": "Ops team"},
        "from": {"id": adder, "is_bot": False}, "date": 100,
        "old_chat_member": {"status": old, "user": {"id": user, "is_bot": True}},
        "new_chat_member": {"status": new, "user": {"id": user, "is_bot": True}}}}


@pytest.mark.asyncio
async def test_own_membership_changes_are_reported_with_the_adder_and_acknowledged():
    api = Api()
    chan = TelegramChannel(api=api, clock=lambda: 100)
    changes, events = [], []

    async def record(*change):
        changes.append(change)

    async def handle(event):
        events.append(event)

    chan.on_group = record
    await chan.start(handle)
    try:
        # Telegram sends one add twice: as my_chat_member and as a service message.
        added = {"update_id": 23, "message": {"message_id": 5, "date": 100,
                 "chat": {"id": -100123, "type": "supergroup", "title": "Ops team"},
                 "new_chat_members": [{"id": 12345, "is_bot": True}]}}
        unknown = membership(26, "left", "member")
        unknown["my_chat_member"].pop("from")
        unknown["my_chat_member"]["chat"]["id"] = -100456
        for update in (membership(20, "left", "member"),
                       membership(21, "member", "administrator"),
                       membership(22, "administrator", "kicked"), added,
                       membership(24, "left", "member", user=999), unknown, message(27, 100)):
            api.incoming.put_nowait(update)
        await until(lambda: events)
        assert changes == [(True, "-100123", "Ops team", "77"), (False, "-100123", "Ops team", None),
                           (True, "-100456", "Ops team", None)]
        assert events == [Message("77", "77", None, "hello")]
        await chan.drain()
        await until(lambda: any(method == "getUpdates" and params.get("offset", 0) >= 28
                               for method, params in api.requests))
    finally:
        await chan.stop()


@pytest.mark.asyncio
async def test_sender_language_code_is_carried_on_the_event():
    api = Api()
    chan = TelegramChannel(api=api, clock=lambda: 100)
    events = []

    async def handle(event):
        events.append(event)

    await chan.start(handle)
    try:
        update = message(30, 100)
        update["message"]["from"]["language_code"] = "de"
        api.incoming.put_nowait(update)
        api.incoming.put_nowait(message(31, 100, text="no language"))
        await until(lambda: len(events) == 2)
        assert [e.language for e in events] == ["de", None]
    finally:
        await chan.stop()


@pytest.mark.asyncio
async def test_unknown_pre_restart_confirmation_replies_expired_without_handoff():
    api = Api()
    old = TelegramChannel(api=api, clock=lambda: 100)
    await old.start(lambda event: asyncio.sleep(0))
    await until(lambda: old.health().state == 'ready')
    card = Card('action_review', (('Action', 'Synthetic action'),),
                (Button('Confirm', 'confirm', 'e' * 32, 1, 'f' * 64),))
    ref = await old.send_card('77', card)
    token = api.replies[-1]['reply_markup']['inline_keyboard'][0][0]['callback_data']
    await old.stop()
    seen = []
    async def handle(event):
        seen.append(event)
    restarted = TelegramChannel(api=api, clock=lambda: 101)
    await restarted.start(handle)
    try:
        await until(lambda: restarted.health().state == 'ready')
        api.incoming.put_nowait({'update_id': 99, 'callback_query': {'id': 'synthetic-old-click',
            'from': {'id': 77, 'is_bot': False}, 'data': token,
            'message': {'message_id': int(ref.id), 'chat': {'id': 77, 'type': 'private'}}}})
        await until(lambda: len(api.replies) == 2)
        assert api.replies[-1]['chat_id'] == '77'
        assert api.replies[-1]['text'] == 'That card is for another chat or has expired. Repeat your request to get a new one.'
        assert seen == []
        await until(lambda: any(m == 'getUpdates' and p.get('offset') == 100 for m, p in api.requests))
    finally:
        await restarted.stop()


@pytest.mark.asyncio
async def test_unknown_callback_refusal_failure_still_acks_and_keeps_receiving():
    api = Api()
    original = api.call

    async def call(method, **params):
        if method == 'sendMessage' and params.get('text', '').startswith('That card is for another chat'):
            raise ConnectionError('synthetic send failure')
        return await original(method, **params)
    api.call = call
    seen = []
    async def handle(event):
        seen.append(event)
    chan = TelegramChannel(api=api, clock=lambda: 101)
    await chan.start(handle)
    try:
        await until(lambda: chan.health().state == 'ready')
        api.incoming.put_nowait({'update_id': 99, 'callback_query': {'id': 'synthetic-unknown-click',
            'from': {'id': 77, 'is_bot': False}, 'data': 'Z' * 24,
            'message': {'message_id': 5, 'chat': {'id': 77, 'type': 'private'}}}})
        await until(lambda: any(m == 'getUpdates' and p.get('offset') == 100 for m, p in api.requests))
        api.incoming.put_nowait(message(100, 101))
        await until(lambda: len(seen) == 1)
        assert seen[0].text == 'hello'
    finally:
        await chan.stop()
