"""Compute installation readiness from current observations."""
import asyncio
from contextlib import closing
from datetime import datetime
import hashlib
import hmac
import os
from pathlib import Path
import sqlite3
import time

from dotenv import dotenv_values
from services.agent_writes import _agent_reader
from services.alert_providers import active_agent_routes
from services.alerts import _db
from src.core.call_history import ordinary_call_predicate

_now = time.time
_PROVIDERS = {"openai":"OPENAI_API_KEY","deepgram":"DEEPGRAM_API_KEY","groq":"GROQ_API_KEY",
              "google":"GOOGLE_API_KEY","elevenlabs":"ELEVENLABS_API_KEY","grok":"XAI_API_KEY",
              "telnyx":"TELNYX_API_KEY","minimax":"MINIMAX_API_KEY","fish":"FISH_AUDIO_API_KEY",
              "openrouter":"OPENROUTER_API_KEY","deepseek":"DEEPSEEK_API_KEY","gnani":"GNANI_API_KEY","azure":"AZURE_SPEECH_KEY"}
_ITEMS = (
    ("pbx","Connect Asterisk","ARI connection and authentication","/wizard"),
    ("provider","Connect a provider","Validated provider credential or a ready local stack","/providers"),
    ("agent","Activate an agent","At least one active agent","/agents"),
    ("dialplan","Load the dialplan","Managed dialplan observed in Asterisk","/asterisk"),
    ("test_agent","Verify a test call","A PBX self-test reached the agent","/asterisk"),
    ("test_call","Complete a call","A call completed successfully","/history"),
    ("chat","Connect chat (optional)","Ask AVA about your calls in a linked chat app","/ava-bot"),
)


def _key():
    from services.revisions import RevisionStore
    return RevisionStore().privacy_key


def _proof(key, provider, credential):
    return hmac.new(key, ("home-provider-check-v1\0"+provider+"\0"+credential).encode(), hashlib.sha256).hexdigest()


