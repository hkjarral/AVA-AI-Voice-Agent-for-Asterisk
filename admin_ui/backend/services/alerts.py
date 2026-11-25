"""Durable alert episodes for Home, system_health and notification consumers."""
import asyncio
from contextlib import asynccontextmanager, closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import os
import sqlite3
import time
import uuid

from services.accounts import account_db_path
from services.alert_providers import ProviderScope, configured_scope, provider_facts
from services.viewer_projection import display_id

_RULES = {
    "call_ava_caller_lockout": ("warning", "Call AVA caller locked out", "Repeated PIN failures locked a caller for 15 minutes.", "/asterisk#call-ava"),
    "call_ava_global_lockout": ("danger", "Call AVA disabled", "Repeated access failures disabled the phone interface. Review Call AVA settings to re-enable it.", "/asterisk#call-ava"),
    "provider_down": ("danger", "Provider unavailable", "Two consecutive readiness checks failed.", "/providers"),
    "agent_failing": ("danger", "Agent calls failing", "At least two of this agent’s last five calls failed.", "/history"),
    "service_restarted": ("info", "Service restarted", "The container reported a newer start time.", "/?view=topology"),
    "export_stalled": ("warning", "Call export needs attention", "The queue is overdue or contains quarantined records.", "/changes"),
    "chat_action_completed": ("info", "Chat action completed", "Review the approved action in AVA Bot.", "/ava-bot#operations"),
    "chat_action_unknown": ("warning", "Chat action needs checking", "Check the affected resource before making another request.", "/ava-bot#operations"),
    "chat_action_master": ("warning", "Chat actions changed", "Review the master switch in Operations.", "/ava-bot#operations"),
    "chat_change": ("warning", "Configuration changed from chat", "Review this revision in Change History.", "/changes"),
    "chat_report_held": ("warning", "WhatsApp delivery is on hold", "AVA is waiting for a customer reply or an approved template. Open AVA Bot and select Reports to check your subscriptions.", "/ava-bot"),
    "history_gap": ("warning", "Change history is incomplete", "Change History reported a gap.", "/changes"),
    "import_recovery": ("danger", "Backup import needs recovery", "An interrupted restore needs administrator attention.", "/changes"),
}
_RULES.update({
    "phone_line_down": ("danger", "Phone line needs checking", "The observed line is down. Check Asterisk; missed calls are unknown unless independently counted.", "/asterisk"),
    "extension_offline": ("warning", "Extension phone offline", "A configured transfer phone stopped being reachable. Check the extension and its phone.", "/asterisk"),
    "unanswered_transfer": ("info", "Transfer follow-up pending", "A recorded transfer was not answered. Open Call History to check the attempt.", "/history"),
    "caller_waiting": ("warning", "Caller waiting", "A caller has been waiting beyond the selected limit. Check the active call and any phone-system queue.", "/history"),
    "callback_requested": ("info", "Callback follow-up pending", "A caller requested a callback during the call. Open Call History to review the recorded request.", "/history"),
    "unusual_activity": ("warning", "Unusual call activity", "Verified call counts exceed the activity threshold. Review Call History.", "/history"),
    "daily_all_is_well": ("info", "Observed systems healthy", "Complete fresh observations report healthy systems. Open Home to inspect the evidence.", "/"),
})
_CALL_KINDS = "'agent_failing','unanswered_transfer','caller_waiting','callback_requested','unusual_activity'"
_CONTAINERS = {"ai_engine", "admin_ui", "local_ai_server"}
_EVENT_TTL = 24 * 3600
_now = time.time


@dataclass
class Facts:
    providers: dict | None = None
    provider_sample: str | None = None
    agents: dict | None = None
    starts: dict | None = None
    export: dict | None = None
    gap: bool | None = None
    recovery: bool | None = None
    provider_scope: ProviderScope | None = None
    held_chat_report: bool | None = None


def _starts():
    import docker
    result = {}
    # Query only the three product services. Existing container summaries
    # additionally inspect images, mounts and ports that this rule never needs.
    with closing(docker.from_env(timeout=2)) as client:
        for name in _CONTAINERS:
            try:
                state = client.containers.get(name).attrs.get("State") or {}
            except docker.errors.NotFound:
                continue
            stamp = state.get("StartedAt")
            if state.get("Running") and isinstance(stamp, str):
                result[name] = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    return result


def _pending_recovery():
    from services.backup_import import _locations
    from services.config_writers import _history_path
    for path in _locations(_history_path()):
        try:
            path.stat()
        except FileNotFoundError:
            continue
        if path.is_symlink():
            raise OSError("Recovery state unavailable")
        with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
            if db.execute("SELECT 1 FROM operations WHERE phase IN ('repair','accepting') LIMIT 1").fetchone():
                return True
    return False


