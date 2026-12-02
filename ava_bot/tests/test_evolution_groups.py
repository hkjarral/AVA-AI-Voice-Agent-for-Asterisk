# SPDX-License-Identifier: Elastic-2.0
"""Groups, self-chat mode, echo suppression and send pacing against pinned Evolution 2.3.8 frames."""

import asyncio

import pytest

from ava_bot.channels.base import Message, send_reply
from ava_bot.channels.evolution import BAILEYS, CLOUD, EvolutionChannel
from ava_bot.tests.evolution_contract import (
    GROUP,
    GROUP_INSTANCE,
    GROUP_INSTANCE_ID,
    OPERATOR,
    OPERATOR_LID,
    OTHER_GROUP,
    OWN,
    OWN_LID,
    STRANGER,
    fetch_all_groups_reply,
    group_message_frame,
    groups_upsert_frame,
    instance_row,
    message_frame,
    own_echo_frame,
    participant,
    participants_frame,
    self_chat_frame,
)


class Driver:
    def __init__(self, clock, mode=BAILEYS):
        self.clock, self.mode = clock, mode
        self.queue = asyncio.Queue()
        self.owner = OWN
        self.sends = []
        self.count = 0
        # None: the group listing fails, as when Evolution is busy.
        self.listing = None
        self.listed = []

    async def request(self, method, path, **options):
        if path == "/instance/fetchInstances":
            assert method == "GET" and options["params"]["instanceName"] == GROUP_INSTANCE
            row = instance_row(self.owner, integration=self.mode)
            if self.mode == CLOUD:
                row.update(ownerJid=None, number="80000101")
            return [row]
        if path == "/group/fetchAllGroups/" + GROUP_INSTANCE:
            assert method == "GET" and options["params"] == {"getParticipants": "false"}
            self.listed.append(self.clock[0])
            if self.listing is None:
                raise ConnectionError("evolution_connection_unavailable")
            return self.listing
        assert method == "POST" and path == "/message/sendText/" + GROUP_INSTANCE
        self.count += 1
        self.sends.append((self.clock[0], options["json"]))
        return {
            "key": {"remoteJid": options["json"]["number"], "fromMe": True, "id": f"SENT{self.count}"},
            "instanceId": GROUP_INSTANCE_ID,
        }

    def push(self, frame):
        self.queue.put_nowait((frame["event"], frame))


def build(clock, driver, *, mode=BAILEYS, **config):
    reports, sleeps = [], []

    async def on_group(event):
        reports.append(event)
        if event.get("title") == "fail":
            raise RuntimeError("core unavailable")

    async def sleep(delay):
        sleeps.append(delay)
        clock[0] += delay
        await asyncio.sleep(0)

    channel = EvolutionChannel(
        url="http://evolution-api:8080",
        instance=GROUP_INSTANCE,
        api_key="test-only",
        mode=mode,
        sending_number="80000101" if mode == CLOUD else "15550101001",
        on_group=on_group,
        clock=lambda: clock[0],
        sleep=sleep,
        **config,
    )
    peer = channel._peer

    async def connect():
        peer.queue = driver.queue
        await peer._connected()

    async def close():
        peer.verified = None

    peer.connect, peer.close, peer._request = connect, close, driver.request
    return channel, reports, sleeps


async def until(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0)


async def started(channel):
    received = []

    async def work(event):
        received.append(event)

    await channel.start(work)
    await until(lambda: channel._peer.verified is not None)
    return received


async def test_dedicated_group_reads_participant_and_signs_every_group_reply():
    clock = [1000.0]
    driver = Driver(clock)
    channel, _, _ = build(clock, driver, bot_name="Max")
    received = await started(channel)
    try:
        assert channel.capabilities.groups
        driver.push(group_message_frame("g-own", "mine", 1000))
        own = group_message_frame("g-echo", "Max: earlier", 1000)
        own["data"]["key"]["fromMe"] = True
        driver.push(own)
        anonymous = group_message_frame("g-none", "who", 1000, participant=None, alt=None)
        driver.push(anonymous)
        driver.push(self_chat_frame("self", "dedicated numbers never read themselves", 1000))
        driver.push(own_echo_frame("dm-echo", OPERATOR, "Hello", 1000))
        lid_only = group_message_frame("g-lid", "from lid", 1000, alt=None)
        driver.push(lid_only)
        driver.push(message_frame("dm", OPERATOR, "direct", 1000))
        await until(lambda: len(received) == 3)
        assert len(received) == 3
        assert [event for event in received if event.conversation == GROUP] == [
            Message(OPERATOR, GROUP, GROUP, "mine", occurred_at=1000),
            Message(OPERATOR_LID, GROUP, GROUP, "from lid", occurred_at=1000),
        ]
        assert [event for event in received if event.conversation == OPERATOR] == [
            Message(OPERATOR, OPERATOR, None, "direct", occurred_at=1000),
        ]
        await send_reply(channel, GROUP, "3 calls today", group=GROUP)
        await channel.send_text(OPERATOR, "Direct answer")
        assert [body for _, body in driver.sends] == [
            {"number": GROUP, "text": "Max: 3 calls today", "delay": 1000},
            {"number": OPERATOR, "text": "Direct answer", "delay": 1000},
        ]
    finally:
        await channel.stop()


