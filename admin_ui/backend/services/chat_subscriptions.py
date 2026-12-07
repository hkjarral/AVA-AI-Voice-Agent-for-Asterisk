"""Operator-owned scheduled reports. The signed bot can only service stored destinations."""
import asyncio
from datetime import datetime, time as civil_time, timedelta, timezone
import hashlib
import json
import secrets
import time
from typing import Annotated, Literal
import uuid
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator
from services.chat_operator_cards import Supported as OperatorButtons
from services import chat_authority, chat_call_feed, chat_feed_pacing, chat_links, chat_operator_notices


LEASE = 60
_now = time.time
Handle = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
Receipt = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{43}$")]


class Conflict(Exception):
    """This subscription, receipt or occurrence is no longer available."""


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class ReportInput(Strict):
    link_id: Handle
    group_id: str | None = Field(default=None, pattern=r"^[!-~]{1,200}$")
    kind: Literal["scheduled","after_call","alert"] = "scheduled"
    agent: str | None = Field(default=None,pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    outcome: Literal["all","failed","transferred"] = "all"
    quiet_start: str | None = Field(default=None,pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    quiet_end: str | None = Field(default=None,pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(default_factory=lambda:list(range(7)),min_length=1,max_length=7)
    local_time: str = Field(default="18:00",pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")

    @model_validator(mode="after")
    def check_filters(self):
        if self.kind != "after_call" and (self.agent is not None or self.outcome!="all"):
            raise ValueError("Call filters require after-call posts.")
        if self.quiet_start or self.quiet_end:
            if self.kind!="alert" or not (self.quiet_start and self.quiet_end) or self.quiet_start==self.quiet_end:
                raise ValueError("Choose distinct start and end times for alert quiet hours.")
        return self

    def event_spec(self):
        return self.model_dump(include={"kind","agent","outcome","quiet_start","quiet_end"})

    @field_validator("weekdays")
    @classmethod
    def distinct(cls, value):
        if len(set(value)) != len(value):
            raise ValueError("Repeated weekday")
        return sorted(value)


class ReportChange(Strict):
    version: int = Field(ge=1)
    paused: bool
    schedule: ReportInput | None = None


class Scope(Strict):
    channel: Literal["telegram","slack","whatsapp"]
    generation: int = Field(ge=0, le=2**31-1)
    installation_binding: Handle


class Listing(Scope):
    op: Literal["list"]


class Claim(Scope):
    op: Literal["claim"]
    handle: Handle


class Attempt(Scope):
    operator_buttons: OperatorButtons = Field(default_factory=list)
    op: Literal["attempt"]
    receipt: Receipt


class Finish(Scope):
    op: Literal["finish"]
    receipt: Receipt
    outcome: Literal["sent","held","uncertain"]
    delivery_room: str | None = Field(default=None, pattern=r"^D[A-Z0-9]{1,31}$")


_OPERATION = TypeAdapter(Annotated[Listing | Claim | Attempt | Finish, Field(discriminator="op")])


def _zone():
    from api.calls import _get_server_timezone
    return str(_get_server_timezone())


def report_capabilities(db):
    timezone_name = _zone()
    result = {"telegram":{"timezone":timezone_name,"proactive":True,"mode":None,"template_verified":False}}
    for row in db.execute("SELECT channel,settings,proactive,template_verified FROM chat_channel_settings"):
        channel = row["channel"]
        result[channel] = {"timezone":timezone_name,
            "proactive": bool(row["proactive"]) if channel=="slack" else True,
            "mode":json.loads(row["settings"]).get("mode") if channel=="whatsapp" else None,
            "template_verified":bool(row["template_verified"]) if channel=="whatsapp" else False}
    return result


def observe_customer(peer, occurred, *, generation, installation_binding):
    now = int(_now())
    if type(occurred) is not int or not now-86400 < occurred <= now:
        return
    with chat_links._store().transaction() as db:
        if not chat_links.active(db,"whatsapp",generation=generation,installation_binding=installation_binding):
            return
        link = db.execute("""UPDATE chat_links SET last_customer_at=? WHERE channel='whatsapp'
            AND external_id=? AND installation_binding=? AND COALESCE(last_customer_at,0)<? RETURNING id""",
                          (occurred,peer,installation_binding,occurred)).fetchone()
        if link:
            db.execute("DELETE FROM chat_operator_notice_templates WHERE link_id=?",(link[0],))
            db.execute("""UPDATE chat_subscriptions SET state='due',notice_accepted=0,reason=NULL,updated=?
                WHERE link_id=? AND state='held' AND reason IN
                ('customer_window_unverified','awaiting_customer','template_unavailable')""",
                       (now,link[0]))


def _delivery_mode(db, actor, now):
    if actor.channel != "whatsapp":
        return {"mode":"text"}
    row = db.execute("SELECT settings FROM chat_channel_settings WHERE channel='whatsapp'").fetchone()
    config = json.loads(row[0])
    if config.get("mode") == "WHATSAPP-BAILEYS":
        return {"mode":"text"}
    if config.get("mode") != "WHATSAPP-BUSINESS" or actor.group_id:
        return None
    stamp = db.execute("SELECT last_customer_at FROM chat_links WHERE id=?",(actor.link_id,)).fetchone()[0]
    if stamp is not None and now-86400 < stamp <= now:
        return {"mode":"text"}
    if config.get("template_layout")=="report_notice_no_parameters" and config.get("template_name") and config.get("template_language"):
        return {"mode":"template", "template":{"name":config["template_name"],"language":config["template_language"]}}
    return None


def latest(now, after, zone_name, weekdays, clock):
    """Most recent eligible civil minute. Fold zero is the first repeated minute."""
    zone = ZoneInfo(zone_name)
    today = datetime.fromtimestamp(now, zone).date()
    at = civil_time.fromisoformat(clock)
    for offset in range(15):
        day = today - timedelta(days=offset)
        if day.weekday() not in weekdays:
            continue
        stamp = int(datetime.combine(day, at, zone).timestamp())
        if datetime.fromtimestamp(stamp, zone).date() != day:
            continue  # Entire date omitted by a civil-time change.
        if stamp <= now:
            return stamp if stamp > after else None
    return None


def _principal(db, store, link_id, owner, group, channel, binding):
    link = db.execute("SELECT external_id FROM chat_links WHERE id=? AND account_id=? "
                      "AND channel=? AND installation_binding=?", (link_id,owner,channel,binding)).fetchone()
    active = chat_links.active(db,channel,installation_binding=binding)
    if not link or not active:
        return None
    actor = chat_authority._resolve(db,store,channel,link[0],group,active["generation"],binding)
    if not actor or not actor.has("calls.read") or (group and not actor.on_behalf_of.is_admin):
        return None
    return actor


def quiet_now(now, zone_name, start, end):
    if not start or not end:
        return False
    local = datetime.fromtimestamp(now,ZoneInfo(zone_name)).strftime("%H:%M")
    if start < end:
        return start <= local < end
    return local >= start or local < end


def _permit_kind(actor, kind):
    if kind == chat_operator_notices.KIND:
        return bool(actor and actor.audience == "direct" and actor.has("config.read")
                    and actor.on_behalf_of and actor.on_behalf_of.is_admin)
    return actor and (kind != "alert" or (actor.has("config.read") and actor.audience=="direct"))


def _check_chat_actor(db, store, actor, owner):
    if actor is not None and (actor.on_behalf_of.id != owner or not chat_authority.current_in(db,store,actor)):
        raise chat_links.Refused()


def subscribe(owner, spec, *, actor=None):
    store = chat_links._store()
    with store.transaction() as db:
        _check_chat_actor(db,store,actor,owner)
        link = db.execute("SELECT channel,installation_binding FROM chat_links WHERE id=? AND account_id=?",
                          (spec.link_id,owner)).fetchone()
        if not link or not _permit_kind(_principal(db,store,spec.link_id,owner,spec.group_id,*link),spec.kind):
            raise chat_links.Refused()
        event_spec = json.dumps(spec.event_spec(), sort_keys=True)
        weekdays = json.dumps(spec.weekdays)
        existing = db.execute("""SELECT handle FROM chat_subscriptions WHERE owner=? AND link_id=?
            AND group_id IS ? AND weekdays=? AND local_time=? AND
            (event_spec=? OR (event_spec='{}' AND ?='scheduled'))""",
            (owner,spec.link_id,spec.group_id,weekdays,spec.local_time,event_spec,spec.kind)).fetchone()
        if existing:
            return {"handle":existing[0]}
        if db.execute("SELECT count(*) FROM chat_subscriptions WHERE owner=? AND coalesce(json_extract(event_spec,'$.kind'),'')!='operator_notice'", (owner,)).fetchone()[0] >= 32:
            raise chat_links.RateLimited()
        handle = uuid.uuid4().hex
        now = int(_now())
        db.execute("""INSERT INTO chat_subscriptions(handle,owner,link_id,channel,binding,group_id,
                   weekdays,local_time,created,updated,event_spec) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                   (handle,owner,spec.link_id,*link,spec.group_id,weekdays,spec.local_time,now,now,event_spec))
        return {"handle":handle}


def _expire(db, now):
    db.execute("""UPDATE chat_feed_batches SET uncertain=1 WHERE receipt IN
        (SELECT receipt FROM chat_subscriptions WHERE state='attempted' AND lease_end<=?)""",(now,))
    # No durable send attempt means retry is safe. A recorded attempt may have reached the peer.
    db.execute("""UPDATE chat_subscriptions SET state='due',receipt=NULL,lease_end=NULL
               WHERE state='claimed' AND lease_end<=?""",(now,))
    # A template can only announce a waiting report. Losing its receipt cannot
    # consume the report or justify sending another notification.
    db.execute("""UPDATE chat_subscriptions SET state='held',reason='awaiting_customer',
               notice_accepted=0,lease_end=NULL,updated=?
               WHERE state='attempted' AND lease_end<=? AND delivery_mode='template'
               AND json_extract(event_spec,'$.kind') IN ('operator_feed','operator_digest','operator_notice')""", (now, now))
    db.execute("""UPDATE chat_subscriptions SET state='due',reason=NULL
        WHERE state='held' AND reason='awaiting_customer' AND notice_accepted=0
          AND json_extract(event_spec,'$.kind')='operator_notice'
          AND NOT EXISTS(SELECT 1 FROM chat_operator_notice_templates f WHERE f.link_id=chat_subscriptions.link_id)""")
    db.execute("""UPDATE chat_subscriptions SET state='due',reason=NULL,notice_accepted=0
               WHERE state='held' AND reason='awaiting_customer' AND notice_accepted=0 AND EXISTS (
                  SELECT 1 FROM chat_links l WHERE l.id=chat_subscriptions.link_id
                  AND l.last_customer_at>? AND l.last_customer_at<=?)""", (now-86400, now))
    db.execute("""UPDATE chat_subscriptions SET state='uncertain',reason='unknown_delivery',
               last_occurrence=max(last_occurrence,occurrence),manual=NULL,lease_end=NULL
               WHERE state='attempted' AND lease_end<=?""",(now,))


def mine(owner):
    store = chat_links._store()
    with store.transaction() as db:
        _expire(db,int(_now()))
        rows = db.execute("""SELECT s.handle, s.link_id, s.channel, s.group_id, s.local_time, s.weekdays,
            s.event_spec, s.version, s.paused, s.state, s.reason, s.last_occurrence, i.binding IS NULL AS inactive
            FROM chat_subscriptions s LEFT JOIN active_chat_installations i
            ON s.channel=i.channel AND s.binding=i.binding
            WHERE s.owner=? AND coalesce(json_extract(s.event_spec, '$.kind'), '') NOT IN ('operator_feed','operator_digest','operator_notice')
            ORDER BY s.created,s.handle""",(owner,))
        result = []
        for row in rows:
            item = dict(row)
            item.update({"kind":"scheduled",**json.loads(item.pop("event_spec"))})
            item["weekdays"] = json.loads(item["weekdays"])
            if item.pop("inactive"):
                item.update(paused=True,reason="installation_changed")
            item["paused"] = bool(item["paused"])
            result.append(item)
        return result


def edit(owner, handle, cmd, *, actor=None):
    store = chat_links._store()
    with store.transaction() as db:
        now = int(_now())
        _check_chat_actor(db,store,actor,owner)
        _expire(db, now)
        row = db.execute("SELECT * FROM chat_subscriptions WHERE owner=? AND handle=? AND version=?",
                         (owner,handle,cmd.version)).fetchone()
        if not row or row["state"]=="attempted" or json.loads(row["event_spec"]).get("kind") in (chat_call_feed.MANAGED_KINDS | {chat_operator_notices.KIND}):
            raise Conflict()
        spec = cmd.schedule
        if spec and (spec.link_id != row["link_id"] or spec.group_id != row["group_id"]):
            raise Conflict()
        kind = spec.kind if spec else json.loads(row["event_spec"]).get("kind","scheduled")
        if not cmd.paused and not _permit_kind(_principal(db,store,row["link_id"],owner,row["group_id"],row["channel"],row["binding"]),kind):
            raise chat_links.Refused()
        db.execute("""UPDATE chat_subscriptions SET weekdays=?,local_time=?,paused=?,receipt=NULL,
            lease_end=NULL,manual=NULL,state='scheduled',reason=NULL,notice_accepted=0,event_spec=?,created=?,updated=?,version=version+1
            WHERE handle=?""",(json.dumps(spec.weekdays) if spec else row["weekdays"],
            spec.local_time if spec else row["local_time"],int(cmd.paused),
            json.dumps(spec.event_spec(),sort_keys=True) if spec else row["event_spec"],now,now,handle))
        return {"version":cmd.version+1}


def cancel(owner, handle, version, *, actor=None):
    store = chat_links._store()
    with store.transaction() as db:
        _check_chat_actor(db,store,actor,owner)
        _expire(db,int(_now()))
        changed = db.execute("DELETE FROM chat_subscriptions WHERE owner=? AND handle=? AND version=? "
                             "AND state!='attempted' AND coalesce(json_extract(event_spec, '$.kind'), '') NOT IN ('operator_feed','operator_digest','operator_notice')",
                             (owner,handle,version))
        if not changed.rowcount:
            raise Conflict()


def send_now(owner, handle, *, actor=None):
    store = chat_links._store()
    with store.transaction() as db:
        _check_chat_actor(db,store,actor,owner)
        now = int(_now())
        _expire(db,now)
        changed = db.execute("""UPDATE chat_subscriptions SET manual=?,state='due',reason=NULL,receipt=NULL,notice_accepted=0,
            updated=? WHERE handle=? AND owner=? AND paused=0 AND state NOT IN ('claimed','attempted')
            AND coalesce(json_extract(event_spec, '$.kind'), '') NOT IN ('operator_feed','operator_digest','operator_notice')
            AND (COALESCE(json_extract(event_spec,'$.kind'),'scheduled')='scheduled'
                 OR (state IN ('held','uncertain') AND occurrence IS NOT NULL))
            AND binding IN (SELECT binding FROM active_chat_installations)""",(now,now,handle,owner))
        if not changed.rowcount:
            raise Conflict()


def _due(db, store, row, now, zone, *, claim=False):
    if row["paused"] or row["notice_accepted"] or row["reason"] == "awaiting_customer" or row["state"] in {"claimed","attempted"}:
        return None
    if row["state"] == "held" and now < row["updated"] + LEASE:
        return None
    spec = json.loads(row["event_spec"])
    kind = spec.get("kind","scheduled")
    if kind == chat_operator_notices.KIND:
        actor = _principal(db,store,row["link_id"],row["owner"],None,row["channel"],row["binding"])
        if (actor and chat_operator_notices.template_waiting(db,row['link_id'])
                and _delivery_mode(db,actor,now) != {'mode':'text'}):
            return None
        return chat_operator_notices.due(db,store,row,actor,now,zone)
    if kind in chat_call_feed.MANAGED_KINDS:
        actor = _principal(db, store, row["link_id"], row["owner"], row["group_id"], row["channel"], row["binding"])
        if actor is None:
            return None
        prefs = chat_call_feed._settings_in(db, store, actor)
        if prefs is None:
            return None
        if kind == chat_call_feed.DIGEST_KIND:
            if not chat_feed_pacing.budget(db,row,now).available:
                return None
            return latest(now, max(row["created"], row["last_occurrence"]), zone, list(range(7)), prefs.digest_at)
        if prefs.level == "digest_only" or quiet_now(now, zone, prefs.quiet_start, prefs.quiet_end):
            return None
        if row["state"] in {"sent", "uncertain"} and now < row["updated"] + 15:
            return None
        return chat_call_feed.due(db,row,actor,prefs,now,zone,claim=claim)
    if kind != "scheduled":
        from services.chat_report_events import latest_event
        actor = _principal(db,store,row["link_id"],row["owner"],row["group_id"],row["channel"],row["binding"])
        if not _permit_kind(actor,kind):
            return None
        if row["manual"] and row["occurrence"]:
            return row["occurrence"]
        if quiet_now(now,zone,spec.get("quiet_start"),spec.get("quiet_end")):
            return None
        if kind=="after_call" and row["last_occurrence"] and now-row["updated"]<60:
            return None
        return latest_event(db,actor,spec,after=max(row["created"],row["last_occurrence"]),now=now)
    return row["manual"] or latest(now,max(row["created"],row["last_occurrence"]),zone,
                                   json.loads(row["weekdays"]),row["local_time"])


def _digest(receipt):
    return hashlib.sha256(receipt.encode("ascii")).hexdigest()


def _held(db, row, now, reason):
    db.execute("UPDATE chat_subscriptions SET state='held',reason=?,lease_end=NULL,updated=? WHERE handle=?",
               (reason,now,row["handle"]))
    return {"state":"held"}


def _remember_sent_feed(db, store, row, room):
    from services import chat_memory

    actor = _principal(db, store, row["link_id"], row["owner"], None, row["channel"], row["binding"])
    if not actor:
        return
    # Telegram and WhatsApp identify the DM by the sender. Slack opens a
    # separate DM conversation, confirmed by the channel after native delivery.
    room = room if actor.channel == "slack" else actor.external_id
    if not room:
        return
    batch = db.execute("""
        SELECT batch,grouped FROM chat_feed_batches
        WHERE receipt=? AND link_id=? AND scope=? AND visible=1
    """, (row["receipt"], actor.link_id, chat_feed_pacing.scope(actor))).fetchone()
    if batch is None:
        return
    if batch["grouped"]:
        item = batch["batch"]
    else:
        member = db.execute("SELECT record_id FROM chat_feed_batch_items WHERE batch=? AND position=0",
                            (batch["batch"],)).fetchone()
        if member is None:
            return
        item = member[0]
    chat_memory.record_feed_in(db, store, actor, room, item, grouped=bool(batch["grouped"]))


def _prepare(cmd):
    from services import chat_action_dispatch
    now = int(_now())
    if cmd.op in {"list", "claim"} and not chat_operator_notices.stage(
        now, scope=(cmd.channel,cmd.generation,cmd.installation_binding)
    ):
        raise Conflict()
    store = chat_links._store()
    zone = _zone()
    with store.transaction() as db:
        if not chat_links.active(db,cmd.channel,generation=cmd.generation,installation_binding=cmd.installation_binding):
            raise Conflict()
        _expire(db,now)
        scope = (cmd.channel,cmd.installation_binding)
        if cmd.op == "list":
            from services import agent_routing
            items = chat_action_dispatch.notice_items(db, cmd) + agent_routing.notice_items(db, cmd)
            second_turns = []
            seen_links = set()
            # The native scheduler consumes this order. Oldest served recipients
            # go first, with at most one managed slot each before second turns.
            rows = db.execute("""SELECT s.*, json_extract(s.event_spec,'$.kind') AS kind
                FROM chat_subscriptions s LEFT JOIN chat_call_feed f ON f.link_id=s.link_id
                WHERE s.channel=? AND s.binding=? ORDER BY
                CASE WHEN json_extract(s.event_spec,'$.kind') IN ('operator_feed','operator_digest','operator_notice')
                     THEN coalesce(f.last_turn_at,0) ELSE s.updated END, s.updated,s.handle""", scope)
            for row in rows:
                if _due(db,store,row,now,zone) is None:
                    continue
                item = {"handle":row["handle"], "state":"held" if row["state"]=="held" else "due"}
                if row["kind"] in (chat_call_feed.MANAGED_KINDS | {chat_operator_notices.KIND}):
                    if row["link_id"] in seen_links:
                        second_turns.append(item)
                        continue
                    seen_links.add(row["link_id"])
                items.append(item)
                if len(items) == 32:
                    break
            listing = {"items": (items + second_turns)[:32]}
            # Optional (L3): chats with an open assistant turn, for the bot's typing indicator.
            busy = agent_routing.working(db, cmd)
            if busy:
                listing["working"] = busy
            return listing
        action_result = chat_action_dispatch.notice_exchange(db, store, cmd)
        if action_result is not None:
            return action_result
        from services import agent_routing
        agent_result = agent_routing.notice_exchange(db, store, cmd)
        if agent_result is not None:
            return agent_result
        if cmd.op == "claim":
            row = db.execute("SELECT * FROM chat_subscriptions WHERE channel=? AND binding=? AND handle=?",
                             (*scope,cmd.handle)).fetchone()
        else:
            row = db.execute("SELECT * FROM chat_subscriptions WHERE channel=? AND binding=? AND receipt=? AND receipt_generation=?",
                             (*scope,_digest(cmd.receipt),cmd.generation)).fetchone()
        if not row:
            raise Conflict()
        state, occurrence = row["state"], row["occurrence"]
        if cmd.op == "finish":
            if state=="held" and row["reason"]=="awaiting_customer" and not row["notice_accepted"] and cmd.outcome=="uncertain":
                return {"state":"uncertain"}
            if state=="held" and row["notice_accepted"] and cmd.outcome=="sent":
                return {"state":"sent"}
            if state == cmd.outcome:
                return {"state":state}
            if state != "attempted" and not (state=="claimed" and cmd.outcome=="held"):
                raise Conflict()
            if cmd.outcome=="held":
                if (state=="attempted" and row['delivery_mode']=='text'
                        and json.loads(row['event_spec']).get('kind')==chat_operator_notices.KIND):
                    chat_operator_notices.release_held(db,row)
                if (state=="attempted" and row["delivery_mode"]=="template"
                        and json.loads(row["event_spec"]).get("kind")==chat_operator_notices.KIND):
                    chat_operator_notices.release_template(db,row)
                reason = "template_unavailable" if row["delivery_mode"]=="template" else "delivery_unavailable"
                return _held(db,row,now,reason)
            if cmd.outcome=="sent" and row["delivery_mode"]=="text":
                db.execute("UPDATE chat_feed_batches SET notice_receipt='sent' WHERE notice_receipt=?", (row["receipt"],))
                if json.loads(row["event_spec"]).get("kind")==chat_call_feed.EVENT_KIND:
                    db.execute("UPDATE chat_call_feed SET welcomed=1 WHERE link_id=?", (row["link_id"],))
                    _remember_sent_feed(db, store, row, cmd.delivery_room)
            if cmd.outcome=="uncertain":
                db.execute("UPDATE chat_feed_batches SET uncertain=1 WHERE receipt=?", (row["receipt"],))
            if cmd.outcome in {"sent","uncertain"} and row["group_id"] is None:
                from services.chat_approval import advance_outbound
                advance_outbound(db,row["link_id"])
            if row["delivery_mode"]=="template" and (
                cmd.outcome=="sent" or json.loads(row["event_spec"]).get("kind") in (chat_call_feed.MANAGED_KINDS | {chat_operator_notices.KIND})
            ):
                if cmd.outcome=="sent":
                    db.execute("UPDATE chat_channel_settings SET template_verified=1 WHERE channel='whatsapp'")
                    db.execute("UPDATE chat_subscriptions SET notice_accepted=1 WHERE handle=?", (row["handle"],))
                _held(db,row,now,"awaiting_customer")
                # An inbound customer message can land between native acceptance and finish.
                actor = _principal(db,store,row["link_id"],row["owner"],row["group_id"],*scope)
                if actor and _delivery_mode(db,actor,now)=={"mode":"text"}:
                    db.execute("UPDATE chat_subscriptions SET notice_accepted=0,reason=NULL,state='due' WHERE handle=?",(row["handle"],))
                return {"state":cmd.outcome}
            db.execute("""UPDATE chat_subscriptions SET state=?,lease_end=NULL,reason=?,updated=?,manual=NULL,
                       last_occurrence=max(last_occurrence,occurrence) WHERE handle=?""",
                       (cmd.outcome,"unknown_delivery" if cmd.outcome=="uncertain" else None,now,row["handle"]))
            return {"state":cmd.outcome}
        if cmd.op == "claim":
            occurrence = _due(db,store,row,now,zone,claim=True)
            if occurrence is None:
                raise Conflict()
        elif state != "claimed":
            raise Conflict()
        actor = _principal(db,store,row["link_id"],row["owner"],row["group_id"],*scope)
        spec = json.loads(row["event_spec"])
        if not _permit_kind(actor,spec.get("kind","scheduled")):
            return _held(db,row,now,"link_or_grant_changed")
        kind = spec.get("kind")
        if kind == chat_operator_notices.KIND:
            if not chat_operator_notices.prepare(db,store,row,actor,occurrence,now,zone,claim=cmd.op=="claim"):
                return _held(db,row,now,"operator_notice_changed")
            spec = json.loads(db.execute('SELECT event_spec FROM chat_subscriptions WHERE handle=?',(row['handle'],)).fetchone()[0])
        if kind in chat_call_feed.MANAGED_KINDS:
            prefs = chat_call_feed._settings_in(db, store, actor)
            if not chat_call_feed.eligible(db, store, actor, prefs, now, zone, kind):
                return _held(db, row, now, "feed_settings_changed")
            if kind == chat_call_feed.DIGEST_KIND and cmd.op == "attempt":
                due = latest(now, max(row["created"], row["last_occurrence"]), zone, list(range(7)), prefs.digest_at)
                if due != occurrence:
                    return _held(db, row, now, "feed_settings_changed")
            spec["feed_settings"] = prefs
            if kind == chat_call_feed.EVENT_KIND:
                if occurrence <= row["last_occurrence"]:
                    return _held(db, row, now, "feed_settings_changed")
                batch = chat_feed_pacing.pending(db,row,actor,prefs,now,zone)
                if batch is not None and batch["last_seq"] == occurrence:
                    spec["batch"] = batch["batch"]
                if cmd.op=="attempt" and row["feed_batch"] != spec.get("batch"):
                    return _held(db,row,now,"feed_settings_changed")
        after = row["window_start"]
        if cmd.op == "claim" and not (row["manual"] and occurrence==row["occurrence"] and after is not None):
            after = max(row["last_occurrence"],row["created"])
        mode = _delivery_mode(db,actor,now)
        if mode is None:
            if cmd.op == "claim":
                db.execute("UPDATE chat_subscriptions SET occurrence=?,window_start=? WHERE handle=?",
                           (occurrence,after,row["handle"]))
            return _held(db,row,now,"customer_window_unverified")
        if (kind == chat_operator_notices.KIND and mode["mode"] == "template"
                and chat_operator_notices.template_waiting(db,row["link_id"])):
            return _held(db,row,now,"awaiting_customer")
        if cmd.op == "claim":
            receipt = secrets.token_urlsafe(32)
            db.execute("""UPDATE chat_subscriptions SET state='claimed',reason=NULL,receipt=?,occurrence=?,
                       lease_end=?,updated=?,receipt_generation=?,delivery_mode=?,window_start=?,feed_batch=? WHERE handle=?""",
                       (_digest(receipt),occurrence,now+LEASE,now,cmd.generation,mode["mode"],after,spec.get("batch"),row["handle"]))
        else:
            receipt = cmd.receipt
        return actor, occurrence, receipt, mode, spec, after


async def _report_text(principal, occurrence):
    zone = ZoneInfo(_zone())
    local = datetime.fromtimestamp(occurrence, zone)
    start = datetime.combine(local.date(), civil_time.min, zone)
    from assistant.tools.calls import call_stats_window
    from assistant.dispatcher import ToolError

    try:
        stats = await call_stats_window(
            principal, start.astimezone(timezone.utc), local.astimezone(timezone.utc), by_agent=True
        )
    except ToolError:
        raise Conflict() from None
    text = (
        f"{local:%Y-%m-%d} through {local:%H:%M} ({zone}): {stats['total']} calls, "
        f"{stats['answered']} confirmed answered, {stats['failed']} failed, "
        f"{stats['transferred']} transferred. Average duration "
        f"{round(stats['avg_duration_seconds'])} seconds."
    )
    if stats["by_agent"]:
        breakdown = ", ".join(f"{item['agent']} ({item['calls']})" for item in stats["by_agent"])
        text += f" By Agent: {breakdown}."
    return text


def _authorize_payload(cmd, actor, occurrence, receipt, mode, text, card=None, feed_settings=None, batch_handle=None, source_available=True, wait_text=None):
    # Projection can perform I/O. Check the same lease, identity and current grants afterwards.
    call_key = card.pop("_call_key", None) if isinstance(card, dict) else None
    replace = None
    store = chat_links._store()
    with store.transaction() as db:
        now = int(_now())
        _expire(db,now)
        row = db.execute("SELECT * FROM chat_subscriptions WHERE receipt=? AND state='claimed' AND occurrence=?",
                         (_digest(receipt),occurrence)).fetchone()
        if not row:
            raise Conflict()
        if row["paused"] or not chat_authority.current_in(db,store,actor):
            return _held(db,row,now,"link_or_grant_changed")
        spec = json.loads(row["event_spec"])
        if spec.get("kind") == "alert" and quiet_now(now, _zone(), spec.get("quiet_start"), spec.get("quiet_end")):
            return _held(db, row, now, "quiet_hours")
        kind = spec.get("kind")
        if kind == chat_operator_notices.KIND and not chat_operator_notices.authorize(
            db,store,row,actor,occurrence,now,_zone()):
            return _held(db,row,now,"operator_notice_changed")
        feed = kind in chat_call_feed.MANAGED_KINDS
        if feed and not chat_call_feed.eligible(db, store, actor, feed_settings, now, _zone(), kind):
            return _held(db, row, now, "feed_settings_changed")
        if not source_available:
            return _held(db, row, now, "source_unavailable")
        if kind == chat_call_feed.EVENT_KIND and occurrence <= row["last_occurrence"]:
            return _held(db, row, now, "feed_settings_changed")
        batch = None
        if batch_handle is not None:
            batch = chat_feed_pacing.pending(db, row, actor, feed_settings, now, _zone())
            if batch is None or batch["batch"] != batch_handle or batch["last_seq"] != occurrence:
                return _held(db, row, now, "feed_settings_changed")
            if cmd.op == "attempt" and mode["mode"] == "text":
                card = chat_feed_pacing.card(db, batch, actor)
        if mode["mode"] == "text" and not text and not (feed and (card is not None or cmd.op == "claim")):
            return _held(db, row, now, "source_unavailable")
        if _delivery_mode(db, actor, now) != mode:
            return _held(db, row, now, "customer_window_unverified")
        if cmd.op == "attempt":
            if (kind == chat_operator_notices.KIND and mode['mode']=='template'
                    and not chat_operator_notices.reserve_template(db,row,now)):
                return _held(db,row,now,"awaiting_customer")
            if kind == chat_operator_notices.KIND and mode['mode']=='text':
                if (spec["notice"]["alert_kind"] in {"unanswered_transfer", "callback_requested"}
                        and spec["notice"]["phase"] == "resolved"
                        and text != chat_operator_notices.text(spec, actor, db=db)):
                    return _held(db,row,now,"followup_changed")
                if not chat_operator_notices.authorize(db,store,row,actor,occurrence,now,_zone(),consume=True):
                    return _held(db,row,now,"operator_notice_changed")
                from services import chat_notice_actions, chat_wait_details
                if "ended_seq" in spec["notice"]:
                    card=None
                elif (spec["notice"]["alert_kind"] == "caller_waiting"
                        and spec["notice"]["phase"] == "opened"):
                    card = chat_wait_details.card(actor, spec["notice"], text)
                    if (card is not None
                            and isinstance(wait_text, chat_wait_details.PrivateText)
                            and now - 5 <= wait_text.observed_at <= now + 2
                            and actor.has("calls.content")
                            and chat_wait_details.disclosed_in(db, actor)):
                        text += " " + wait_text
                        card["fields"] = [["Caller waiting", text]]
                elif spec["notice"]["alert_kind"] in {"phone_line_down","extension_offline"}:
                    from services import chat_pbx_alert_details
                    card=chat_pbx_alert_details.card(actor,spec["notice"],text)
                elif (spec["notice"]["alert_kind"] in {"callback_requested", "unanswered_transfer"}
                        and "call_alert_details" not in cmd.operator_buttons):
                    # Do not mint a History reference a legacy bot cannot offer.
                    card = None
                else:
                    card = chat_notice_actions.card(db, actor, spec["notice"], now, text)
                if card is not None:
                    from services import chat_operator_cards
                    if chat_operator_cards.supports(card, cmd.operator_buttons):
                        text = None
                    else:
                        if spec["notice"]["alert_kind"] == "caller_waiting":
                            text += " To view details in this direct chat, send " + chat_wait_details.command(actor, spec["notice"]) + "."
                        if spec["notice"]["alert_kind"] in {"phone_line_down","extension_offline"}:
                            from services import chat_pbx_alert_details
                            text += " Open AVA privately for current status and next steps, or send " + chat_pbx_alert_details.command(actor,spec["notice"]) + "."
                        card = None
            if feed:
                individual = kind == chat_call_feed.EVENT_KIND and batch is None and mode["mode"] == "text"
                if not chat_feed_pacing.reserve(db, row, now, individual=individual):
                    return _held(db, row, now, "feed_pacing")
                if individual:
                    from services import call_feed_actions

                    batch_handle = chat_feed_pacing.create(
                        db, row, actor, feed_settings, [(occurrence, card["_record_id"])], now, _zone(), grouped=False
                    )
                    card = call_feed_actions.for_delivery(db, actor, card, occurrence, now)
                    from services import chat_live_calls

                    # The final card replaces this person's live call card where the channel can edit.
                    replace = chat_live_calls.final_ref(actor, call_key)
                if batch_handle is not None and mode["mode"] == "text":
                    db.execute(
                        "UPDATE chat_feed_batches SET visible=1,receipt=?,expires=? WHERE batch=?",
                        (_digest(receipt), now + chat_feed_pacing.LIST_LIFETIME, batch_handle),
                    )
                if mode["mode"] == "text":
                    text = chat_feed_pacing.delivery_guidance(
                        db, row, actor, feed_settings, now, _digest(receipt), card, text
                    )
            if row["group_id"] is None:
                from services.chat_approval import advance_outbound

                advance_outbound(db, row["link_id"])
            db.execute(
                "UPDATE chat_subscriptions SET state='attempted',lease_end=?,updated=?,delivery_mode=? WHERE handle=?",
                (now + LEASE, now, mode["mode"], row["handle"]),
            )
        confirm_room = cmd.op == "attempt" and kind == chat_call_feed.EVENT_KIND and actor.channel == "slack" and mode["mode"] == "text"
        return {**({"confirm_room": True} if confirm_room else {}),
                "receipt":receipt,"destination":actor.group_id or actor.external_id,
                "destination_kind":"group" if actor.group_id else "direct",**mode,**({"text":text} if text is not None else {}),**({"card":card} if card is not None else {}),
                **({"replace":replace} if replace is not None and card is not None else {})}


async def exchange(payload):
    cmd = _OPERATION.validate_python(payload)
    prepared = await asyncio.to_thread(_prepare,cmd)
    if isinstance(prepared,dict):
        return prepared
    actor, occurrence, receipt, mode, spec, after = prepared
    text = card = wait_text = None
    source_available = True
    if mode["mode"]=="text":
        kind = spec.get("kind", "scheduled")
        if kind == chat_operator_notices.KIND:
            text = chat_operator_notices.text(spec, actor)
            if (cmd.op == "attempt"
                    and spec["notice"].get("alert_kind") == "caller_waiting"
                    and spec["notice"].get("phase") == "opened"
                    and "ended_seq" not in spec["notice"]):
                from services import chat_wait_details
                wait_text = await chat_wait_details.private_text(actor, spec["notice"])
        elif kind == chat_call_feed.EVENT_KIND:
            if cmd.op == "attempt":
                if "batch" in spec:
                    source_available = await asyncio.to_thread(chat_call_feed.history_available)
                else:
                    prefs = spec["feed_settings"]
                    card = await chat_call_feed.read_event(actor, occurrence, _zone(), prefs.level, prefs.card_fields)
        elif kind == chat_call_feed.DIGEST_KIND:
            if cmd.op == "attempt":
                from services.chat_call_digest import render

                text = await asyncio.to_thread(render, actor, after, occurrence, _zone())
        elif kind == "scheduled":
            text = await _report_text(actor,occurrence)
            if cmd.op == "attempt":
                from services.chat_report_events import report_narrative
                end = datetime.fromtimestamp(occurrence, ZoneInfo(_zone()))
                start = datetime.combine(end.date(), civil_time.min, end.tzinfo)
                highlight = await report_narrative(actor, start, end)
                if highlight:
                    text += " " + highlight
        else:
            from services.chat_report_events import project_event
            text = await project_event(actor,spec,after=after,occurrence=occurrence)
    return await asyncio.to_thread(
        _authorize_payload, cmd, actor, occurrence, receipt, mode, text, card, spec.get("feed_settings"), spec.get("batch"), source_available, wait_text
    )


def _held_snapshot(owner, handle):
    store = chat_links._store()
    with store.transaction() as db:
        row = db.execute(
            """SELECT * FROM chat_subscriptions WHERE owner=? AND handle=?
            AND channel='whatsapp' AND group_id IS NULL AND paused=0 AND state='held'
            AND reason IN ('customer_window_unverified','template_unavailable','awaiting_customer')
            """,
            (owner, handle),
        ).fetchone()
        if not row:
            raise Conflict()
        actor = _principal(db, store, row["link_id"], owner, None, row["channel"], row["binding"])
        spec = json.loads(row["event_spec"])
        kind = spec.get("kind", "scheduled")
        if kind == chat_operator_notices.KIND:
            raise Conflict()  # Managed operator notices are never caller-authored reports.
        if not _permit_kind(actor, kind):
            raise Conflict()
        config = db.execute("SELECT settings FROM chat_channel_settings WHERE channel='whatsapp'").fetchone()
        if not config or json.loads(config[0]).get("mode") != "WHATSAPP-BUSINESS":
            raise Conflict()
        if _delivery_mode(db, actor, int(_now())) == {"mode": "text"}:
            raise Conflict()
        after = row["window_start"]
        occurrence = row["occurrence"]
        if occurrence is None or (
            row["reason"] == "customer_window_unverified" and occurrence <= row["last_occurrence"]
        ):
            # Older closed-window claims did not retain the occurrence. Bound
            # reconstruction to the original hold time, never today's report.
            after = max(row["created"], row["last_occurrence"])
            if kind == "scheduled":
                occurrence = row["manual"] or latest(
                    row["updated"], after, _zone(), json.loads(row["weekdays"]), row["local_time"]
                )
            else:
                from services.chat_report_events import latest_event

                occurrence = latest_event(db, actor, spec, after=after, now=row["updated"])
            if occurrence is None:
                raise Conflict()
        return actor, spec, occurrence, after, row["version"]


async def held_content(owner, handle, *, session=None):
    """Open the still-held occurrence without changing channel delivery state."""
    snapshot = await asyncio.to_thread(_held_snapshot, owner, handle)
    actor, spec, occurrence, after, _ = snapshot
    if session is not None:
        from dataclasses import replace

        actor = replace(actor, capabilities=actor.capabilities & session.capabilities)
        if not actor.has("calls.read") or not _permit_kind(actor, spec.get("kind", "scheduled")):
            raise chat_links.Refused()
    if spec.get("kind", "scheduled") == "scheduled":
        text = await _report_text(actor, occurrence)
    else:
        from services.chat_report_events import project_event

        text = (
            await project_event(actor, spec, after=after, occurrence=occurrence)
            if after is not None
            else None
        )
    if not text or snapshot != await asyncio.to_thread(_held_snapshot, owner, handle):
        raise Conflict()
    return {"text": text}
