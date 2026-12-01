# SPDX-License-Identifier: Elastic-2.0
import asyncio
from dataclasses import dataclass
from types import SimpleNamespace

import pytest

from ava_bot.channels.base import ChannelHealth, Message, SentRef
from ava_bot.runtime import Runtime

TELEGRAM = {"token": "fixture"}
SLACK = {
    "generation": 7,
    "team_id": "T123",
    "app_id": "A123",
    "bot_user_id": "U123",
    "app_token": "xapp-test",
    "bot_token": "xoxb-test",
}
EVOLUTION = {
    "generation": 8,
    "mode": "WHATSAPP-BUSINESS",
    "url": "https://example.invalid",
    "api_key": "fixture",
    "instance": "fixture",
    "sending_number": "5551001",
}


class Core:
    def __init__(self):
        self.channels = {"telegram": TELEGRAM, "slack": SLACK, "whatsapp": EVOLUTION}
        self.posts = []
        self.scope = {"telegram": "a" * 32, "slack": "b" * 32, "whatsapp": "c" * 32}
        self.first = None

    async def post(self, path, payload):
        self.posts.append((path, payload))
        op = payload.get("op")
        if op == "handshake":
            return dict(
                api_version=2,
                core_time=100,
                compatible=True,
                install_id="9" * 32,
                generation=3,
                channels=self.channels,
                first_connected_at=self.first,
            )
        if op == "connected":
            self.first = 100
            return dict(installation_binding=self.scope[payload["channel"]], first_connected_at=100)
        if op == "health":
            return {"ok": True}
        if payload.get("kind") in {"check_delivery", "delivered"}:
            return {"accepted": True}
        return {"kind": "text", "text": "scoped reply", "receipt": "r" * 32}


class Native:
    def __init__(self):
        self.stopped = False
        self.sent = []
        self.updates = []

    async def start(self, handler):
        self.handler = handler

    async def stop(self):
        self.stopped = True

    def health(self):
        return ChannelHealth("ready")

    async def reply(self, event, value):
        self.sent.append((event.conversation, value, event.thread_ts))
        return SentRef(event.conversation, "one")

    async def send_text(self, room, value):
        self.sent.append((room, value, None))
        return SentRef(room, "one")

    def update(self, **settings):
        self.updates.append(settings)


class Builder:
    def __init__(self):
        self.adapters = {}

    def telegram(self, token, on_connected):
        n = self.adapters["telegram"] = Native()
        n.connect = lambda: on_connected("examplebot", 1234)
        return n

    def slack(self, *, installation, on_verified, **kwargs):
        n = self.adapters["slack"] = Native()
        n.connect = lambda: on_verified(installation, True)
        return n

    def whatsapp(self, *, on_verified, on_qr, **kwargs):
        n = self.adapters["whatsapp"] = Native()
        n.config = kwargs
        identity = SimpleNamespace(
            origin=kwargs["url"],
            instance=kwargs["instance"],
            instance_id="00000000-0000-4000-8000-000000000001",
            mode=kwargs["mode"],
            sending_number=kwargs["sending_number"],
        )
        n.connect = lambda: on_verified(identity)
        n.qr = on_qr
        return n


