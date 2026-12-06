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


# Pinned Evolution API 2.3.8 shapes for groups, self-chat and own echoes.
#
# Sources (github.com/evolution-foundation/evolution-api, tag 2.3.8):
# - src/api/integrations/event/websocket/websocket.controller.ts, emit(): every frame is
#   {event, instance, data, server_url, date_time, sender, apikey} on namespace "/<instance>",
#   filtered by the instance's configured event names (e.g. GROUP_PARTICIPANTS_UPDATE).
# - src/api/services/channel.service.ts, sendDataWebhook(): sender is the instance wuid
#   (the paired account's own JID); apikey is null when AUTHENTICATION_EXPOSE_IN_FETCH_INSTANCES=false.
# - src/api/integrations/channel/whatsapp/whatsapp.baileys.service.ts:
#   * connection open: instance.wuid = client.user.id without its device suffix, stored as
#     Instance.ownerJid (returned by /instance/fetchInstances).
#   * prepareMessage(): {key (exactly as Baileys emits it), pushName, status, message,
#     contextInfo, messageType, messageTimestamp, instanceId, source}; extendedTextMessage
#     is folded into message.conversation.
#   * messages.upsert handler: a "@lid" remoteJid is replaced by key.remoteJidAlt when present.
#   * groupHandler: "groups.upsert" sends the GroupMetadata[] unchanged; "group-participants.update"
#     sends {...update, participants, participantsData}.
#   * fetchAllGroups(): [{id, subject, subjectOwner, subjectTime, pictureUrl, size, creation,
#     owner, desc, descId, restrict, announce, isCommunity, isCommunityAnnounce, linkedParent}];
#     participants are added only with getParticipants=true.
#   * textMessage()/sendMessageWithTyping(): a "delay" sends "composing" presence first.
# - prisma/postgresql-schema.prisma, model Instance: no column holds the account's own LID.
# - package.json pins baileys 7.0.0-rc.9 (github.com/WhiskeySockets/Baileys, tag v7.0.0-rc.9):
#   src/Types/Events.ts "group-participants.update" {id, author, authorPn?, participants:
#   GroupParticipant[], action}; src/Socket/messages-recv.ts handleGroupNotification builds
#   participants as {id, phoneNumber?, lid?, admin} and groups.upsert with author/authorPn;
#   message keys carry participant and participantAlt (the phone-number JID) in groups.
#
# Not verifiable from source, treated as absent by the channel:
# - the own LID (no instance metadata exposes it): a self-chat addressed only by LID is ignored;
# - author/authorPn may be undefined (key.participant missing): the actor is reported as null;
# - the own participant entry may carry only a LID without phoneNumber: no join is reported.

OWN = "15550101001@s.whatsapp.net"
OPERATOR = "15550101002@s.whatsapp.net"
STRANGER = "15550101003@s.whatsapp.net"
OWN_LID = "200000000000101@lid"
OPERATOR_LID = "200000000000102@lid"
GROUP = "120363000000000101@g.us"
OTHER_GROUP = "120363000000000102@g.us"
GROUP_INSTANCE = "ava"
GROUP_INSTANCE_ID = "00000000-0000-4000-8000-000000000101"


def instance_row(owner=OWN, *, integration=BAILEYS):
    """One /instance/fetchInstances row (Prisma Instance with its includes)."""
    return {
        "id": GROUP_INSTANCE_ID,
        "name": GROUP_INSTANCE,
        "connectionStatus": "open",
        "ownerJid": owner,
        "profileName": "Fixture",
        "integration": integration,
        "number": None,
        "businessId": None,
        "clientName": "evolution_exchange",
        "Setting": {"groupsIgnore": False},
        "Websocket": {
            "enabled": True,
            "events": [
                "CONNECTION_UPDATE",
                "QRCODE_UPDATED",
                "MESSAGES_UPSERT",
                "GROUPS_UPSERT",
                "GROUP_PARTICIPANTS_UPDATE",
            ],
        },
    }