async def test_self_mode_reads_only_the_own_chat_and_picked_groups_silently():
    clock = [1000.0]
    driver = Driver(clock)
    channel, _, _ = build(clock, driver, self_mode=True, groups=[GROUP, "not-a-group"])
    received = await started(channel)
    try:
        driver.push(message_frame("stranger", STRANGER, "hi there", 1000))
        driver.push(own_echo_frame("typed", STRANGER, "owner talking to a friend", 1000))
        driver.push(group_message_frame("other", "elsewhere", 1000, group=OTHER_GROUP))
        owner_in_group = group_message_frame("owner-group", "owner in group", 1000, participant=OWN, alt=OWN)
        owner_in_group["data"]["key"]["fromMe"] = True
        driver.push(owner_in_group)
        driver.push(message_frame("not-me", OWN, "not fromMe in own room", 1000))
        driver.push(self_chat_frame("q1", "How many calls today?", 1000))
        driver.push(group_message_frame("picked", "Any missed calls?", 1000))
        await until(lambda: len(received) == 2)
        await asyncio.sleep(0)
        assert received == [
            Message(OWN, OWN, None, "How many calls today?", occurred_at=1000),
            Message(OPERATOR, GROUP, GROUP, "Any missed calls?", occurred_at=1000),
        ]
        await channel.send_text(OWN, "Four calls.")
        await send_reply(channel, GROUP, "None missed.", group=GROUP)
        assert [body["text"] for _, body in driver.sends] == ["AVA: Four calls.", "AVA: None missed."]
        with pytest.raises(ValueError):
            await channel.send_text(STRANGER, "never to other chats")
        assert len(driver.sends) == 2
    finally:
        await channel.stop()


async def test_self_mode_echo_suppression_by_sent_id_signature_and_across_restart():
    clock = [1000.0]
    driver = Driver(clock)
    channel, _, _ = build(clock, driver, self_mode=True, bot_name="Max")
    received = await started(channel)
    try:
        sent = await channel.send_text(OWN, "Four calls.")
        # The id guard holds even when the signature is not recognisable (rename).
        driver.push(own_echo_frame(sent.id, OWN, "Four calls.", 1000))
        driver.push(own_echo_frame("unknown", OWN, "Max: Four calls.", 1000))
        driver.push(self_chat_frame("q", "sentinel", 1000))
        await until(lambda: len(received) == 1)
        assert received[0].text == "sentinel"
        clock[0] += 601
        driver.push(own_echo_frame(sent.id, OWN, "late echo after the window", int(clock[0])))
        await until(lambda: len(received) == 2)
        assert received[1].text == "late echo after the window"
    finally:
        await channel.stop()

    # A restart loses the id list; old frames predate activation and new echoes are signed.
    clock[0] += 5
    driver = Driver(clock)
    restarted, _, _ = build(clock, driver, self_mode=True, bot_name="Mia")
    received = await started(restarted)
    try:
        driver.push(own_echo_frame("SENT1", OWN, "Max: Four calls.", 1000))
        reply = await restarted.send_text(OWN, "Hello again")
        assert driver.sends[-1][1]["text"] == "Mia: Hello again"
        driver.push(own_echo_frame("other-id", OWN, "Mia: Hello again", int(clock[0])))
        driver.push(own_echo_frame(reply.id, OWN, "Hello again", int(clock[0])))
        driver.push(self_chat_frame("next", "next question", int(clock[0])))
        await until(lambda: len(received) == 1)
        await asyncio.sleep(0)
        assert [m.text for m in received] == ["next question"]
    finally:
        await restarted.stop()


