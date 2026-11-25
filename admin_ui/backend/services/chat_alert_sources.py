"""Bounded read-only adapters for P2. No transcript/number/tool-text inference."""
import asyncio
from concurrent.futures import Future
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime,timezone
import hashlib,hmac,json,os,re,sqlite3,threading,time
from pathlib import Path
from services import chat_alert_conditions as rules
from services.pbx_state import PBXStateClient

MAX_ROWS=500
LOCAL_TIMEOUT=4
_client=PBXStateClient()
_client_lock=asyncio.Lock()
_io=threading.BoundedSemaphore(1)

@dataclass(frozen=True)
class Observation:
    evidence:object
    driver:str
    history_record: str | None = None

@dataclass(frozen=True)
class Batch:
    observations:tuple[Observation,...]
    queues_known:bool=False
    queue_observed_at:float|None=None
    daily:object|None=None


def reference(key,kind,value):
    digest=hmac.new(key,(kind+'\0'+str(value)).encode(),hashlib.sha256).hexdigest()
    # Alphabetic encoding avoids phone-shaped numeric runs in opaque keys.
    return kind+':'+''.join(chr(97+int(c,16)) for c in digest)


def _config():
    from services.onboarding import effective_config
    return effective_config()


def _roster():
    from services.agent_writes import _agent_reader
    from services.viewer_projection import display_id
    with _agent_reader() as db:
        if db is None:return None
        rows=db.execute('SELECT slug,tools_json,tool_configs_json FROM agents WHERE is_active=1 ORDER BY slug LIMIT 501').fetchall()
        if len(rows)>MAX_ROWS:return None
        return [dict(row) for row in rows if display_id(row['slug'],None)]


def transfer_phones(agent, cfg):
    """Effective local transfer phone IDs and extension numbers with an ambiguous dial string."""
    from src.tools.runtime_config import resolve_agent_tool_config

    if len(agent["tools_json"] or "") > 16384 or len(agent["tool_configs_json"] or "") > 65536:
        return None
    selected = json.loads(agent["tools_json"] or "[]")
    if not isinstance(selected, list) or any(not isinstance(name, str) for name in selected):
        return None
    if not {
        "blind_transfer",
        "attended_transfer",
        "live_agent_transfer",
    }.intersection(selected):
        return set(), set()
    effective = resolve_agent_tool_config(cfg, agent["tool_configs_json"]).config
    transfer = (effective.get("tools") or {}).get("transfer") or {}
    if transfer.get("enabled") is False:
        return set(), set()
    technology = transfer.get("technology", "PJSIP")
    destinations = transfer.get("destinations") or {}
    internal = ((effective.get("tools") or {}).get("extensions") or {}).get(
        "internal"
    ) or {}
    if (
        not isinstance(destinations, dict)
        or not isinstance(internal, dict)
        or len(destinations) > 500
        or len(internal) > 500
    ):
        return None
    candidates = []
    if {"blind_transfer", "attended_transfer"}.intersection(selected):
        candidates += [
            (d.get("target"), d)
            for d in destinations.values()
            if isinstance(d, dict) and d.get("type") == "extension"
        ]
    if "live_agent_transfer" in selected:
        override = transfer.get("live_agent_destination_key")
        if override and isinstance(destinations.get(override), dict):
            d = destinations[override]
            if d.get("type") == "extension":
                candidates.append((d.get("target"), d))
        else:
            candidates += [
                (str(k), d)
                for k, d in internal.items()
                if isinstance(d, dict) and d.get("transfer") is not False
            ]
            # Legacy fallback may select a uniquely marked transfer destination.
            legacy = [
                d
                for k, d in destinations.items()
                if isinstance(d, dict)
                and (d.get("live_agent") is True or k == "live_agent")
            ]
            if len(legacy) == 1 and legacy[0].get("type") == "extension":
                candidates.append((legacy[0].get("target"), legacy[0]))
    identities, uncertain = set(), set()
    for target, destination in candidates:
        if not isinstance(target, str) or not re.fullmatch(r"[0-9]{1,6}", target):
            continue
        config = (
            destination
            if destination.get("dial_string")
            else internal.get(target, {})
        )
        if not isinstance(config, dict):
            return None
        explicit = config.get("dial_string") or config.get("device_state_id")
        tech = config.get("device_state_tech")
        inferred = (tech if tech and tech != "auto" else technology) + "/" + target
        if explicit:
            if not re.fullmatch(r"(PJSIP|SIP)/" + re.escape(target), str(explicit)):
                uncertain.add(target)
                continue
            inferred = explicit
        if re.fullmatch(r"(PJSIP|SIP)/[0-9]{1,6}", inferred):
            identities.add(inferred)
        else:
            uncertain.add(target)
    return identities, uncertain


def _extension_targets(roster):
    cfg = _config()
    targets = set()
    for agent in roster:
        inventory = transfer_phones(agent, cfg)
        if inventory is None or inventory[1]:
            return None
        targets.update(tuple(phone.split("/")) for phone in inventory[0])
        if len(targets) > MAX_ROWS:
            return None
    return targets