def frame(event, data, *, sender=OWN):
    return {
        "event": event,
        "instance": GROUP_INSTANCE,
        "data": data,
        "server_url": "http://evolution-api:8080",
        "date_time": "2026-11-29T10:00:00.000Z",
        "sender": sender,
        "apikey": None,
    }


def message_frame(mid, room, text, when, *, from_me=False, participant=None, participant_alt=None):
    key = {"remoteJid": room, "fromMe": from_me, "id": mid}
    if participant is not None:
        key["participant"] = participant
    if participant_alt is not None:
        key["participantAlt"] = participant_alt
    return frame(
        "messages.upsert",
        {
            "key": key,
            "pushName": "Você" if from_me else "Fixture",
            "status": "SERVER_ACK" if from_me else "DELIVERY_ACK",
            "message": {"conversation": text},
            "contextInfo": None,
            "messageType": "conversation",
            "messageTimestamp": when,
            "instanceId": GROUP_INSTANCE_ID,
            "source": "android",
        },
    )


def self_chat_frame(mid, text, when):
    """The owner writes in their own chat: room is the own JID and fromMe is true."""
    return message_frame(mid, OWN, text, when, from_me=True)


def own_echo_frame(mid, room, text, when):
    """A message this account sent (from the bot or the phone) comes back as fromMe."""
    return message_frame(mid, room, text, when, from_me=True)


def group_message_frame(mid, text, when, *, group=GROUP, participant=OPERATOR_LID, alt=OPERATOR):
    return message_frame(mid, group, text, when, participant=participant, participant_alt=alt)


def participant(jid, *, phone=None, lid=None):
    return {"id": jid, "phoneNumber": phone, "lid": lid, "admin": None}


def participants_frame(action, *, group=GROUP, author=OPERATOR_LID, author_pn=OPERATOR, members=None):
    members = [participant(OWN_LID, phone=OWN)] if members is None else members
    data = {"id": group, "participants": members, "action": action}
    if author is not None:
        data["author"] = author
    if author_pn is not None:
        data["authorPn"] = author_pn
    # Evolution adds participantsData from its own lookup; the channel never reads it.
    data["participantsData"] = [{"jid": m["id"], "phoneNumber": "", "name": None, "imgUrl": None} for m in members]
    return frame("group-participants.update", data)


def groups_upsert_frame(*, group=GROUP, subject="Front desk", author=OPERATOR_LID, author_pn=OPERATOR):
    data = {
        "id": group,
        "addressingMode": "lid",
        "owner": author,
        "subject": subject,
        "creation": 1764410400,
        "participants": [participant(author or OPERATOR_LID, phone=author_pn), participant(OWN_LID, phone=OWN)],
        "size": 2,
    }
    if author is not None:
        data["author"] = author
    if author_pn is not None:
        data["authorPn"] = author_pn
    return frame("groups.upsert", [data])


def fetch_all_groups_reply():
    """GET /group/fetchAllGroups/<instance>?getParticipants=false."""
    return [
        {
            "id": GROUP,
            "subject": "Front desk",
            "subjectOwner": OPERATOR,
            "subjectTime": 1764410400,
            "pictureUrl": None,
            "size": 12,
            "creation": 1764410400,
            "owner": OPERATOR,
            "desc": None,
            "descId": None,
            "restrict": False,
            "announce": False,
            "isCommunity": False,
            "isCommunityAnnounce": False,
            "linkedParent": None,
        },
        {
            "id": OTHER_GROUP,
            "subject": "Night shift",
            "subjectOwner": None,
            "subjectTime": None,
            "pictureUrl": None,
            "size": 3,
            "creation": 1764410500,
            "owner": None,
            "desc": None,
            "descId": None,
            "restrict": False,
            "announce": True,
            "isCommunity": False,
            "isCommunityAnnounce": False,
            "linkedParent": None,
        },
    ]