@pytest.mark.asyncio
async def test_normal_runtime_keeps_simultaneous_installations_and_thread_authority_separate():
    core = Core()
    b = Builder()
    r = Runtime(
        core,
        make_channel=b.telegram,
        make_slack=b.slack,
        make_evolution=b.whatsapp,
        clock=lambda: 100,
    )
    await r.refresh()
    try:
        assert set(b.adapters) == {"telegram", "slack", "whatsapp"}
        assert set(core.posts[0][1]["supported_channels"]) == set(b.adapters)
        s = b.adapters["slack"]
        w = b.adapters["whatsapp"]
        t = b.adapters["telegram"]
        await s.handler(Message("U222", "C123", "C123", "wait"))
        assert not s.sent
        for native in (t, s, w):
            await native.connect()
        verified = {p["channel"]: p for _, p in core.posts if p.get("op") == "connected"}
        assert (
            verified["whatsapp"]["evidence"] == "inbound_customer"
            and verified["slack"]["proactive"] is True
        )
        threaded = Message("U222", "C123", "C123", "how many?", thread_ts="100.000001")
        for native, event in (
            (s, threaded),
            (w, Message("111@s.whatsapp.net", "111@s.whatsapp.net", None, "hello")),
            (t, Message("123", "123", None, "hi")),
        ):
            await native.handler(event)
        requests = {p["channel"]: p for _, p in core.posts if "text" in p}
        assert requests["slack"]["thread_ts"] == threaded.thread_ts
        assert s.sent == [("C123", "scoped reply", threaded.thread_ts)]
        for name, expected_gen in (("telegram", 3), ("slack", 7), ("whatsapp", 8)):
            assert requests[name]["generation"] == expected_gen
            assert requests[name]["installation_binding"] == core.scope[name]
        core.channels = dict(core.channels, slack={**SLACK, "generation": 9})
        del core.channels["whatsapp"]
        await r.refresh()
        assert s.stopped and w.stopped and not t.stopped
        count = len(core.posts)
        await s.handler(threaded)
        await w.handler(Message("id", "id", None, "old"))
        assert len(core.posts) == count
    finally:
        await r.close()
    assert all(native.stopped for native in b.adapters.values())


@pytest.mark.asyncio
async def test_only_current_linked_device_can_publish_transient_qr():
    core = Core()
    b = Builder()
    core.channels = {"whatsapp": {**EVOLUTION, "mode": "WHATSAPP-BAILEYS"}}
    r = Runtime(
        core,
        make_channel=b.telegram,
        make_slack=b.slack,
        make_evolution=b.whatsapp,
        clock=lambda: 100,
    )
    await r.refresh()
    wa = b.adapters["whatsapp"]
    png = b"\x89PNG\r\n\x1a\nfixture"
    await wa.qr(png)
    await wa.qr(None)
    qrs = [p for _, p in core.posts if "qr_png" in p]
    assert qrs[-2]["qr_png"] == "iVBORw0KGgpmaXh0dXJl" and qrs[-1]["qr_png"] is None
    assert all(p["generation"] == 8 and p["channel"] == "whatsapp" for p in qrs)
    core.channels = {}
    await r.refresh()
    count = len(core.posts)
    await wa.qr(png)
    assert len(core.posts) == count


async def test_normal_run_polls_verified_installations_independently_and_cancels_workers():
    core = Core()
    b = Builder()
    entered = {}
    cancellations = set()
    release = asyncio.Event()

    class Scheduler:
        async def poll(self, channel, authority, *, current, licensed):
            name = authority["channel"]
            assert current()
            entered[name] = (authority, licensed())
            try:
                await release.wait()
            except asyncio.CancelledError:
                cancellations.add(name)
                raise

    r = Runtime(
        core,
        make_channel=b.telegram,
        make_slack=b.slack,
        make_evolution=b.whatsapp,
        scheduler=Scheduler(),
        clock=lambda: 100,
    )
    stop = asyncio.Event()
    running = asyncio.create_task(r.run(stop))
    try:
        async with asyncio.timeout(1):
            while len(b.adapters) != 3:
                await asyncio.sleep(0)
        assert not entered
        for adapter in b.adapters.values():
            await adapter.connect()
        async with asyncio.timeout(1):
            while len(entered) != 3:
                await asyncio.sleep(0)
        for name, (scope, licensed) in entered.items():
            assert set(scope) == {"channel", "generation", "installation_binding"}
            assert scope["installation_binding"] == core.scope[name] and licensed
        del core.channels["slack"]
        await r.refresh()
        assert cancellations == {"slack"}
    finally:
        stop.set()
        # Active native attempts receive the package delivery grace before cancellation.
        await asyncio.wait_for(running, 12)
    assert cancellations == {"slack", "whatsapp", "telegram"}