def _stamp(value):
    try:
        date=datetime.fromisoformat(value.replace('Z','+00:00'))
        return date.replace(tzinfo=timezone.utc).timestamp() if date.tzinfo is None else date.timestamp()
    except (TypeError,ValueError,OverflowError,AttributeError):return None


def transfer_observations(transfer, call_id, key, now, record_id=None):
    """Read correlated transfer outcomes without looking at tool or dialplan text."""
    if not isinstance(transfer, dict):
        return []
    rows = transfer.get("observations", [transfer])
    if not isinstance(rows, list) or len(rows) > 400:
        return []
    requested = set()
    terminal = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        kind, attempt = row.get("kind"), row.get("attempt")
        if not isinstance(kind, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", kind):
            continue
        if type(attempt) is not int or not 1 <= attempt <= 100:
            continue
        identity = kind, attempt
        if row.get("state") == "requested":
            requested.add(identity)
        elif row.get("state") == "answered" and row.get("source") == "asterisk":
            # Historical records can contain only the final answered observation.
            terminal[identity] = "answered"
        elif (
            kind == "attended_transfer" and identity in requested
            and row.get("state") == "failed" and row.get("outcome") == "unanswered"
            and row.get("source") in ("asterisk", "engine")
        ):
            terminal.setdefault(identity, "unanswered")

    result = []
    for (kind, attempt), outcome in terminal.items():
        subject = reference(key, "transfer", f"{call_id}\0{kind}\0{attempt}")
        evidence = rules.Transfer(subject=subject, observed_at=now, known=True, outcome=outcome)
        result.append(Observation(evidence, "history_transfer", record_id))
    return result


def _history(now,roster,key,failure_window=300):
    if os.getenv('CALL_HISTORY_ENABLED','true').lower() not in {'1','yes','true'}:return (),False
    path=Path(os.getenv('CALL_HISTORY_DB_PATH') or '/app/data/call_history.db')
    if path.is_symlink() or not path.is_file():return (),False
    from src.core.call_history import ordinary_call_predicate
    from src.core.call_stages import compute_stages
    slugs={r['slug'] for r in roster or ()};grouped={slug:[] for slug in slugs};observations=[]
    with closing(sqlite3.connect(path.absolute().as_uri()+'?mode=ro',uri=True,timeout=1)) as db:
        db.row_factory=sqlite3.Row;db.execute('BEGIN')
        deadline=time.monotonic()+2
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),10000)
        predicate=ordinary_call_predicate(db)
        cutoff=datetime.fromtimestamp(now-failure_window,timezone.utc).isoformat()
        rows=db.execute(f'''SELECT id,call_id,context_name,routing_method,start_time,end_time,
            CASE WHEN length(diagnostics_snapshot)<=65536 THEN diagnostics_snapshot END AS diagnostics_snapshot
            FROM call_records WHERE {predicate} AND julianday(end_time)>=julianday(?)
            ORDER BY end_time DESC,id LIMIT 501''',(cutoff,)).fetchall()
        complete=len(rows)<=MAX_ROWS
        if complete:
            for row in rows:
                agent=row['context_name'];start=_stamp(row['start_time']);end=_stamp(row['end_time'])
                if not isinstance(row['call_id'],str) or not 1<=len(row['call_id'])<=256:continue
                if agent not in slugs or row['routing_method']!='ai_agent' or start is None or end is None or not start<=end<=now:continue
                try:snapshot=json.loads(row['diagnostics_snapshot'] or '{}')
                except (ValueError,TypeError):continue
                if not isinstance(snapshot,dict) or not isinstance(snapshot.get('stage_events'),dict) or snapshot['stage_events'].get('v')!=1:continue
                for stage in compute_stages(dict(row)):
                    if stage.status not in {'failed','ok'} or stage.at_ms is None:continue
                    at=start+stage.at_ms/1000
                    if not start<=at<=end:continue
                    grouped[agent].append(rules.Call(id=reference(key,'call',row['call_id']),at=at,stage=stage.name,outcome='failed' if stage.status=='failed' else 'succeeded',verified=True))
                observations.extend(transfer_observations(
                    snapshot["stage_events"].get("transfer"), row["call_id"], key, now, row["id"]
                ))
        note_columns={r[1] for r in db.execute("PRAGMA table_info(call_notes)")}
        if {"id","record_id","done","kind","origin","follow_up"}<=note_columns:
            cutoff=datetime.fromtimestamp(now-7*86400,timezone.utc).isoformat()
            notes=db.execute(f'''SELECT n.id,n.done,n.record_id FROM call_notes n JOIN call_records c ON c.id=n.record_id
                WHERE n.kind='call_back' AND n.origin='agent' AND n.follow_up=1
                AND c.routing_method IS NOT 'system_phone' AND julianday(c.start_time)>=julianday(?)
                ORDER BY n.id LIMIT 501''',(cutoff,)).fetchall()
            if len(notes)<=MAX_ROWS:
                observations += [Observation(rules.Callback(subject=reference(key,'callback',r['id']),observed_at=now,known=True,source='agent_callback_note',completed=bool(r['done'])),'callback_note',r['record_id']) for r in notes if r['done'] in (0,1)]
    if roster is not None:
        observations += [Observation(rules.Failures(subject=slug,observed_at=now,known=complete and len(grouped[slug])<=500,calls=tuple(grouped[slug]) if len(grouped[slug])<=500 else ()),'history_agent') for slug in sorted(slugs)]
    return tuple(observations),complete


