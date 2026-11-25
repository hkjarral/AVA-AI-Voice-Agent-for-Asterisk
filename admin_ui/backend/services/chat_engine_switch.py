"""Exact, grouped engine failover. Public inputs never select the backup."""

import asyncio
import hashlib
import hmac
import json
from typing import Annotated
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from services.chat_action_dispatch import Refuse

Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$")]
Slug = Annotated[str, Field(pattern=r"^[a-z0-9_]{1,64}$")]


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", frozen=True)


class SwitchInput(Strict):
    agents: Annotated[list[Slug], Field(max_length=50)] = Field(default_factory=list)
    failing_engine: Identifier | None = None
    all_agents_on: Identifier | None = None

    @model_validator(mode="after")
    def scope(self):
        if bool(self.agents) == bool(self.all_agents_on) or (self.all_agents_on and self.failing_engine):
            raise ValueError("Choose named agents or all agents on one engine")
        if len(self.agents) > 1 and not self.failing_engine:
            raise ValueError("A complete named set needs its source engine")
        return self


class BackInput(Strict):
    revision: int = Field(gt=0)


class TrustedInput(Strict):
    agents: list[Slug]
    failing_engine: Identifier
    routes: dict[str, Identifier]
    source_routes: dict[str, Identifier]
    entire_engine: bool = False
    snapshots: dict[str, str]
    config_hash: str
    backups_version: int
    group_id: str
    revision: int | None = None
    validation: dict[str, str] = Field(default_factory=dict)
    checks: dict[str, float] = Field(default_factory=dict)


def _config():
    from api.config import _read_merged_config_dict

    return _read_merged_config_dict()


def _backup():
    from services.chat_engine_settings import read

    return read()


def _digest(value):
    from services.revisions import RevisionStore

    return hmac.new(
        RevisionStore().privacy_key, json.dumps(value, sort_keys=True, default=str).encode(), hashlib.sha256
    ).hexdigest()


def _config_hash(cfg):
    # Credential rotations in files/env also invalidate the review, without
    # storing credentials or their unkeyed fingerprints in the action payload.
    import settings
    from dotenv import dotenv_values
    import os
    import re
    import stat
    from services.secret_keys import is_secret_env_value
    from src.config.loaders import substitute_braced_env_vars

    saved_env = dict(dotenv_values(settings.ENV_PATH))
    path_env = {**os.environ, **{key:value for key,value in saved_env.items() if value is not None}}
    files = {}
    for name, block in (cfg.get("providers") or {}).items():
        if not isinstance(block, dict):
            continue
        for key, value in block.items():
            if key in {"api_key_file", "agent_id_file", "credentials_path"} and isinstance(value, str):
                try:
                    value = substitute_braced_env_vars(value,lambda name,operator,default,original:
                        str(path_env.get(name) or (default if operator else "")))
                    # Metadata binds safe re-observation; never open arbitrary
                    # configured files during dispatch or block on a FIFO.
                    info = os.stat(value, follow_symlinks=False)
                    if not stat.S_ISREG(info.st_mode):
                        raise ValueError("Not a regular credential file")
                    files[name + ":" + key] = [
                        info.st_dev,
                        info.st_ino,
                        info.st_size,
                        info.st_mtime_ns,
                        info.st_ctime_ns,
                    ]
                except (OSError, ValueError):
                    files[name + ":" + key] = "unavailable"
    referenced = set(re.findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)", json.dumps(cfg)))
    referenced.update(
        value
        for block in (cfg.get("providers") or {}).values()
        if isinstance(block, dict)
        for key, value in block.items()
        if key.endswith("_env") and isinstance(value, str)
    )
    env = {
        key: value
        for key, value in os.environ.items()
        if key in referenced or is_secret_env_value(key, value)
    }
    return _digest([cfg, saved_env, env, files])


def _rows():
    from services.agent_writes import _agent_reader, agent_snapshot

    with _agent_reader() as db:
        slugs = [row[0] for row in db.execute("SELECT slug FROM agents ORDER BY slug")] if db else []
    return {slug: agent_snapshot(slug) for slug in slugs}


def _route(row, cfg):
    extra = row.get("extra_json") or {}
    if not isinstance(extra, dict):
        raise ValueError("Invalid engine binding")
    return (
        extra.get("pipeline")
        or row.get("provider")
        or cfg.get("active_pipeline")
        or cfg.get("default_provider")
    )