async def test_only_whatsapp_customer_message_request_carries_its_native_timestamp():
    core = Core()
    b = Builder()
    r = Runtime(
        core,
        make_channel=b.telegram,
        make_slack=b.slack,
        make_evolution=b.whatsapp,
        clock=lambda: 100,
    )
    await r.refresh()
    try:
        for native in b.adapters.values():
            await native.connect()
        for name, native in b.adapters.items():
            await native.handler(Message("123", "123", None, "hello", occurred_at=90))
        timestamped = [p for _, p in core.posts if "customer_message_at" in p]
        assert len(timestamped) == 1 and timestamped[0]["text"] == "hello"
        assert (
            timestamped[0]["channel"] == "whatsapp" and timestamped[0]["customer_message_at"] == 90
        )
    finally:
        await r.close()


async def test_group_membership_ops_carry_the_bound_installation():
    core = Core()
    b = Builder()
    core.channels = {"telegram": TELEGRAM, "slack": SLACK}
    r = Runtime(core, make_channel=b.telegram, make_slack=b.slack, clock=lambda: 100)
    await r.refresh()
    try:
        s, t = b.adapters["slack"], b.adapters["telegram"]
        await s.on_group(True, "C123", "ops-team", "U222")
        assert not [p for _, p in core.posts if p.get("op") == "group_joined"]
        for native in (s, t):
            await native.connect()
        await s.on_group(True, "C123", "ops-team", "U222")
        await t.on_group(True, "-100123", None, None)
        await t.on_group(False, "-100123", "Ops team", None)
        ops = [(path, p) for path, p in core.posts if p.get("op") in {"group_joined", "group_left"}]
        assert ops == [
            ("/internal/chat/control", {
                "install_id": "9" * 32, "generation": 7, "channel": "slack", "api_version": 2,
                "installation_binding": "b" * 32, "op": "group_joined", "group_id": "C123",
                "title": "ops-team", "added_by_external_id": "U222"}),
            ("/internal/chat/control", {
                "install_id": "9" * 32, "generation": 3, "channel": "telegram", "api_version": 2,
                "installation_binding": "a" * 32, "op": "group_joined", "group_id": "-100123",
                "title": None, "added_by_external_id": None}),
            ("/internal/chat/control", {
                "install_id": "9" * 32, "generation": 3, "channel": "telegram", "api_version": 2,
                "installation_binding": "a" * 32, "op": "group_left", "group_id": "-100123"}),
        ]
    finally:
        await r.close()


@pytest.mark.parametrize("pins", [{}, {"team_id": "T123"}, {"app_id": "A999"}])
async def test_unpinned_slack_reports_derived_identity_and_refuses_other_pins(pins):
    from ava_bot.channels.slack import SlackInstallation

    core = Core()
    b = Builder()
    config = {k: v for k, v in SLACK.items() if k not in {"team_id", "app_id", "bot_user_id"}}
    core.channels = {"slack": {**config, **pins}}
    made = []

    def slack(*, installation, on_verified, **kwargs):
        made.append(installation)
        n = b.slack(installation=installation, on_verified=on_verified, **kwargs)
        n.connect = lambda: on_verified(SlackInstallation("T123", "A123", "U123"), False)
        return n

    r = Runtime(core, make_channel=b.telegram, make_slack=slack, clock=lambda: 100)
    await r.refresh()
    try:
        assert made == [None]
        if "app_id" in pins:
            with pytest.raises(ConnectionError, match="slack_identity_mismatch"):
                await b.adapters["slack"].connect()
            assert not [p for _, p in core.posts if p.get("op") == "connected"]
            return
        await b.adapters["slack"].connect()
        connected = [p for _, p in core.posts if p.get("op") == "connected"]
        assert [(p["team_id"], p["app_id"], p["bot_user_id"]) for p in connected] == [
            ("T123", "A123", "U123")
        ]
    finally:
        await r.close()