async def test_self_mode_requires_the_verified_own_number_and_linked_device_mode():
    with pytest.raises(ValueError, match="installation"):
        EvolutionChannel(
            url="https://evolution.invalid",
            instance=GROUP_INSTANCE,
            api_key="test-only",
            mode=CLOUD,
            sending_number="80000101",
            self_mode=True,
        )
    clock = [1000.0]
    driver = Driver(clock)
    driver.owner = STRANGER
    channel, _, _ = build(clock, driver, self_mode=True)
    received = []

    async def work(event):
        received.append(event)

    await channel.start(work)
    try:
        driver.push(self_chat_frame("q", "How many calls?", 1000))
        await until(lambda: channel.health().state == "reconnecting")
        assert channel._peer.verified is None and not received and not driver.sends
    finally:
        await channel.stop()


async def test_group_membership_reports_join_actor_pending_and_leave():
    clock = [1000.0]
    driver = Driver(clock)
    channel, reports, _ = build(clock, driver)
    received = await started(channel)
    try:
        driver.push(participants_frame("add"))
        driver.push(groups_upsert_frame(group=OTHER_GROUP))
        driver.push(participants_frame("add", author=None, author_pn=None))
        driver.push(participants_frame("add", author=OPERATOR_LID, author_pn=None))
        driver.push(participants_frame("add", members=[participant(OPERATOR_LID, phone=OPERATOR)]))
        foreign = participants_frame("add")
        foreign["sender"] = STRANGER
        driver.push(foreign)
        driver.push(participants_frame("promote"))
        driver.push(groups_upsert_frame(subject="fail"))
        driver.push(participants_frame("remove", members=[participant(OWN)]))
        driver.push(message_frame("dm", OPERATOR, "still receiving", 1000))
        await until(lambda: bool(received))
        assert reports == [
            {"op": "group_joined", "group_id": GROUP, "title": None, "added_by_external_id": OPERATOR},
            {"op": "group_joined", "group_id": OTHER_GROUP, "title": "Front desk", "added_by_external_id": OPERATOR},
            {"op": "group_joined", "group_id": GROUP, "title": None, "added_by_external_id": None},
            {"op": "group_joined", "group_id": GROUP, "title": None, "added_by_external_id": OPERATOR_LID},
            {"op": "group_joined", "group_id": GROUP, "title": "fail", "added_by_external_id": OPERATOR},
            {"op": "group_left", "group_id": GROUP},
        ]
    finally:
        await channel.stop()


async def test_self_mode_never_activates_groups_from_events_but_reports_leaving():
    clock = [1000.0]
    driver = Driver(clock)
    channel, reports, _ = build(clock, driver, self_mode=True, groups=[GROUP])
    received = await started(channel)
    try:
        driver.push(participants_frame("add"))
        driver.push(groups_upsert_frame())
        driver.push(participants_frame("remove", members=[participant(OWN_LID, phone=OWN)]))
        driver.push(self_chat_frame("q", "sentinel", 1000))
        await until(lambda: bool(received))
        assert reports == [{"op": "group_left", "group_id": GROUP}]
    finally:
        await channel.stop()


async def test_send_pacing_queues_per_room_and_globally():
    clock = [1000.0]
    driver = Driver(clock)
    channel, _, sleeps = build(clock, driver)
    await started(channel)
    try:
        for n in range(11):
            await send_reply(channel, GROUP, f"m{n}", group=GROUP)
        times = [at for at, _ in driver.sends]
        assert times[:10] == [1000.0] * 10 and times[10] == 1060.0
        assert sleeps == [60.0]
        clock[0] += 60
        start = clock[0]
        rooms = [f"1555010{n:04d}@s.whatsapp.net" for n in range(4)]
        for n in range(31):
            await channel.send_text(rooms[n % 4], f"r{n}")
        global_times = [at for at, _ in driver.sends[11:]]
        assert global_times[:30] == [start] * 30 and global_times[30] == start + 60
    finally:
        await channel.stop()