def _activity(now, key, policy=None):
    if os.getenv("CALL_HISTORY_ENABLED", "true").lower() not in {"1", "yes", "true"}:
        return ()
    if policy is not None and not policy["enabled"].get("unusual_activity", False):
        return ()
    from services import chat_activity_source

    thresholds = rules.Thresholds(**(policy.get("thresholds", {}) if policy else {}))
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    snapshot = chat_activity_source.read_history(path, now=now, key=key)
    repeats = chat_activity_source.repeat_evidence(snapshot, now=now, thresholds=thresholds)
    observations = [Observation(event, "history_repeat") for event in repeats]
    volume = chat_activity_source.saved_volume_evidence(path, now=now, key=key, thresholds=thresholds)
    if volume is not None:
        observations.append(Observation(volume, "history_saved_volume"))
    return tuple(observations)


def _local(now,key,policy=None):
    roster=_roster();targets=None
    try:targets=_extension_targets(roster) if roster is not None else None
    except (ValueError,TypeError,OSError,KeyError):pass
    try:history,_=_history(now,roster,key,policy["thresholds"]["failure_window"] if policy is not None else 300)
    except (sqlite3.Error,OSError,ValueError,TypeError):
        history=tuple(Observation(rules.Failures(subject=r['slug'],observed_at=now,known=False,calls=()),'history_agent') for r in roster or ())
    return targets, history + _activity(now, key, policy)

async def _bounded_local(now,key,policy=None):
    if not _io.acquire(blocking=False):return None,()
    future=Future()
    def worker():
        try:
            if not future.set_running_or_notify_cancel():return
            future.set_result(_local(now,key,policy))
        except Exception:future.set_result((None,()))
        finally:_io.release()
    try:threading.Thread(target=worker,daemon=True,name='pbx-alert-evidence').start()
    except Exception:_io.release();return None,()
    try:return await asyncio.wait_for(asyncio.wrap_future(future),LOCAL_TIMEOUT)
    except TimeoutError:return None,()

async def collect(*,now,key,policy=None,clock=None):
    if policy is not None and not any(policy["enabled"].values()):
        return Batch(())
    async def pbx():
        if policy is not None and not (
            policy["enabled"]["caller_waiting"] or policy["enabled"]["extension_offline"]
        ):
            return None
        try:
            async with asyncio.timeout(4):
                async with _client_lock:return await _client.read()
        except (TimeoutError,OSError,ValueError):return None
    snapshot,(targets,history)=await asyncio.gather(pbx(),_bounded_local(now,key,policy))
    # Awaited reads may finish after the cycle began. Use a local receive
    # clock for freshness/daily assessment, while explicit test clocks stay fixed.
    if clock is not None:
        now=clock()
    from services import pbx_registration_monitor
    registration = await asyncio.to_thread(pbx_registration_monitor.observations, key, now)
    observations = [*history, *registration]
    known=snapshot is not None and snapshot.coverage.state=='known'
    if snapshot is not None:
        stamp=snapshot.observed_at if snapshot.observed_at is not None else now
        if targets is not None:
            if policy is not None and policy["selected_extensions"]:
                selected = set(policy["selected_extensions"])
                observed_targets = {identity for identity in targets if "/".join(identity) in selected}
            else:
                observed_targets = targets
            lookup={(e.technology,e.resource):e for e in snapshot.endpoints}
            for identity in sorted(observed_targets):
                endpoint=lookup.get(identity)
                observations.append(Observation(rules.Extension(subject=reference(key,'extension','/'.join(identity)),observed_at=stamp,known=known,state={'online':'good','offline':'bad'}.get(endpoint.state if endpoint else '', 'unknown'),configured=True),'configured_extension'))
        for waiter in snapshot.waiters:
            start = stamp - waiter.wait_seconds if waiter.wait_seconds is not None else None
            observations.append(Observation(rules.Waiter(subject=reference(key, 'wait', waiter.subject),
                observed_at=stamp, known=known and waiter.state=='known',
                reason=waiter.reason if waiter.reason!='unknown' else 'ringing', start_at=start,
                coverage_since=start), 'ava_owned_wait'))
        for queue in snapshot.queues:
            subject=reference(key,'wait',queue.channel_id+'\0'+queue.queue)
            start=stamp-queue.wait_seconds if known and queue.state=='known' and queue.wait_seconds is not None and 0<=queue.wait_seconds<=stamp else None
            observations.append(Observation(rules.Waiter(subject=subject,observed_at=stamp,known=known,reason='queue',start_at=start,coverage_since=start),'p1_queue'))
    from services import chat_daily_health
    daily=await chat_daily_health.collect(now=now,policy=policy,pbx=snapshot,targets=targets,clock=clock)
    return Batch(tuple(observations),bool(known),snapshot.observed_at if snapshot is not None else None,daily)
