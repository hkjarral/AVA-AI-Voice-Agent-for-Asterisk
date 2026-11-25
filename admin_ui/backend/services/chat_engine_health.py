"""Five-minute config-bound receipts from explicit, non-generating checks."""

import asyncio
from contextlib import closing
import json
import os
import sqlite3
import stat
import time
from urllib.parse import urlencode, urlsplit

from services.admin_state import validate_admin_state

TTL = 300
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


def _key(block):
    import settings
    from dotenv import dotenv_values

    env = {**os.environ, **{key: value for key, value in dotenv_values(settings.ENV_PATH).items() if value}}
    if path := block.get("api_key_file"):
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_size > 65536:
                raise ValueError("Unsupported key source")
            value = os.read(fd, 65537)
            if len(value) > 65536:
                raise ValueError("Unsupported key source")
            return value.decode().strip()
        finally:
            os.close(fd)
    value = block.get("api_key")
    if isinstance(value, str) and value.startswith("${") and value.endswith("}"):
        value = env.get(value[2:-1])
    return str(env.get(block.get("api_key_env")) or value or env.get("OPENAI_API_KEY") or "").strip()


async def _probe(name, cfg):
    from services.chat_engine_switch import _local_health

    block = (cfg.get("providers") or {}).get(name)
    if not isinstance(block, dict) or block.get("enabled", True) is not True:
        return False
    kind = block.get("type", name)
    if kind == "local":
        return await _local_health(name, {**block, "capabilities": ["stt", "llm", "tts"]})
    if kind != "openai_realtime":
        return False
    from src.config import OpenAIRealtimeProviderConfig

    config = OpenAIRealtimeProviderConfig.model_validate({**block, "api_key": _key(block)})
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
    return await asyncio.wait_for(_probe(name, cfg), timeout=5)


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
        "message": (
            "The configured engine session check passed. This receipt expires in five minutes."
            if outcome
            else "AVA could not verify serviceability. Check the configured engine in Providers. This engine may not support a session check; configuration or credential checks alone cannot authorize switching."
        ),
    }
