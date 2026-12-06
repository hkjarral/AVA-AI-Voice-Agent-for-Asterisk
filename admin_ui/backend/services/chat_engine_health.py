"""Ten-minute config-bound receipts from explicit, non-generating checks."""

import asyncio
from contextlib import closing
import json
import os
import sqlite3
import stat
import time
from urllib.parse import urlencode, urlsplit

from services.admin_state import validate_admin_state

TTL = 600
PROBE_TIMEOUT = 5
BATCH_TIMEOUT = 15
_now = time.time


def create_tables(db):
    db.execute("""CREATE TABLE IF NOT EXISTS chat_engine_health(
        engine TEXT PRIMARY KEY, proof TEXT NOT NULL, checked REAL NOT NULL,
        serviceable INTEGER NOT NULL CHECK(serviceable IN (0,1)))""")


def _db():
    root = validate_admin_state()
    if root is None:
        raise ValueError("Engine checks need private Admin storage")
    return sqlite3.connect((root / "accounts.db").as_uri() + "?mode=rw", uri=True, timeout=1)


def serviceable(name, cfg):
    from services.chat_engine_switch import _config_hash

    with closing(_db()) as db:
        row = db.execute(
            "SELECT proof,checked,serviceable FROM chat_engine_health WHERE engine=?", (name,)
        ).fetchone()
    return bool(row and row[2] == 1 and 0 <= _now() - row[1] <= TTL and row[0] == _config_hash(cfg))


def receipt(name, cfg, *, since=None):
    """Return positive config-bound evidence for this exact prepared review.

    Generic signed action deadlines bound approval age. A newer success may
    preserve an older review; a failed check or config rotation revokes it.
    """
    from services.chat_engine_switch import _config_hash
    with closing(_db()) as db:
        row = db.execute("SELECT proof,checked,serviceable FROM chat_engine_health WHERE engine=?", (name,)).fetchone()
    if not row or row[2] != 1 or row[0] != _config_hash(cfg):
        return None
    if since is None:
        return float(row[1]) if 0 <= _now()-row[1] <= TTL else None
    return float(row[1]) if row[1] >= since and row[1] <= _now() else None


CLOUD_KINDS = frozenset({"openai_realtime", "deepgram", "google_live", "elevenlabs_agent", "grok"})


def kind_for(name, cfg):
    from src.config.provider_instances import provider_kind
    if name in (cfg.get("pipelines") or {}):
        return "pipeline"
    return provider_kind(name, (cfg.get("providers") or {}).get(name)) or "unknown"


def description(name, cfg):
    kind = kind_for(name, cfg)
    block = (cfg.get("providers") or {}).get(name) or {}
    if kind == "local":
        return "The local server reports its speech, language and voice models loaded; a call was not tested."
    if kind == "openai_realtime" and block.get("api_version", "ga") == "ga":
        return "The configured Realtime model opened a session; no audio, answer or call was generated."
    if kind == "google_live" and block.get("use_vertex_ai") is True and block.get("credentials_path"):
        return "Google issued a service-account token; project, region, Live model access and a call were not tested."
    return {
        "openai_realtime": "OpenAI accepted the key for its model list; the configured Realtime session and a call were not tested.",
        "deepgram": "Deepgram accepted the key for its projects list; Voice Agent, model access and a call were not tested.",
        "google_live": "Google accepted the key for its model list; Live model access, billing and a call were not tested.",
        "elevenlabs_agent": "ElevenLabs returned its voices list and an agent ID is configured; that agent's access and a call were not tested.",
        "grok": "xAI accepted the key for its model list; Realtime model access and a call were not tested.",
        "pipeline": "There is no check for this complete pipeline.",
    }.get(kind, "There is no provider check for this engine kind.")


def failure(name, cfg):
    kind = kind_for(name, cfg)
    label = {"openai_realtime":"OpenAI Realtime", "deepgram":"Deepgram", "google_live":"Google Live", "elevenlabs_agent":"ElevenLabs Agent", "grok":"xAI Grok Voice Agent", "local":"Local AI", "pipeline":"pipeline"}.get(kind, "configured")
    if kind not in CLOUD_KINDS | {"local"}:
        return f"AVA has no complete check for the {label} engine kind. Choose a backup with a supported provider check in Providers."
    return f"AVA could not check the {label} backup. Check its connection and credentials in Providers, then ask for the switch again."