def _engines(cfg):
    from services.agent_files import _inventory

    engines, _ = _inventory(cfg)
    return dict((name, kind) for kind, name in engines)


async def _local_health(name, block):
    from api.config import ProviderTestRequest, test_provider_connection

    result = await asyncio.wait_for(
        test_provider_connection(ProviderTestRequest(name=name, config=block)), timeout=4
    )
    return result.get("success") is True


def healthy(name, cfg):
    """Read a current explicit check receipt; never generate or probe here."""
    from services.chat_engine_health import serviceable

    try:
        return serviceable(name, cfg)
    except Exception:
        return False


_healthy = healthy
_CHANGED = "The agents or engine settings changed. Request a fresh engine review."
_HEALTH = "This engine review's ten-minute approval window or backup check is no longer current. Ask for the switch again so AVA can check the backup before showing a new review."


def _prepare_health(names, cfg):
    from services.chat_engine_health import prepare_checks,failure
    try:
        outcomes = prepare_checks(names,cfg)
    except Exception:
        return "AVA could not finish checking the backup. Check Home, then ask for the switch again."
    return next((failure(name,cfg) for name,ok in outcomes.items() if not ok),None)


def _validation(names,cfg):
    from services.chat_engine_health import description
    return {name:description(name,cfg) for name in sorted(set(names))}


def _actor(person):
    actor = getattr(person, "on_behalf_of", None)
    return (
        actor if actor and actor.kind == "user" and actor.is_admin and actor.has("config.approve") else None
    )


def _switch_candidate(person, inputs, *, room=None):
    if _actor(person) is None:
        return Refuse("An administrator with configuration approval must request this change.")
    from services.config_writers import writer_lock
    from services.admin_state_migration import journal_path

    with writer_lock(journal_path()):
        cfg, backups, rows = _config(), _backup(), _rows()
        source = inputs.all_agents_on or inputs.failing_engine
        if inputs.agents and source is None and inputs.agents[0] in rows:
            source = _route(rows[inputs.agents[0]], cfg)
        slugs = (
            sorted(slug for slug, row in rows.items() if row.get("is_active") and _route(row, cfg) == source)
            if inputs.all_agents_on
            else sorted(set(inputs.agents))
        )
        if (
            not slugs
            or len(slugs) > 50
            or (not inputs.all_agents_on and len(slugs) != len(inputs.agents))
            or any(
                slug not in rows or not rows[slug].get("is_active") or _route(rows[slug], cfg) != source
                for slug in slugs
            )
        ):
            return Refuse("Name active agents currently using the specified failing engine.")
        complete = sorted(
            slug for slug, row in rows.items() if row.get("is_active") and _route(row, cfg) == source
        )
        if len(slugs) > 1 and slugs != complete:
            return Refuse(
                "A group switch must name the complete set of active agents on that one engine. Review the Agents page and name the entire set."
            )
        routes = {slug: backups["overrides"].get(slug, backups["default"]) for slug in slugs}
        known = _engines(cfg)
        if any(not name or name not in known or name == source for name in routes.values()):
            return Refuse("Configure a different backup engine in AVA Bot Operations before switching.")
        return TrustedInput(
            agents=slugs,
            failing_engine=source,
            routes=routes,
            source_routes={slug: source for slug in slugs},
            entire_engine=bool(inputs.all_agents_on) or len(slugs) > 1,
            snapshots={slug: _digest(rows[slug]) for slug in slugs},
            config_hash=_config_hash(cfg),
            backups_version=backups["version"],
            group_id=uuid4().hex,
            validation=_validation(routes.values(),cfg),
        )


def _back_members(revision):
    from services.revisions import RevisionStore
    from services.agent_writes import observe_agents

    history = RevisionStore()
    observe_agents(history)
    members = history.group(revision)
    if not members or any(
        row.state != "committed"
        or row.summary != "Engine switch from chat"
        or not row.target.startswith("agent:")
        or history.last_committed(row.target).rev != row.rev
        for row in members
    ):
        return None
    return members


