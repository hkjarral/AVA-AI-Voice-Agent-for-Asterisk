"""Compute installation readiness from current observations."""
import asyncio
import hashlib
import hmac
import time

from dotenv import dotenv_values
from services.agent_writes import _agent_reader
from services.alerts import _db

_now = time.time
VERIFICATION_TTL = 15 * 60
_PROVIDERS = {"openai":"OPENAI_API_KEY","deepgram":"DEEPGRAM_API_KEY","groq":"GROQ_API_KEY",
              "google":"GOOGLE_API_KEY","elevenlabs":"ELEVENLABS_API_KEY","grok":"XAI_API_KEY",
              "telnyx":"TELNYX_API_KEY","minimax":"MINIMAX_API_KEY","fish":"FISH_AUDIO_API_KEY",
              "openrouter":"OPENROUTER_API_KEY","deepseek":"DEEPSEEK_API_KEY","azure":"AZURE_SPEECH_KEY"}
_ITEMS = (
    ("pbx","Connect Asterisk","ARI connection and authentication","/wizard"),
    ("provider","Connect a provider","Validated provider credential or a ready local stack","/providers"),
    ("agent","Activate an agent","At least one active agent","/agents"),
    ("test_call","Make a test call","Call self-test","/history"),
    ("chat","Connect chat (optional)","Chat notifications","/"),
)


def _key():
    from services.revisions import RevisionStore
    return RevisionStore().privacy_key


def _proof(key, provider, credential):
    return hmac.new(key, ("home-provider-check-v1\0"+provider+"\0"+credential).encode(), hashlib.sha256).hexdigest()


def _table(db):
    db.execute("""CREATE TABLE IF NOT EXISTS key_checks (
        provider TEXT PRIMARY KEY, proof TEXT NOT NULL, verified_at REAL NOT NULL, valid INTEGER)""")


def record_verification(provider, credential, outcome):
    if provider not in _PROVIDERS or not credential:
        return
    proof = _proof(_key(),provider,credential)
    with _db() as db:
        _table(db)
        db.execute("INSERT OR REPLACE INTO key_checks VALUES(?,?,?,?)",(provider,proof,_now(),outcome))


async def note_verification(provider, credential, valid):
    """Save a credential-bound observation without making check availability depend on storage."""
    try:
        await asyncio.to_thread(record_verification, provider, credential, valid)
    except Exception:
        pass


async def note_http_verification(provider, credential, status):
    valid = True if status == 200 else (False if status in (401,403) else None)
    await note_verification(provider, credential, valid)


async def note_modular_verification(url, credential, status, level):
    from services.provider_validation import DEFAULT_BASES
    providers = {base+"/models":kind for kind,base in DEFAULT_BASES.items() if kind!="telenyx"}
    providers.update({"https://openrouter.ai/api/v1/models":"openrouter",
                      "https://api.deepseek.com/v1/models":"deepseek"})
    vendor=providers.get(url)
    if vendor and (status >= 400 or level in ("authentication","inference")):
        await note_http_verification(vendor,credential,status)


def _cloud():
    from api.wizard import ENV_PATH
    # Explicitly parsing the live file invalidates proofs on replacement, including
    # operator edits outside the Admin UI. Only a private, domain-separated HMAC is stored.
    try:
        with open(ENV_PATH, encoding="utf-8") as stream:
            env = dotenv_values(stream=stream)
    except FileNotFoundError:
        env = {}
    candidates = {provider:(env.get(name) or "").strip() for provider,name in _PROVIDERS.items() if env.get(name)}
    if not candidates:
        return False
    with _db() as db:
        _table(db)
        now = _now()
        rows = db.execute("SELECT * FROM key_checks WHERE verified_at BETWEEN ? AND ?", (now-VERIFICATION_TTL, now)).fetchall()
    if not rows:
        return None
    key=_key()
    checked={}
    for row in rows:
        provider=row["provider"]
        if provider in candidates and hmac.compare_digest(row["proof"],_proof(key,provider,candidates[provider])):
            checked[provider]=None if row["valid"] is None else bool(row["valid"])
    return _any(checked.get(provider) for provider in candidates)


def _any(observations):
    values = list(observations)
    return True if True in values else (None if None in values else False)


def _agents():
    with _agent_reader() as db:
        return bool(db and db.execute("SELECT 1 FROM agents WHERE is_active=1 LIMIT 1").fetchone())


def _dismissed():
    with _db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS checklist_dismissal (id INTEGER PRIMARY KEY CHECK(id=1))")
        return bool(db.execute("SELECT 1 FROM checklist_dismissal WHERE id=1").fetchone())


def dismiss():
    with _db() as db:
        db.execute("CREATE TABLE IF NOT EXISTS checklist_dismissal (id INTEGER PRIMARY KEY CHECK(id=1))")
        db.execute("INSERT OR IGNORE INTO checklist_dismissal VALUES(1)")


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


async def read():
    from api.live_status import get_live_status
    snapshot,cloud,agent,dismissed = await asyncio.gather(get_live_status(), asyncio.to_thread(_cloud),
                                asyncio.to_thread(_agents), asyncio.to_thread(_dismissed), return_exceptions=True)
    components = snapshot.get("components",{}) if isinstance(snapshot,dict) else {}
    engine=components.get("ai_engine") or {}
    ari=(engine.get("details") or {}).get("ari_connected") if engine.get("freshness")=="fresh" and engine.get("state") in {"ready","degraded"} else None
    if isinstance(dismissed,Exception):
        raise RuntimeError("Checklist preferences are unavailable.")
    facts = {"pbx":ari,"provider":_any([cloud if type(cloud) is bool else None,_local(components.get("local_ai_server") or {})]),
             "agent":agent,"test_call":None,"chat":None}
    return {"dismissed":dismissed, "items":[{"id":ident,"label":label,"detail":detail,"href":href,
            "state":"done" if facts[ident] is True else ("todo" if facts[ident] is False else "unknown")}
            for ident,label,detail,href in _ITEMS]}