def _frozen_block(name, cfg):
    import settings
    from dotenv import dotenv_values
    from src.config.loaders import substitute_braced_env_vars
    env = {**os.environ, **{key:value for key,value in dotenv_values(settings.ENV_PATH).items() if value is not None}}
    def expand(value):
        if isinstance(value,dict): return {key:expand(item) for key,item in value.items()}
        if isinstance(value,list): return [expand(item) for item in value]
        if isinstance(value,str):
            return substitute_braced_env_vars(value,lambda key,operator,default,original: str(env.get(key) or (default if operator else "")))
        return value
    original = (cfg.get("providers") or {}).get(name) or {}
    block = expand(original)
    kind = kind_for(name,cfg)
    block["type"] = kind
    legacy = {"openai_realtime":"OPENAI_API_KEY", "deepgram":"DEEPGRAM_API_KEY", "google_live":"GOOGLE_API_KEY",
              "elevenlabs_agent":"ELEVENLABS_API_KEY", "grok":"XAI_API_KEY"}
    fields = ("api_key","agent_id") if kind=="elevenlabs_agent" else ("api_key",)
    if kind=="local" or (kind=="google_live" and block.get("use_vertex_ai") is True):
        fields = ()
    for unused in {"api_key","agent_id"}-set(fields):
        for suffix in ("","_file","_env"):
            block.pop(unused+suffix,None)
    for field in fields:
        path = block.pop(field+"_file", None)
        reference = block.pop(field+"_env", None)
        if path:
            from pathlib import Path
            if not isinstance(path,str) or "\x00" in path or ".." in Path(path).parts:
                raise ValueError("Unsupported credential file")
            fd = os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_size>65536:
                    raise ValueError("Unsupported credential file")
                encoded = os.read(fd,65537)
                if len(encoded)>65536: raise ValueError("Unsupported credential file")
                value = encoded.decode().strip()
            finally: os.close(fd)
        elif reference:
            value = str(env.get(reference) or "").strip()
        else:
            fallback = "ELEVENLABS_AGENT_ID" if field=="agent_id" else legacy.get(kind, "")
            value = str((block.get(field) or "") if original.get(field) else (env.get(fallback) or "")).strip()
        block[field] = value
    if kind == "local":
        block["auth_token"] = str(block.get("auth_token") or env.get("LOCAL_WS_AUTH_TOKEN") or "")
    if kind == "google_live":
        mode = block.get("use_vertex_ai")
        if mode is not None and type(mode) is not bool:
            raise ValueError("Invalid Google API mode")
        if block.get("use_vertex_ai") is not True:
            block.pop("credentials_path",None)
    return block


def _safe_target(kind, block):
    import ipaddress
    if kind == "local":
        target = str(block.get("base_url") or block.get("ws_url") or "ws://127.0.0.1:8765")
        parsed = urlsplit(target)
        if (parsed.scheme not in {"ws","wss"} or not parsed.hostname or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.port==0 or any(ord(c)<=32 for c in target)):
            return False
        if parsed.hostname in {"localhost","local_ai_server","local-ai-server","host.docker.internal"}:
            return True
        try:
            address = ipaddress.ip_address(parsed.hostname)
            if address.version==6 and address.ipv4_mapped: address=address.ipv4_mapped
            return address.is_loopback or any(address in network for network in (
                ipaddress.ip_network("10.0.0.0/8"),ipaddress.ip_network("172.16.0.0/12"),
                ipaddress.ip_network("192.168.0.0/16"),ipaddress.ip_network("fc00::/7")) if network.version==address.version)
        except ValueError:
            return False
    allowed = {
        "openai_realtime": {"base_url":("wss","api.openai.com"),"realtime_base_url":("wss","api.openai.com")},
        "deepgram": {"base_url":("https","api.deepgram.com"),"voice_agent_base_url":("wss","agent.deepgram.com")},
        "google_live": {"websocket_endpoint":("wss","generativelanguage.googleapis.com")},
        "elevenlabs_agent": {"base_url":("https","api.elevenlabs.io")},
        "grok": {"base_url":("wss","api.x.ai")},
    }.get(kind)
    if allowed is None: return False
    paths = {
        "openai_realtime":{"base_url":{"/v1/realtime"},"realtime_base_url":{"/v1/realtime"}},
        "deepgram":{"base_url":{"","/v1"},"voice_agent_base_url":{"/v1/agent/converse","/v2/agent/converse"}},
        "google_live":{"websocket_endpoint":{
            "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent",
            "/ws/google.ai.generativelanguage.v1alpha.GenerativeService.BidiGenerateContent",
            "/ws/google.ai.generativelanguage.v1.GenerativeService.BidiGenerateContent"}},
        "elevenlabs_agent":{"base_url":{"/v1"}},"grok":{"base_url":{"/v1/realtime"}},
    }
    for field,(scheme,host) in allowed.items():
        if not block.get(field): continue
        target = str(block[field]); parsed = urlsplit(target)
        if ((parsed.scheme,parsed.hostname)!=(scheme,host) or parsed.username or parsed.password
                or parsed.query or parsed.fragment or parsed.port not in {None,443}
                or parsed.path.rstrip("/") not in paths[kind][field]
                or any(ord(c)<=32 for c in target)):
            return False
    return True