def _table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS credential_checks (
        provider TEXT NOT NULL, proof TEXT NOT NULL, verified_at REAL NOT NULL,
        valid INTEGER, PRIMARY KEY(provider, proof))""")
    # Preserve pre-upgrade observations. _db serializes this transaction with writers.
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='key_checks'").fetchone():
        db.execute("INSERT OR IGNORE INTO credential_checks SELECT provider, proof, verified_at, valid FROM key_checks")
        db.execute("DROP TABLE key_checks")


def record_verification(provider, credential, outcome):
    if provider not in _PROVIDERS or not credential or outcome is None:
        return
    proof = _proof(_key(),provider,credential)
    with _db() as db:
        _table(db)
        db.execute("INSERT OR REPLACE INTO credential_checks VALUES(?,?,?,?)",(provider,proof,_now(),outcome))


async def note_verification(provider, credential, valid):
    """Save a credential-bound observation without making check availability depend on storage."""
    try:
        await asyncio.to_thread(record_verification, provider, credential, valid)
    except Exception:
        pass


async def note_http_verification(provider, credential, status, *, authenticated=True):
    valid = True if status == 200 and authenticated else (False if status in (401,403) else None)
    await note_verification(provider, credential, valid)


def _modular_vendor(url):
    from services.provider_validation import DEFAULT_BASES, GNANI_CHAT_BASE
    providers = {base+"/models":kind for kind,base in DEFAULT_BASES.items() if kind!="telenyx"}
    providers.update({GNANI_CHAT_BASE+"/chat/completions":"gnani",
                      "https://openrouter.ai/api/v1/models":"openrouter",
                      "https://api.deepseek.com/v1/models":"deepseek"})
    return providers.get(url)


async def note_modular_verification(url, credential, status, level):
    vendor = _modular_vendor(url)
    if vendor and (status >= 400 or level in ("authentication","inference")):
        # OpenRouter model discovery is public, even when the request supplies a key.
        authenticated = vendor != "openrouter" or level == "inference"
        await note_http_verification(vendor, credential, status, authenticated=authenticated)


_VENDOR = {"openai_realtime": "openai", "google_live": "google",
           "elevenlabs_agent": "elevenlabs", "fishaudio": "fish", "telenyx": "telnyx"}


def _validated(name, block, env):
    from api.config import _modular_validation_key, _provider_legacy_api_key_env_names
    from services.provider_validation import MODULAR_HTTP_KINDS, probe_target
    from src.config.provider_instances import provider_kind

    kind = provider_kind(name, block) or block.get("type") or name
    vendor = (_modular_vendor(probe_target(name, block).url) if kind in MODULAR_HTTP_KINDS
              else _VENDOR.get(kind, kind))
    if vendor not in _PROVIDERS:
        return None, None
    if any(block.get(field) for field in ("api_key_file", "api_key_env", "api_key")):
        credential = _modular_validation_key(name, block, env.get)
    else:
        names = _provider_legacy_api_key_env_names(name, kind)
        credential = next((env[key] for key in names if env.get(key)), None)
    if not credential:
        return None, None
    proof = _proof(_key(), vendor, credential.strip())
    with _db() as db:
        _table(db)
        row = db.execute("SELECT valid, verified_at FROM credential_checks WHERE provider=? AND proof=?",
                         (vendor, proof)).fetchone()
    return (bool(row[0]), row[1]) if row and row[0] is not None else (None, None)


def _provider(config, route, local):
    from api.wizard import ENV_PATH

    if not route:
        return None, None
    providers = config.get("providers") or {}
    pipelines = config.get("pipelines") or {}
    pipeline = pipelines.get(route)
    if isinstance(pipeline, dict):
        names = [pipeline.get(role) for role in ("stt", "llm", "tts")]
    elif route == config.get("active_pipeline") or route in pipelines:
        return None, None
    else:
        names = [route]
    env = dotenv_values(ENV_PATH)
    observations = []
    for name in names:
        if not isinstance(name, str) or not name:
            observations.append((None, None))
            continue
        block = providers.get(name) or {}
        kind = block.get("type") or name
        if kind == "local" or name in {"local_stt", "local_llm", "local_tts"}:
            observations.append((local, None))
        else:
            observations.append(_validated(name, block, env))
    failures = [at for value, at in observations if value is False]
    if failures:
        # A current local failure supersedes history. A credential denial has a
        # timestamp so a subsequent completed call can establish recovery.
        return False, None if None in failures else max(failures)
    return (True if all(value is True for value, _ in observations) else None), None


def _last_routed_call(history, route):
    columns = {row[1] for row in history.execute("PRAGMA table_info(call_records)")}
    if {"provider_name", "pipeline_name"} <= columns:
        # A pipeline is the effective call route when both names are populated.
        match = "(pipeline_name=:route OR ((pipeline_name IS NULL OR pipeline_name='') AND provider_name=:route))"
    elif "provider_name" in columns:
        match = "provider_name=:route"
    elif "pipeline_name" in columns:
        match = "pipeline_name=:route"
    else:
        return None
    # Old histories may prove completion without retaining a completion time.
    stamp = "(julianday(end_time) - 2440587.5) * 86400" if "end_time" in columns else "NULL"
    row = history.execute(f"""SELECT COALESCE({stamp}, 0) AS finished FROM call_records
                              WHERE {ordinary_call_predicate(history)} AND outcome='completed' AND {match} ORDER BY finished DESC LIMIT 1""",
                          {"route": route}).fetchone()
    return row[0] if row else None


def _completed(route, denied_at):
    """Remember a successful call after retention, without storing a call ID or raw route."""
    path = Path(os.getenv("CALL_HISTORY_DB_PATH") or "/app/data/call_history.db")
    route_key = hmac.digest(_key(), b"home-completed-route-v1\0" + route.encode(), "sha256").hex() if route else None
    from services.alerts import _path
    saved = {}
    store = _path()
    if store.is_file():
        with closing(sqlite3.connect(store.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checklist_completions'").fetchone():
                saved = dict(db.execute("SELECT scope, finished FROM checklist_completions WHERE scope IN ('install', ?)",
                                        (route_key,)))
    last = saved.get(route_key)
    if "install" in saved and (not route or (last is not None and (denied_at is None or last > denied_at))):
        return True, last
    found = {}
    try:
        with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=2)) as history:
            history.execute("BEGIN")
            if "install" not in saved and history.execute(
                f"SELECT 1 FROM call_records WHERE {ordinary_call_predicate(history)} AND outcome='completed' LIMIT 1"
            ).fetchone():
                found["install"] = 0
            if route and ("install" in saved or found):
                finished = _last_routed_call(history, route)
                if finished is not None and (last is None or finished > last):
                    found[route_key] = last = finished
    except sqlite3.Error:
        pass
    if found:
        with _db() as db:
            db.execute("CREATE TABLE IF NOT EXISTS checklist_completions (scope TEXT PRIMARY KEY, finished REAL NOT NULL)")
            db.executemany("""INSERT INTO checklist_completions VALUES(?,?)
                              ON CONFLICT(scope) DO UPDATE SET finished=MAX(finished, excluded.finished)""",
                           found.items())
    return "install" in saved or "install" in found, last


def _route_progress(config, route, local):
    try:
        provider, denied_at = _provider(config, route, local)
    except Exception:
        provider, denied_at = None, None
    try:
        completed, last = _completed(route, denied_at)
    except (OSError, sqlite3.Error, RuntimeError):
        completed, last = None, None
    if last is not None and (provider is None or (denied_at is not None and last > denied_at)):
        provider = True
    return provider, completed or None


def _setup_progress(local):
    from api.config import _read_merged_config_dict

    try:
        config = _read_merged_config_dict()
        route = config.get("active_pipeline") or config.get("default_provider")
        route = route if isinstance(route, str) else None
    except Exception:
        config, route = {}, None
    provider, completed = _route_progress(config, route, local)
    if provider is True:
        return provider, completed
    direct, pipelines, _ = active_agent_routes()
    alternatives = (direct.intersection(config.get("providers") or {}) |
                    pipelines.intersection(config.get("pipelines") or {})) - {route}
    for alternative in alternatives:
        readiness, _ = _route_progress(config, alternative, local)
        if readiness is True:
            return True, completed
        if readiness is None:
            provider = None
    return provider, completed


def _agents():
    with _agent_reader() as db:
        return bool(db.execute("SELECT 1 FROM agents WHERE is_active=1 LIMIT 1").fetchone()) if db else None


def _home_dismissals():
    from services.alerts import _path
    path = _path()
    if not path.exists():
        return set()
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        # Old installations may have dismissed just one of the original cards.
        db.execute("BEGIN")
        tables = {row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name IN ('checklist_dismissal','home_card_dismissals')"
        )}
        hidden = {row[0] for row in db.execute("SELECT card FROM home_card_dismissals")} if "home_card_dismissals" in tables else set()
        if "checklist_dismissal" in tables and db.execute("SELECT 1 FROM checklist_dismissal WHERE id=1").fetchone():
            hidden.add("checklist")
        return hidden


def dismiss(item="checklist"):
    with _db() as db:
        if item in {"chat", "whats-new-8.0", "agents-reviewed-8.0"}:
            db.execute("INSERT OR IGNORE INTO home_card_dismissals VALUES(?)", (item,))
        elif item == "checklist":
            db.execute("INSERT OR IGNORE INTO checklist_dismissal VALUES(1)")
        else:
            raise ValueError("Unknown Home item")


def _needs_chat_link(owner):
    from services.accounts import account_db_path
    if not owner or owner.startswith("legacy:"):
        return False
    path = account_db_path()
    if not path.exists():
        return False
    with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True)) as db:
        # Only the authenticated person's current installation bindings matter.
        return db.execute("""SELECT 1 FROM accounts a WHERE a.id=? AND a.disabled=0
            AND NOT EXISTS (SELECT 1 FROM chat_links l JOIN active_chat_installations i
                ON i.channel=l.channel AND i.binding=l.installation_binding WHERE l.account_id=a.id)""",
            (owner,)).fetchone() is not None


def _recent_upgrade():
    from agents_store import HOME_8_UPGRADE
    try:
        with _agent_reader() as db:
            row = db.execute("SELECT applied_at FROM schema_migrations WHERE version=?", (HOME_8_UPGRADE,)).fetchone() if db else None
        if not row:
            return False
        stamp = datetime.fromisoformat(row[0])
        return stamp.tzinfo is not None and 0 <= _now() - stamp.timestamp() < 30 * 86400
    except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
        return False


def _chat_progress():
    from services.bot_control import home_progress
    return home_progress()


def _local(component):
    if component.get("freshness")!="fresh":
        return None
    if component.get("state")=="unreachable":
        return False
    details = component.get("details") or {}
    if details.get("mock_models") is True or (details.get("config") or {}).get("mock_models") is True:
        return False
    models = details.get("models") or {}
    if component.get("state")=="degraded":
        return False
    loaded = [(models.get(name) or {}).get("loaded") for name in ("stt","llm","tts")]
    if False in loaded:
        return False
    return True if component.get("state")=="ready" and all(v is True for v in loaded) else None


async def read(owner=None):
    from api.live_status import get_live_status
    from services.connection_check import cached_checks
    snapshot, agent, dismissed, checks, chat, release = await asyncio.gather(
        get_live_status(), asyncio.to_thread(_agents), asyncio.to_thread(_home_dismissals), cached_checks(),
        asyncio.to_thread(_chat_progress), asyncio.to_thread(_recent_upgrade),
        return_exceptions=True,
    )
    components = snapshot.get("components",{}) if isinstance(snapshot,dict) else {}
    observed = {check.id: {"pass": True, "fail": False}.get(check.status)
                for check in checks} if isinstance(checks, list) else {}
    if isinstance(dismissed,Exception):
        raise RuntimeError("Checklist preferences are unavailable.")
    local = _local(components.get("local_ai_server") or {})
    provider, completed = await asyncio.to_thread(_setup_progress, local)
    ever_connected, connected = (None, None) if isinstance(chat, Exception) else chat
    release_card = {"available": release is True, "dismissed": "whats-new-8.0" in dismissed}
    if release is True and not release_card["dismissed"]:
        try:
            needs_chat = await asyncio.to_thread(_needs_chat_link, owner)
        except (OSError, sqlite3.Error):
            needs_chat = False
        release_card["pending"] = {
            "agents": "agents-reviewed-8.0" not in dismissed,
            "asterisk": not all(observed.get(key) is True for key in ("asterisk_connected", "dialplan_loaded", "test_call")),
            "chat": needs_chat,
        }
    facts = {"pbx": observed.get("asterisk_connected"), "dialplan": observed.get("dialplan_loaded"),
             "test_agent": observed.get("test_call"), "provider": provider, "agent": agent,
             "test_call": completed, "chat": connected}
    return {"whats_new": release_card,
            "dismissed":"checklist" in dismissed, "show_chat_card":ever_connected is False and "chat" not in dismissed, "items":[{"id":ident,"label":label,"detail":detail,"href":href,
            "state":"done" if facts[ident] is True else ("todo" if facts[ident] is False else "unknown")}
            for ident,label,detail,href in _ITEMS]}
