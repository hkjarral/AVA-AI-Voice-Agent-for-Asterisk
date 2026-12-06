"""Describe the effective phone route without starting an Agent or reading its prompts."""
from contextlib import closing
import json
import re
import sqlite3

import yaml

from services.admin_state import AdminStateError, validate_admin_state
from services.agent_writes import _agent_reader
from src.core.call_ava_agent import phone_route_reason

HOSTED_ACTIONS = ("Call AVA cannot use provider-run tools. Hosted ElevenLabs Agents and Grok routes with native tools can run actions outside AVA. "
                  "Choose a supported voice provider or pipeline.")
UNAVAILABLE = "Choose an available voice provider or pipeline, or configure the default Agent’s voice engine."


def _default_context():
    with _agent_reader() as db:
        if db is None:
            return None
        columns = {r[1] for r in db.execute("PRAGMA table_info(agents)")}
        if not columns:
            return None
        if not {"provider", "is_default", "is_active"} <= columns:
            raise ValueError("Agent routing data unavailable")
        extra = "extra_json" if "extra_json" in columns else "NULL"
        row = db.execute(f"SELECT provider,{extra} FROM agents WHERE is_default=1 AND is_active=1 LIMIT 1").fetchone()
        if row is None:
            return None
        context = json.loads(row[1] or "{}")
        return {"provider": row[0], "pipeline": context.get("pipeline")}


def describe(selector, *, choices):
    from api.config import _read_merged_config_dict
    try:
        config = _read_merged_config_dict() or {}
        context = None if selector else _default_context()
        reason = phone_route_reason(config, selector, context)
        options = []
        hosted = False
        if choices or (selector is None and context is None):
            for kind in ("pipeline", "provider"):
                for name in config.get(kind + "s") or {}:
                    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,100}", name):
                        continue
                    option = {"kind": kind, "name": name}
                    restriction = phone_route_reason(config, option, None)
                    if restriction is None:
                        options.append(option)
                    elif restriction == "hosted_actions":
                        hosted = True
            if selector is None and context is None and hosted and not options:
                reason = "hosted_actions"
        explanation = {None: None, "hosted_actions": HOSTED_ACTIONS}.get(reason, UNAVAILABLE)
        return explanation, sorted(options, key=lambda option: (option["kind"], option["name"])) if choices else []
    except (sqlite3.Error, OSError, ValueError, TypeError, AttributeError, yaml.YAMLError):
        return "Call AVA could not read its voice configuration.", []


async def verified_extension():
    """Read an installed route only when a completed local setup supplies its ownership."""
    import asyncio
    from pbx_helper.extensions import PHONE_CONTEXT
    from services import pbx_journal, pbx_setup
    from services.pbx_setup_runtime import Runtime
    try:
        if (await asyncio.to_thread(pbx_journal.open_run)
                or not (await asyncio.to_thread(pbx_setup._ownership)).get("dialplan")):
            return None
        runtime = Runtime()
        detected = await runtime.detect()
        installed = await pbx_setup.installed_extensions(detected, runtime)
        return next((r["number"] for r in installed or [] if r["agent"] == PHONE_CONTEXT), None)
    except (OSError, ValueError, RuntimeError):
        return None


def connection_check():
    from services.pbx_detect import recent_phone_extension
    status = "warning"
    message = "Call AVA private settings are unavailable."
    try:
        directory = validate_admin_state()
        if directory:
            path = directory / "accounts.db"
            with closing(sqlite3.connect(path.absolute().as_uri() + "?mode=ro", uri=True, timeout=.5)) as db:
                row = db.execute("SELECT enabled,engine FROM call_ava_settings WHERE id=1").fetchone()
            if row:
                if not row[0]:
                    status, message = "ok", "Call AVA is off."
                else:
                    reason, _ = describe(json.loads(row[1]), choices=False)
                    if reason:
                        message = "Call AVA is on but not usable. " + reason
                    elif not recent_phone_extension():
                        message = "Call AVA is on. Open System → Asterisk to verify its managed extension or set one up."
                    else:
                        status, message = "ok", "Call AVA has a configured voice engine and extension."
    except (AdminStateError, OSError, ValueError, sqlite3.Error):
        pass
    return {"id":"call_ava_route","status":status,"blocking":False,"message":message,"action":None}