async def test_join_reply_is_sent_only_when_core_words_one_and_silence_sends_nothing():
    class Replies(Core):
        async def post(self, path, payload):
            op = payload.get("op")
            if op in {"group_joined", "group_left"}:
                self.posts.append((path, payload))
                return {
                    ("group_joined", "C1"): {"state": "pending", "reply": "Ask an AVA admin to allow this group."},
                    ("group_joined", "C2"): {"state": "active", "reply": None},
                    ("group_left", "C1"): {"state": "removed", "reply": None},
                }[(op, payload["group_id"])]
            if "text" in payload:
                self.posts.append((path, payload))
                return {"kind": "none"}
            return await super().post(path, payload)

    core = Replies()
    b = Builder()
    core.channels = {"slack": SLACK}
    r = Runtime(core, make_channel=b.telegram, make_slack=b.slack, clock=lambda: 100)
    await r.refresh()
    try:
        s = b.adapters["slack"]
        await s.connect()
        await s.on_group(True, "C1", "ops", "U222")
        await s.on_group(True, "C2", "front", "U222")
        await s.on_group(False, "C1", None, None)
        assert s.sent == [("C1", "Ask an AVA admin to allow this group.", None)]
        await s.handler(Message("U222", "C2", "C2", "lunch?", thread_ts="100.000001"))
        assert len(s.sent) == 1
        assert [p["text"] for _, p in core.posts if "text" in p] == ["lunch?"]
    finally:
        await r.close()


class Flaky(Core):
    def __init__(self):
        super().__init__()
        self.channels = {"slack": SLACK}
        self.failure = None

    async def post(self, path, payload):
        if payload.get("op") in {"group_joined", "group_left", "membership_sync"}:
            if self.failure is not None:
                raise self.failure
            self.posts.append((path, payload))
            return {"state": "active", "reply": None}
        return await super().post(path, payload)


async def membership_runtime(core):
    b = Builder()
    r = Runtime(core, make_channel=b.telegram, make_slack=b.slack, clock=lambda: 100)
    await r.refresh()
    await b.adapters["slack"].connect()
    return r, b.adapters["slack"]


def membership_ops(core):
    return [
        (p["op"], p.get("group_id"), p.get("groups"))
        for _, p in core.posts
        if p.get("op") in {"group_joined", "group_left", "membership_sync"}
    ]


async def test_failed_membership_op_is_retried_on_the_next_cycle_once():
    from ava_bot.core_client import CoreUnavailable

    core = Flaky()
    r, s = await membership_runtime(core)
    try:
        core.failure = CoreUnavailable()
        await s.on_group(False, "C1", None, None)
        await r.refresh()
        assert membership_ops(core) == [] and r.membership["slack"]
        core.failure = None
        await r.refresh()
        await r.refresh()
        assert membership_ops(core) == [("group_left", "C1", None)]
        assert not r.membership["slack"]
    finally:
        await r.close()


async def test_rejected_membership_op_is_dropped():
    from ava_bot.core_client import CoreRejected

    core = Flaky()
    r, s = await membership_runtime(core)
    try:
        core.failure = CoreRejected()
        await s.on_group(True, "C1", "ops", "U222")
        assert not r.membership["slack"]
        core.failure = None
        await r.refresh()
        assert membership_ops(core) == []
    finally:
        await r.close()


async def test_queued_membership_keeps_the_latest_op_per_group_and_syncs():
    from ava_bot.core_client import CoreUnavailable

    core = Flaky()
    r, s = await membership_runtime(core)
    try:
        core.failure = CoreUnavailable()
        await s.on_group(True, "C1", "ops", "U222")
        await s.on_group(True, "C2", "front", "U222")
        await s.on_group(False, "C1", None, None)
        await s.on_membership_sync(["C2", "G3"])
        core.failure = None
        await r.refresh()
        assert membership_ops(core) == [
            ("group_joined", "C2", None), ("group_left", "C1", None),
            ("membership_sync", None, ["C2", "G3"]),
        ]
        sync = [p for _, p in core.posts if p.get("op") == "membership_sync"][0]
        assert sync == {
            "install_id": "9" * 32, "generation": 7, "channel": "slack", "api_version": 2,
            "installation_binding": "b" * 32, "op": "membership_sync", "groups": ["C2", "G3"],
        }
    finally:
        await r.close()


