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

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator
from services import chat_authority, chat_links
from src.core.call_history import get_call_history_store_async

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
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(min_length=1, max_length=7)
    local_time: str = Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")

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
    op: Literal["attempt"]
    receipt: Receipt


class Finish(Scope):
    op: Literal["finish"]
    receipt: Receipt
    outcome: Literal["sent","held","uncertain"]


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


def subscribe(owner, spec):
    store = chat_links._store()
    with store.transaction() as db:
        link = db.execute("SELECT channel,installation_binding FROM chat_links WHERE id=? AND account_id=?",
                          (spec.link_id,owner)).fetchone()
        if not link or not _principal(db,store,spec.link_id,owner,spec.group_id,*link):
            raise chat_links.Refused()
        if db.execute("SELECT count(*) FROM chat_subscriptions WHERE owner=?", (owner,)).fetchone()[0] >= 32:
            raise chat_links.RateLimited()
        handle = uuid.uuid4().hex
        now = int(_now())
        db.execute("""INSERT INTO chat_subscriptions(handle,owner,link_id,channel,binding,group_id,
                   weekdays,local_time,created,updated) VALUES(?,?,?,?,?,?,?,?,?,?)""",
                   (handle,owner,spec.link_id,*link,spec.group_id,json.dumps(spec.weekdays),spec.local_time,now,now))
        return {"handle":handle}


def _expire(db, now):
    # No durable send attempt means retry is safe. A recorded attempt may have reached the peer.
    db.execute("""UPDATE chat_subscriptions SET state='due',receipt=NULL,lease_end=NULL
               WHERE state='claimed' AND lease_end<=?""",(now,))
    db.execute("""UPDATE chat_subscriptions SET state='uncertain',reason='unknown_delivery',
               last_occurrence=max(last_occurrence,occurrence),manual=NULL,lease_end=NULL
               WHERE state='attempted' AND lease_end<=?""",(now,))


def mine(owner):
    store = chat_links._store()
    with store.transaction() as db:
        _expire(db,int(_now()))
        rows = db.execute("""SELECT s.handle, s.link_id, s.channel, s.group_id, s.local_time, s.weekdays,
            s.version, s.paused, s.state, s.reason, s.last_occurrence, i.binding IS NULL AS inactive
            FROM chat_subscriptions s LEFT JOIN active_chat_installations i
            ON s.channel=i.channel AND s.binding=i.binding WHERE s.owner=? ORDER BY s.created,s.handle""",(owner,))
        result = []
        for row in rows:
            item = dict(row)
            item["weekdays"] = json.loads(item["weekdays"])
            if item.pop("inactive"):
                item.update(paused=True,reason="installation_changed")
            item["paused"] = bool(item["paused"])
            result.append(item)
        return result


def edit(owner, handle, cmd):
    store = chat_links._store()
    with store.transaction() as db:
        now = int(_now())
        _expire(db, now)
        row = db.execute("SELECT * FROM chat_subscriptions WHERE owner=? AND handle=? AND version=?",
                         (owner,handle,cmd.version)).fetchone()
        if not row or row["state"]=="attempted":
            raise Conflict()
        spec = cmd.schedule
        if spec and (spec.link_id != row["link_id"] or spec.group_id != row["group_id"]):
            raise Conflict()
        if not cmd.paused and not _principal(db,store,row["link_id"],owner,row["group_id"],row["channel"],row["binding"]):
            raise chat_links.Refused()
        db.execute("""UPDATE chat_subscriptions SET weekdays=?,local_time=?,paused=?,receipt=NULL,
            lease_end=NULL,manual=NULL,state='scheduled',reason=NULL,created=?,updated=?,version=version+1
            WHERE handle=?""",(json.dumps(spec.weekdays) if spec else row["weekdays"],
            spec.local_time if spec else row["local_time"],int(cmd.paused),now,now,handle))
        return {"version":cmd.version+1}


def cancel(owner, handle, version):
    with chat_links._store().transaction() as db:
        _expire(db,int(_now()))
        changed = db.execute("DELETE FROM chat_subscriptions WHERE owner=? AND handle=? AND version=? "
                             "AND state!='attempted'",(owner,handle,version))
        if not changed.rowcount:
            raise Conflict()


def send_now(owner, handle):
    with chat_links._store().transaction() as db:
        now = int(_now())
        _expire(db,now)
        changed = db.execute("""UPDATE chat_subscriptions SET manual=?,state='due',reason=NULL,receipt=NULL,notice_accepted=0,
            updated=? WHERE handle=? AND owner=? AND paused=0 AND state NOT IN ('claimed','attempted')
            AND binding IN (SELECT binding FROM active_chat_installations)""",(now,now,handle,owner))
        if not changed.rowcount:
            raise Conflict()


def _due(row, now, zone):
    if row["paused"] or row["notice_accepted"] or row["state"] in {"claimed","attempted"}:
        return None
    if row["state"] == "held" and now < row["updated"] + LEASE:
        return None
    return row["manual"] or latest(now,max(row["created"],row["last_occurrence"]),zone,
                                   json.loads(row["weekdays"]),row["local_time"])


def _digest(receipt):
    return hashlib.sha256(receipt.encode("ascii")).hexdigest()


def _held(db, row, now, reason):
    db.execute("UPDATE chat_subscriptions SET state='held',reason=?,lease_end=NULL,updated=? WHERE handle=?",
               (reason,now,row["handle"]))
    return {"state":"held"}