def _held_chat_report():
    path = account_db_path()
    if path.is_symlink() or not path.is_file():
        return None
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='chat_subscriptions'").fetchone():
            return None
        return db.execute("""SELECT 1 FROM chat_subscriptions WHERE channel='whatsapp'
            AND state='held' AND paused=0 AND reason IN
            ('awaiting_customer','template_unavailable','customer_window_unverified') LIMIT 1""").fetchone() is not None


async def observe():
    from api import call_export, live_status
    from services.config_writers import history_incomplete
    from services.home_health import agent_health
    async def safe(job):
        try:
            return await asyncio.wait_for(job, timeout=8)
        except Exception:
            return None
    snapshot, agents, starts, export, gap, recovery, scope, held = await asyncio.gather(*map(safe, (
        live_status.get_live_status(), asyncio.to_thread(agent_health, require_observed_sources=True), asyncio.to_thread(_starts),
        call_export.get_export_status(), asyncio.to_thread(history_incomplete), asyncio.to_thread(_pending_recovery),
        asyncio.to_thread(configured_scope), asyncio.to_thread(_held_chat_report))))
    sample, providers = provider_facts(snapshot or {}, scope)
    return Facts(providers, sample, agents, starts, export.model_dump() if export else None, gap, recovery, scope, held)


def _path():
    return account_db_path().with_name("alerts.db")