async def test_whatsapp_receives_self_mode_name_and_groups_and_reports_membership():
    core = Core()
    b = Builder()
    linked = {**EVOLUTION, "mode": "WHATSAPP-BAILEYS", "self_mode": True,
              "bot_name": "Max", "groups": ["120363000000000101@g.us"]}
    core.channels = {"whatsapp": linked}
    r = Runtime(core, make_evolution=b.whatsapp, clock=lambda: 100)
    await r.refresh()
    try:
        w = b.adapters["whatsapp"]
        assert {k: w.config[k] for k in ("self_mode", "bot_name", "groups")} == {
            "self_mode": True, "bot_name": "Max", "groups": ["120363000000000101@g.us"]}
        await w.connect()
        await w.on_group(True, "120363000000000102@g.us", "Front desk", "15550101002@s.whatsapp.net")
        await w.on_group(False, "120363000000000102@g.us", None, None)
        await w.on_membership_sync(["120363000000000101@g.us"])
        ops = [p for _, p in core.posts if p.get("op") in {"group_joined", "group_left", "membership_sync"}]
        scope = {"install_id": "9" * 32, "generation": 8, "channel": "whatsapp", "api_version": 2,
                 "installation_binding": "c" * 32}
        assert ops == [
            {**scope, "op": "group_joined", "group_id": "120363000000000102@g.us",
             "title": "Front desk", "added_by_external_id": "15550101002@s.whatsapp.net"},
            {**scope, "op": "group_left", "group_id": "120363000000000102@g.us"},
            {**scope, "op": "membership_sync", "groups": ["120363000000000101@g.us"]},
        ]
        # Picking a group or renaming keeps the generation: the live adapter is updated, not restarted.
        core.channels = {"whatsapp": {**linked, "bot_name": "Mia", "groups": []}}
        await r.refresh()
        assert b.adapters["whatsapp"] is w and not w.stopped
        assert w.updates == [{"groups": [], "bot_name": "Mia"}]
    finally:
        await r.close()


async def test_whatsapp_defaults_to_dedicated_mode_without_core_settings():
    core = Core()
    b = Builder()
    core.channels = {"whatsapp": EVOLUTION}
    r = Runtime(core, make_evolution=b.whatsapp, clock=lambda: 100)
    await r.refresh()
    try:
        config = b.adapters["whatsapp"].config
        assert (config["self_mode"], config["bot_name"], config["groups"]) == (False, None, ())
    finally:
        await r.close()


class Languages(Core):
    def __init__(self, features=("chat_language",)):
        super().__init__()
        self.features = list(features)

    async def post(self, path, payload):
        result = await super().post(path, payload)
        if payload.get("op") == "handshake":
            result["features"] = self.features
        if path.endswith("/redeem"):
            return {"linked": True}
        return result


@pytest.mark.parametrize("features", [("chat_language",), ()])
async def test_message_and_redeem_carry_each_channel_language_only_when_core_accepts_it(features):
    core = Languages(features)
    b = Builder()
    r = Runtime(core, make_channel=b.telegram, make_slack=b.slack, make_evolution=b.whatsapp,
                clock=lambda: 100)
    await r.refresh()
    try:
        t, s, w = (b.adapters[n] for n in ("telegram", "slack", "whatsapp"))
        lookups = []

        async def locale(user):
            lookups.append(user)
            return "en-US"

        s.language = locale
        for native in (t, s, w):
            await native.connect()
        await t.handler(Message("123", "123", None, "hi", language="PT-br"))
        await t.handler(Message("123", "123", None, "avl_" + "a" * 22, language="en_US"))
        await s.handler(Message("U222", "D123", None, "hi"))
        await w.handler(Message("111@s.whatsapp.net", "111@s.whatsapp.net", None, "hi"))
        sent = [(p["channel"], p.get("text") or p.get("code"), p.get("language", "absent"))
                for path, p in core.posts if "text" in p or path.endswith("/redeem")]
        if not features:
            assert {language for *_, language in sent} == {"absent"} and not lookups
            return
        assert sent == [
            ("telegram", "hi", "pt-br"), ("telegram", "avl_" + "a" * 22, None),
            ("slack", "hi", "en-US"), ("whatsapp", "hi", None),
        ]
        assert lookups == ["U222"]
    finally:
        await r.close()