async def test_cloud_mode_stays_direct_only_unsigned_and_unpaced():
    clock = [1000.0]
    driver = Driver(clock, mode=CLOUD)
    channel, reports, sleeps = build(clock, driver, mode=CLOUD)
    received = []

    async def work(event):
        received.append(event)

    await channel.start(work)
    try:
        assert not channel.capabilities.groups
        driver.push(group_message_frame("g", "group", 1000))
        driver.push(participants_frame("add"))
        driver.push(message_frame("dm", OPERATOR, "hello", 1000))
        await until(lambda: bool(received))
        assert received == [Message(OPERATOR, OPERATOR, None, "hello", occurred_at=1000)]
        assert not reports
        for n in range(12):
            await channel.send_text(OPERATOR, f"reply {n}")
        assert driver.sends[0][1] == {"number": OPERATOR, "text": "reply 0"}
        assert not sleeps
        with pytest.raises(ValueError):
            await channel.send_text(GROUP, "never")
    finally:
        await channel.stop()


async def test_verified_connection_reports_the_current_group_list_to_the_owner():
    clock = [1000.0]
    driver = Driver(clock)
    driver.listing = fetch_all_groups_reply()
    channel = EvolutionChannel(
        url="http://evolution-api:8080",
        instance=GROUP_INSTANCE,
        api_key="test-only",
        mode=BAILEYS,
        sending_number="15550101001",
        clock=lambda: clock[0],
    )
    peer = channel._peer
    joined, synced = [], []

    async def on_group(*change):
        joined.append(change)

    async def on_sync(groups):
        synced.append(groups)

    async def connect():
        peer.queue = driver.queue
        await peer._connected()

    async def close():
        peer.verified = None

    peer.connect, peer.close, peer._request = connect, close, driver.request
    # Set by the runtime after construction, exactly as for Telegram and Slack.
    channel.on_group, channel.on_membership_sync = on_group, on_sync
    received = await started(channel)
    try:
        assert synced == [[GROUP, OTHER_GROUP]]
        driver.push(participants_frame("add"))
        driver.push(participants_frame("remove", members=[participant(OWN)]))
        driver.push(message_frame("dm", OPERATOR, "sentinel", 1000))
        await until(lambda: bool(received))
        assert joined == [(True, GROUP, None, OPERATOR), (False, GROUP, None, None)]
    finally:
        await channel.stop()


@pytest.mark.parametrize(
    "listing",
    [None, {"id": GROUP}, [{"id": GROUP}, {"id": OPERATOR}], [{"id": GROUP}, "row"]],
)
async def test_a_failed_or_malformed_group_listing_removes_nothing(listing):
    clock = [1000.0]
    driver = Driver(clock)
    driver.listing = listing
    synced = []

    async def on_sync(groups):
        synced.append(groups)

    channel, _, _ = build(clock, driver, on_sync=on_sync)
    received = await started(channel)
    try:
        driver.push(message_frame("dm", OPERATOR, "still receiving", 1000))
        await until(lambda: bool(received))
        assert driver.listed and synced == []
    finally:
        await channel.stop()


async def test_cloud_mode_never_lists_groups():
    clock = [1000.0]
    driver = Driver(clock, mode=CLOUD)
    driver.listing = fetch_all_groups_reply()
    channel, _, _ = build(clock, driver, mode=CLOUD)
    await channel.start(lambda event: None)
    try:
        await until(lambda: channel._peer.identity is not None)
        assert driver.listed == []
    finally:
        await channel.stop()


async def test_self_mode_sends_only_to_picked_groups_and_applies_later_settings_live():
    clock = [1000.0]
    driver = Driver(clock)
    channel, _, _ = build(clock, driver, self_mode=True, groups=[GROUP], bot_name="Max")
    received = await started(channel)
    try:
        with pytest.raises(ValueError):
            await send_reply(channel, OTHER_GROUP, "not picked", group=OTHER_GROUP)
        await send_reply(channel, GROUP, "picked", group=GROUP)
        # A later handshake picks another group and renames the assistant without re-pairing.
        channel.update(groups=[OTHER_GROUP], bot_name="Mia")
        with pytest.raises(ValueError):
            await send_reply(channel, GROUP, "no longer picked", group=GROUP)
        await send_reply(channel, OTHER_GROUP, "now picked", group=OTHER_GROUP)
        driver.push(group_message_frame("old", "unpicked now", 1000))
        driver.push(group_message_frame("new", "picked now", 1000, group=OTHER_GROUP))
        driver.push(own_echo_frame("sig", OWN, "Mia: renamed echo", 1000))
        driver.push(self_chat_frame("q", "sentinel", 1000))
        await until(lambda: len(received) == 2)
        assert [m.text for m in received] == ["picked now", "sentinel"]
        assert [body["text"] for _, body in driver.sends] == ["Max: picked", "Mia: now picked"]
    finally:
        await channel.stop()