def _back_candidate(person, inputs, *, room=None):
    if _actor(person) is None:
        return Refuse("An administrator with configuration approval must request this change.")
    from services.config_writers import writer_lock
    from services.admin_state_migration import journal_path
    from services.config_diff import apply_changes

    with writer_lock(journal_path()):
        members = _back_members(inputs.revision)
        if not members:
            return Refuse(_CHANGED)
        cfg, rows = _config(), _rows()
        routes = {}
        for row in members:
            slug = row.target[6:]
            if slug not in rows:
                return Refuse(_CHANGED)
            routes[slug] = _route(apply_changes(rows[slug], row.inverse), cfg)
        current = {slug: _route(rows[slug], cfg) for slug in routes}
        return TrustedInput(
            agents=sorted(routes),
            failing_engine=next(iter(current.values())),
            routes=routes,
            source_routes=current,
            snapshots={slug: _digest(rows[slug]) for slug in routes},
            config_hash=_config_hash(cfg),
            backups_version=0,
            group_id=members[0].group_id,
            revision=inputs.revision,
            validation=_validation(routes.values(),cfg),
        )


def _prepare_candidate(person, inputs, builder):
    from services.config_writers import writer_lock
    from services.admin_state_migration import journal_path
    from services.chat_engine_health import receipt
    candidate = builder(person, inputs)
    if isinstance(candidate, Refuse):
        return candidate
    cfg = _config()
    if _config_hash(cfg) != candidate.config_hash:
        return Refuse(_CHANGED)
    failure = _prepare_health(set(candidate.routes.values()), cfg)
    if failure:
        return Refuse(failure)
    with writer_lock(journal_path()):
        # Rebuild the exact candidate after bounded external I/O. No network
        # operations occur while configuration writers are excluded.
        current = builder(person, inputs)
        if isinstance(current, Refuse):
            return current
        fields = set(TrustedInput.model_fields) - {"group_id", "validation", "checks"}
        if any(getattr(candidate, field) != getattr(current, field) for field in fields):
            return Refuse(_CHANGED)
        checks = {name: receipt(name, cfg) for name in set(candidate.routes.values())}
        if any(value is None for value in checks.values()):
            return Refuse(_HEALTH)
        return candidate.model_copy(update={"checks": checks})


def prepare_switch(person, inputs, *, room=None):
    return _prepare_candidate(person, inputs, _switch_candidate)


def prepare_back(person, inputs, *, room=None):
    return _prepare_candidate(person, inputs, _back_candidate)


def preview(inputs):
    return [
        ["Agents", ", ".join(inputs.agents)],
        ["From engines", "; ".join(f"{slug}: {inputs.source_routes[slug]}" for slug in inputs.agents)],
        ["Destination engines", "; ".join(f"{slug}: {inputs.routes[slug]}" for slug in inputs.agents)],
        ["Calls", "Existing calls keep their current engine; new calls use the reviewed engine."],
        ["Backup checks", "; ".join(f"{name}: {check}" for name,check in inputs.validation.items())],
    ]


def precheck(person, inputs):
    if _actor(person) is None:
        return Refuse("Configuration approval access is required.")
    cfg, rows = _config(), _rows()
    if _config_hash(cfg) != inputs.config_hash or any(
        slug not in rows or _digest(rows[slug]) != inputs.snapshots.get(slug) for slug in inputs.agents
    ):
        return Refuse(_CHANGED)
    if inputs.revision is not None:
        members = _back_members(inputs.revision)
        if (
            not members
            or sorted(row.target[6:] for row in members) != inputs.agents
            or members[0].group_id != inputs.group_id
        ):
            return Refuse(_CHANGED)
    else:
        backups = _backup()
        if backups["version"] != inputs.backups_version or any(
            inputs.routes[slug] != backups["overrides"].get(slug, backups["default"])
            for slug in inputs.agents
        ):
            return Refuse(_CHANGED)
        complete = sorted(
            slug
            for slug, row in rows.items()
            if row.get("is_active") and _route(row, cfg) == inputs.failing_engine
        )
        if inputs.entire_engine and complete != inputs.agents:
            return Refuse(_CHANGED)
    from services.chat_engine_health import receipt
    if any(
        (receipt(name, cfg, since=inputs.checks[name]) is None)
        if name in inputs.checks else not _healthy(name, cfg)
        for name in set(inputs.routes.values())
    ):
        return Refuse(_HEALTH)
    return None