@contextmanager
def _db():
    path = _path()
    if os.environ.get("AAVA_ADMIN_STATE_DIR") is None:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
    finally:
        os.close(fd)
    with closing(sqlite3.connect(path, timeout=3)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS alerts(id TEXT PRIMARY KEY,kind TEXT NOT NULL,subject TEXT NOT NULL,
            severity TEXT NOT NULL,summary TEXT NOT NULL,detail TEXT NOT NULL,first_seen REAL NOT NULL,last_seen REAL NOT NULL,
            state TEXT NOT NULL,acknowledged_by TEXT,acknowledged_at REAL)""")
        if db.execute("PRAGMA user_version").fetchone()[0] < 1:
            db.execute("ALTER TABLE alerts ADD COLUMN resolution_reason TEXT")
            db.execute("DROP INDEX IF EXISTS live_alert")
            db.execute("""CREATE UNIQUE INDEX live_alert ON alerts(kind,subject)
                          WHERE state != 'resolved' AND kind != 'service_restarted'""")
            db.execute("PRAGMA user_version=1")
        if db.execute("PRAGMA user_version").fetchone()[0] < 2:
            db.execute("CREATE TABLE IF NOT EXISTS checklist_dismissal (id INTEGER PRIMARY KEY CHECK(id=1))")
            db.execute("CREATE TABLE IF NOT EXISTS home_card_dismissals (card TEXT PRIMARY KEY)")
            db.execute("PRAGMA user_version=2")
        db.execute("CREATE INDEX IF NOT EXISTS alert_recency ON alerts(last_seen DESC,id)")
        db.execute("CREATE TABLE IF NOT EXISTS evaluator(id INTEGER PRIMARY KEY,claim TEXT,started REAL,until REAL)")
        db.execute("CREATE TABLE IF NOT EXISTS observations(kind TEXT,subject TEXT,sample TEXT,count INTEGER,PRIMARY KEY(kind,subject))")
        yield db


def _claim(now):
    with _db() as db:
        row = db.execute("SELECT * FROM evaluator WHERE id=1").fetchone()
        if row and row["started"] <= now and (now-row["started"] < 15 or row["until"] > now):
            return None
        claim = uuid.uuid4().hex
        db.execute("INSERT OR REPLACE INTO evaluator VALUES(1,?,?,?)", (claim,now,now+45))
        return claim


def _episode(db, kind, subject, condition, now, *, reason=None):
    if condition is None:
        return
    old = db.execute("SELECT id FROM alerts WHERE kind=? AND subject=? AND state!='resolved'", (kind,subject)).fetchone()
    if old:
        if condition:
            db.execute("UPDATE alerts SET last_seen=? WHERE id=?", (now,old[0]))
        else:
            db.execute("UPDATE alerts SET state='resolved',last_seen=?,resolution_reason=? WHERE id=?", (now,reason,old[0]))
    elif condition:
        severity, summary, detail, _ = _RULES[kind]
        db.execute("""INSERT INTO alerts(id,kind,subject,severity,summary,detail,first_seen,last_seen,state)
                      VALUES(?,?,?,?,?,?,?,?, 'open')""",
                   (uuid.uuid4().hex,kind,subject,severity,summary,detail,now,now))


def _providers(db, facts, now):
    observations = {r["subject"]:r for r in db.execute("SELECT * FROM observations WHERE kind='provider_down'")}
    observed = facts.providers or {}
    scope = facts.provider_scope
    if scope is not None:
        ongoing = {row[0] for row in db.execute(
            "SELECT subject FROM alerts WHERE kind='provider_down' AND state!='resolved'")}
        for subject in (observations.keys() | ongoing) - scope.used:
            removed = subject not in scope.configured
            if removed or scope.roster_known:
                _episode(db, "provider_down", subject, False, now,
                         reason="provider_removed" if removed else "provider_unused")
                db.execute("DELETE FROM observations WHERE kind='provider_down' AND subject=?", (subject,))
    for subject, ready in observed.items():
        if not display_id(subject,None) or type(ready) is not bool or not facts.provider_sample:
            continue
        sample = hashlib.sha256(facts.provider_sample.encode()).hexdigest()
        old = observations.get(subject)
        if old and old["sample"] == sample:
            continue
        count = 0 if ready else min(2, (old["count"] if old else 0)+1)
        db.execute("INSERT OR REPLACE INTO observations VALUES('provider_down',?,?,?)",(subject,sample,count))
        _episode(db,"provider_down",subject,False if ready else (True if count==2 else None),now)


def _expire_restarts(db, now):
    db.execute("""UPDATE alerts SET state='resolved',resolution_reason='expired',last_seen=first_seen+?
                  WHERE kind='service_restarted' AND state='open' AND first_seen<=?""",
               (_EVENT_TTL, now-_EVENT_TTL))


def _restarts(db, starts, now):
    _expire_restarts(db, now)
    if starts is None:
        return
    baseline = db.execute("SELECT sample FROM observations WHERE kind='service_sample' AND subject='clock'").fetchone()
    for name in _CONTAINERS:
        stamp = starts.get(name)
        if type(stamp) not in (int, float) or not 0 < stamp <= now:
            continue
        previous = db.execute("SELECT sample FROM observations WHERE kind='service_start' AND subject=?", (name,)).fetchone()
        if previous and stamp <= float(previous[0]):
            continue
        if baseline and (previous or stamp > float(baseline[0])) and stamp > now - _EVENT_TTL:
            severity, summary, detail, _ = _RULES["service_restarted"]
            db.execute("""INSERT INTO alerts(id,kind,subject,severity,summary,detail,first_seen,last_seen,state)
                          VALUES(?,'service_restarted',?,?,?,?,?,?,'open')""",
                       (uuid.uuid4().hex,name,severity,summary,detail,stamp,stamp))
        db.execute("INSERT OR REPLACE INTO observations VALUES('service_start',?,?,0)", (name,str(stamp)))
    db.execute("INSERT OR REPLACE INTO observations VALUES('service_sample','clock',?,0)", (now,))


def _apply(claim, facts, now):
    with _db() as db:
        if db.execute("SELECT claim FROM evaluator WHERE id=1").fetchone()[0] != claim:
            return
        _providers(db, facts, now)
        if facts.agents is not None:
            active = {r[0] for r in db.execute("SELECT subject FROM alerts WHERE kind='agent_failing' AND state!='resolved'")}
            from services.chat_alert_evaluator import owns_agent
            for subject in active - facts.agents.keys():
                if owns_agent(db,subject):continue
                _episode(db,"agent_failing",subject,False,now)
            for subject, counts in facts.agents.items():
                if owns_agent(db,subject):continue
                if display_id(subject,None):
                    failed, unknown = counts["failed"], counts["unknown"]
                    condition = True if failed>=2 else (False if failed+unknown<2 else None)
                    _episode(db,"agent_failing",subject,condition,now)
        _restarts(db, facts.starts, now)
        if facts.export is not None:
            state=facts.export
            oldest=state.get("oldest_enqueued_at")
            quarantined=any(n>0 for n in (state.get("quarantine_errors") or {}).values())
            stalled = quarantined or (state.get("backlog",0)>0 and oldest is not None and now-oldest>900)
            unknown = state.get("backlog",0)>0 and oldest is None and not quarantined
            _episode(db,"export_stalled","export",None if state.get("enabled") and unknown else bool(state.get("enabled") and stalled),now)
        _episode(db,"chat_report_held","WhatsApp",facts.held_chat_report,now)
        _episode(db,"history_gap","history",facts.gap,now)
        _episode(db,"import_recovery","import",facts.recovery,now)
        db.execute("UPDATE evaluator SET until=0 WHERE id=1 AND claim=?",(claim,))


def _public(row, include_actor):
    result=dict(row)
    if result["kind"] in {"call_ava_caller_lockout", "call_ava_global_lockout"}:
        result["subject"] = "Call AVA"
    if result.pop("expired", False):
        result.update(state="resolved", resolution_reason="expired", last_seen=result["first_seen"]+_EVENT_TTL)
    if not include_actor:
        result.pop("acknowledged_by",None)
    for key in ("first_seen","last_seen","acknowledged_at"):
        if result[key] is not None:
            result[key]=datetime.fromtimestamp(result[key], timezone.utc).isoformat()
    result["href"]=_RULES[result["kind"]][3]
    if result["kind"] in {"chat_action_master", "chat_action_completed", "chat_action_unknown"}:
        result["subject"] = "AVA Bot"
    if result["kind"] == "chat_action_master" and not include_actor:
        result["href"] = "/changes"
    if result["kind"] == "chat_change":
        revision = int(result["subject"])
        result["subject"] = f"Revision {revision}"
        result["href"] = f"/changes?rev={revision}"
        if not include_actor:
            # The first token is a single validated display identifier.
            result["detail"] = "An administrator " + result["detail"].partition(" ")[2]
    return result


def _read(state,limit,include_actor,include_calls,priority):
    path=_path()
    if path.is_symlink():
        raise OSError("Alert state unavailable")
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.absolute().as_uri()+"?mode=ro", uri=True, timeout=3)) as db:
        db.row_factory=sqlite3.Row
        if not db.execute("SELECT 1 FROM sqlite_schema WHERE name='alerts'").fetchone():
            return []
        order = "CASE severity WHEN 'danger' THEN 0 WHEN 'warning' THEN 1 ELSE 2 END," if priority else ""
        # A worker may already be probing, or may just have restarted after a
        # long outage. The event deadline applies immediately on read as well.
        rows=db.execute(f"""WITH events AS (SELECT *, kind='service_restarted' AND state='open'
                                AND first_seen<=? AS expired FROM alerts)
                           SELECT * FROM events WHERE kind NOT IN ('unanswered_transfer','callback_requested') AND (? IS NULL OR (CASE WHEN expired THEN 'resolved' ELSE state END)=?)
                               AND (? OR kind NOT IN ({_CALL_KINDS}))
                           ORDER BY {order} (CASE WHEN expired THEN first_seen+? ELSE last_seen END) DESC,first_seen DESC,id LIMIT ?""",
                        (_now()-_EVENT_TTL,state,state,include_calls,_EVENT_TTL,min(100,max(1,limit))))
        result = [_public(row,include_actor) for row in rows]
    if include_actor:
        from services.call_ava_gate import describe_lock_alerts
        describe_lock_alerts(result)
    return result


async def list_alerts(*, state=None, limit=50, include_actor=False, include_calls=True, priority=False):
    return await asyncio.to_thread(_read,state,limit,include_actor,include_calls,priority)


async def evaluate():
    from services.call_ava_gate import sync_alerts
    from services.chat_approval_settings import flush_home
    from services.chat_action_settings import flush_home as flush_action_settings
    await asyncio.gather(asyncio.to_thread(sync_alerts), asyncio.to_thread(flush_home), asyncio.to_thread(flush_action_settings))
    now=_now()
    claim=await asyncio.to_thread(_claim,now)
    if claim:
        facts=await observe()
        await asyncio.to_thread(_apply,claim,facts,_now())
    return await list_alerts()


async def acknowledge(ident,actor):
    def update():
        with _db() as db:
            _expire_restarts(db, _now())
            db.execute("""UPDATE alerts SET state='acknowledged',acknowledged_by=?,acknowledged_at=?
                          WHERE id=? AND state='open'""", (actor,_now(),ident))
            row=db.execute("SELECT * FROM alerts WHERE id=?",(ident,)).fetchone()
            return _public(row,True) if row else None
    return await asyncio.to_thread(update)


async def periodic():
    while True:
        try:
            await evaluate()
        except Exception:
            import logging
            logging.getLogger(__name__).warning("Home alert evaluation is unavailable")
        await asyncio.sleep(60)


@asynccontextmanager
async def background():
    from api import live_status
    from services import chat_alert_evaluator
    extra_timers = []
    try:
        await asyncio.to_thread(chat_alert_evaluator.initialize)
    except (OSError,sqlite3.Error,ValueError):
        import logging
        logging.getLogger(__name__).warning("PBX alerts are unavailable; check private alert storage")
    else:
        from services import pbx_registration_monitor
        extra_timers.append(asyncio.create_task(chat_alert_evaluator.periodic(), name="pbx-alert-evaluator"))
        extra_timers.append(asyncio.create_task(pbx_registration_monitor.periodic(), name="pbx-registration-monitor"))
    timer = asyncio.create_task(periodic(), name="home-alert-evaluator")
    try:
        yield
    finally:
        timer.cancel()
        for task in extra_timers:
            task.cancel()
        await asyncio.gather(timer, *extra_timers, return_exceptions=True)
        await live_status.stop_probe_loop()