async def _probe(name, cfg):
    from services.chat_engine_switch import _local_health
    from api.config import _verify_provider_credentials
    original = (cfg.get("providers") or {}).get(name)
    if not isinstance(original,dict) or original.get("enabled",True) is not True:
        return False
    kind = kind_for(name,cfg)
    if kind not in CLOUD_KINDS | {"local"}:
        return False
    try:
        block = _frozen_block(name,cfg)
        if not _safe_target(kind,block): return False
        if kind == "local":
            return await _local_health(name,{**block,"capabilities":["stt","llm","tts"]})
        if kind=="google_live" and block.get("use_vertex_ai") is True and not block.get("credentials_path"):
            return False
        if not block.get("api_key") and not (kind=="google_live" and block.get("credentials_path")):
            return False
        if kind=="elevenlabs_agent" and not block.get("agent_id"):
            return False
        if kind == "openai_realtime" and block.get("api_version","ga")=="ga":
            return await _openai_session(block)
        result = await _verify_provider_credentials(name,block,kind)
        return result.get("status")=="success"
    except Exception:
        return False


async def _openai_session(block):
    from src.config import OpenAIRealtimeProviderConfig

    config = OpenAIRealtimeProviderConfig.model_validate({**block, "api_key": block.get("api_key", "")})
    base = urlsplit(config.base_url)
    if (
        (base.scheme, base.hostname, base.path) != ("wss", "api.openai.com", "/v1/realtime")
        or base.query
        or base.fragment
        or base.username
        or base.port not in (None, 443)
        or config.api_version != "ga"
        or not config.api_key
    ):
        return False
    import websockets

    class NoRedirect(websockets.connect):
        def process_redirect(self, exc):
            return exc

    headers = {"Authorization": "Bearer " + config.api_key}
    if config.organization:
        headers["OpenAI-Organization"] = config.organization
    if config.project_id:
        headers["OpenAI-Project"] = config.project_id
    async with NoRedirect(
        config.base_url + "?" + urlencode({"model": config.model}),
        additional_headers=headers,
        open_timeout=3,
        close_timeout=1,
        proxy=None,
    ) as ws:
        event = json.loads(await ws.recv())
        # No caller data, instructions, tools, audio, or response.create is sent.
        return (
            event.get("type") == "session.created"
            and (event.get("session") or {}).get("model") == config.model
        )


async def _bounded_probe(name, cfg):
    return await asyncio.wait_for(_probe(name, cfg), timeout=PROBE_TIMEOUT)


def check(name):
    from services.chat_engine_switch import _config, _config_hash, _engines

    cfg = _config()
    if name not in _engines(cfg):
        return {"serviceable": False, "message": "Choose a configured full engine."}
    proof = _config_hash(cfg)
    try:
        outcome = asyncio.run(_bounded_probe(name, cfg)) is True
    except Exception:
        outcome = False
    if _config_hash(_config()) != proof:
        outcome = False
    with closing(_db()) as db:
        db.execute(
            "INSERT OR REPLACE INTO chat_engine_health VALUES(?,?,?,?)", (name, proof, _now(), outcome)
        )
        db.commit()
    return {
        "serviceable": outcome,
        "message": description(name,cfg) if outcome else failure(name,cfg),
    }


def prepare_checks(names, cfg):
    """Probe frozen configured destinations now, then bind evidence for approval."""
    from services.chat_engine_switch import _config, _config_hash
    names = sorted(set(names))
    proof = _config_hash(cfg)
    outcomes = dict.fromkeys(names,False)
    if _config_hash(_config()) == proof:
        async def batch():
            semaphore = asyncio.Semaphore(4)
            async def one(name):
                async with semaphore:
                    try: return name,await _bounded_probe(name,cfg) is True
                    except Exception: return name,False
            return await asyncio.wait_for(asyncio.gather(*(one(name) for name in names)),timeout=BATCH_TIMEOUT)
        try: outcomes.update(asyncio.run(batch()))
        except Exception: pass
    if _config_hash(_config()) != proof:
        outcomes = dict.fromkeys(names,False)
    with closing(_db()) as db:
        db.executemany("INSERT OR REPLACE INTO chat_engine_health VALUES(?,?,?,?)",
                       [(name,proof,_now(),outcomes[name]) for name in names])
        db.commit()
    return outcomes