def execute(person, inputs):
    from services.config_writers import writer_lock
    from services.admin_state_migration import journal_path
    from services.revisions import Actor
    from services.agent_writes import update_agents_group

    with writer_lock(journal_path()):
        failure = precheck(person, inputs)
        if failure:
            return failure
        actor = _actor(person)
        if inputs.revision is not None:
            from services.config_undo import undo_revision

            result = undo_revision(inputs.revision, actor=Actor(actor.name, "user", actor.id))
            return (
                "The exact reviewed engine set was restored. See Change History."
                if result.ok
                else Refuse(_CHANGED)
            )
        cfg, rows, known = _config(), _rows(), _engines(_config())
        updates = {}
        for slug, destination in inputs.routes.items():
            extra = dict(rows[slug].get("extra_json") or {})
            if known[destination] == "pipeline":
                extra["pipeline"] = destination
                provider = ""
            else:
                extra.pop("pipeline", None)
                provider = destination
            updates[slug] = {"provider": provider, "extra_json": json.dumps(extra) if extra else None}
        from agents_store import AgentsStore
        from services.agent_writes import agent_snapshot, ProposalTargetChanged

        with AgentsStore() as store:

            def unchanged():
                if inputs.entire_engine:
                    current = sorted(
                        row["slug"]
                        for row in store.list_all()
                        if row.get("is_active")
                        and _route(agent_snapshot(row["slug"], agent_store=store), cfg)
                        == inputs.failing_engine
                    )
                    if current != inputs.agents:
                        return False
                return all(
                    _digest(agent_snapshot(slug, agent_store=store)) == inputs.snapshots[slug]
                    for slug in inputs.agents
                )

            try:
                revisions = update_agents_group(
                    updates,
                    actor=Actor(actor.name, "user", actor.id),
                    summary="Engine switch from chat",
                    group_id=inputs.group_id,
                    approved_by=actor.id,
                    agent_store=store,
                    precondition=unchanged,
                    postcondition=lambda: all(
                        _route(agent_snapshot(slug, agent_store=store), cfg) == inputs.routes[slug]
                        for slug in inputs.agents
                    ),
                )
            except ProposalTargetChanged:
                return Refuse(_CHANGED)
        revision = min(revisions.values())
        return f"Switched the reviewed agents for new calls. Change History revision {revision}. To switch back, ask: Switch back engine change revision {revision}. Any authorized administrator can review it."


def quoted_targets(name, inputs, quotes, words, directory):
    """Verify concrete identities in already-checked sender quotations."""
    from assistant.draft_directory import matches

    def engine_matches(quote,engine):
        return bool(matches((quote,),[{"slug":engine,"display_name":engine}]))

    if name == "engine.switch_back":
        quote = quotes.get("inputs.revision", "")
        import re

        return bool(re.search(r"(?<!\d)" + str(inputs.revision) + r"(?!\d)", quote))
    if inputs.all_agents_on:
        return engine_matches(quotes.get("inputs.all_agents_on", ""), inputs.all_agents_on)
    if len(set(inputs.agents)) != len(inputs.agents):
        return False
    for index, slug in enumerate(inputs.agents):
        named = matches((quotes.get(f"inputs.agents.{index}", ""),), directory)
        if len(named) != 1 or named[0]["slug"] != slug:
            return False
    if inputs.failing_engine and not engine_matches(quotes.get("inputs.failing_engine", ""), inputs.failing_engine):
        return False
    return True


def actions():
    from services.chat_actions import Action

    return {
        "engine.switch": Action(
            "engine.switch",
            "Switch to configured backup engine",
            "Changes every named agent's engine for new calls as one reversible Change History group.",
            "config.approve",
            "config.approve",
            SwitchInput,
            False,
            3,
            preview,
            precheck,
            execute,
            prepare=prepare_switch,
            bound_inputs=TrustedInput,
            version=3,
        ),
        "engine.switch_back": Action(
            "engine.switch_back",
            "Switch back an engine change",
            "Restores the exact engine-switch revision and agent set after checking for intervening edits.",
            "config.approve",
            "config.approve",
            BackInput,
            False,
            3,
            preview,
            precheck,
            execute,
            prepare=prepare_back,
            bound_inputs=TrustedInput,
            version=3,
        ),
    }