def _prepare(cmd):
    now = int(_now())
    store = chat_links._store()
    zone = _zone()
    with store.transaction() as db:
        if not chat_links.active(db,cmd.channel,generation=cmd.generation,installation_binding=cmd.installation_binding):
            raise Conflict()
        _expire(db,now)
        scope = (cmd.channel,cmd.installation_binding)
        if cmd.op == "list":
            items = []
            for row in db.execute("SELECT * FROM chat_subscriptions WHERE channel=? AND binding=? ORDER BY updated,handle", scope):
                if _due(row,now,zone) is not None:
                    items.append({"handle":row["handle"],"state":"held" if row["state"]=="held" else "due"})
                if len(items) == 32:
                    break
            return {"items":items}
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
            if state=="held" and row["notice_accepted"] and cmd.outcome=="sent":
                return {"state":"sent"}
            if state == cmd.outcome:
                return {"state":state}
            if state != "attempted" and not (state=="claimed" and cmd.outcome=="held"):
                raise Conflict()
            if cmd.outcome=="held":
                reason = "template_unavailable" if row["delivery_mode"]=="template" else "delivery_unavailable"
                return _held(db,row,now,reason)
            if cmd.outcome=="sent" and row["delivery_mode"]=="template":
                db.execute("UPDATE chat_channel_settings SET template_verified=1 WHERE channel='whatsapp'")
                db.execute("UPDATE chat_subscriptions SET notice_accepted=1 WHERE handle=?", (row["handle"],))
                _held(db,row,now,"awaiting_customer")
                # An inbound customer message can land between native acceptance and finish.
                actor = _principal(db,store,row["link_id"],row["owner"],row["group_id"],*scope)
                if actor and _delivery_mode(db,actor,now)=={"mode":"text"}:
                    db.execute("UPDATE chat_subscriptions SET notice_accepted=0,reason=NULL,state='due' WHERE handle=?",(row["handle"],))
                return {"state":"sent"}
            db.execute("""UPDATE chat_subscriptions SET state=?,lease_end=NULL,reason=?,updated=?,manual=NULL,
                       last_occurrence=max(last_occurrence,occurrence) WHERE handle=?""",
                       (cmd.outcome,"unknown_delivery" if cmd.outcome=="uncertain" else None,now,row["handle"]))
            return {"state":cmd.outcome}
        if cmd.op == "claim":
            occurrence = _due(row,now,zone)
            if occurrence is None:
                raise Conflict()
        elif state != "claimed":
            raise Conflict()
        actor = _principal(db,store,row["link_id"],row["owner"],row["group_id"],*scope)
        if actor is None:
            return _held(db,row,now,"link_or_grant_changed")
        mode = _delivery_mode(db,actor,now)
        if mode is None:
            return _held(db,row,now,"customer_window_unverified")
        if cmd.op == "claim":
            receipt = secrets.token_urlsafe(32)
            db.execute("""UPDATE chat_subscriptions SET state='claimed',reason=NULL,receipt=?,occurrence=?,
                       lease_end=?,updated=?,receipt_generation=?,delivery_mode=? WHERE handle=?""",
                       (_digest(receipt),occurrence,now+LEASE,now,cmd.generation,mode["mode"],row["handle"]))
        else:
            receipt = cmd.receipt
        return actor, occurrence, receipt, mode


async def _report_text(principal, occurrence):
    zone = ZoneInfo(_zone())
    local = datetime.fromtimestamp(occurrence,zone)
    start = datetime.combine(local.date(),civil_time.min,zone)
    store = await get_call_history_store_async()
    stats = await store.get_stats(start_date=start.astimezone(timezone.utc),end_date=local.astimezone(timezone.utc),
                                  normalize_time=True,summary_only=True)
    if "total_calls" not in stats:
        raise Conflict()
    outcomes = stats.get("outcomes",{})
    failed = sum(outcomes.get(key,0) for key in ("error","abandoned","failed"))
    return (f"{local:%Y-%m-%d} through {local:%H:%M} ({zone}): {stats['total_calls']} calls, "
            f"{stats.get('answered',0)} confirmed answered, {failed} failed, "
            f"{outcomes.get('transferred',0)} transferred. Average duration "
            f"{round(stats.get('avg_duration_seconds') or 0)} seconds.")


def _authorize_payload(cmd, actor, occurrence, receipt, mode, text):
    # Projection can perform I/O. Check the same lease, identity and current grants afterwards.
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
        if _delivery_mode(db,actor,now) != mode:
            return _held(db,row,now,"customer_window_unverified")
        if cmd.op=="attempt":
            db.execute("UPDATE chat_subscriptions SET state='attempted',lease_end=?,updated=?,delivery_mode=? WHERE handle=?",
                       (now+LEASE,now,mode["mode"],row["handle"]))
        return {"receipt":receipt,"destination":actor.group_id or actor.external_id,
                "destination_kind":"group" if actor.group_id else "direct",**mode,**({"text":text} if mode["mode"]=="text" else {})}


async def exchange(payload):
    cmd = _OPERATION.validate_python(payload)
    prepared = await asyncio.to_thread(_prepare,cmd)
    if isinstance(prepared,dict):
        return prepared
    actor, occurrence, receipt, mode = prepared
    text = await _report_text(actor,occurrence) if mode["mode"]=="text" else None
    return await asyncio.to_thread(_authorize_payload,cmd,actor,occurrence,receipt,mode,text)
