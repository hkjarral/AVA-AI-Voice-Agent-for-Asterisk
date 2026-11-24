"""Inspect agent routing without opening a call, registering providers or writing state."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from hashlib import sha256

from src.config.provider_instances import is_full_agent_provider, is_modular_provider_key
from src.core.agent_store import EngineAgentStore
from src.core.transport_orchestrator import (
    TransportOrchestrator, agent_selector, effective_session_provider, selected_provider, use_default_pipeline,
)


@dataclass(frozen=True)
class AgentSource:
    path: Path
    extra_selectors: tuple[str, ...] = ()


class _AbsentStore:
    def available(self):
        return False

    def default_slug(self):
        return None


def selectors_for(agents, contexts=()):
    """Produce unique cases in stable order, including inactive and known deleted names."""
    rows = []
    if agents is not None:
        store = EngineAgentStore(str(agents.path))
        if store.available():
            with closing(store._conn()) as db:
                rows = list(db.execute("SELECT slug,display_name FROM agents ORDER BY slug"))
    cases = [("default", None)]
    for slug, name in rows:
        cases.extend((("AI_AGENT", slug), ("AI_AGENT", name),
                      ("AI_AGENT", slug.upper().replace("_", "-")), ("AI_CONTEXT", name)))
    for name in sorted(contexts):
        cases.append(("AI_CONTEXT", name))
        if not rows:
            cases.append(("AI_AGENT", name))
    for name in agents.extra_selectors if agents else ():
        cases.extend((("AI_AGENT", name), ("AI_CONTEXT", name)))
    return list(dict.fromkeys(cases))


def _rows(config, agents, calls):
    from src.core.route_persona import render_persona
    from src.pipelines.orchestrator import selected_pipeline_name

    orchestrator = TransportOrchestrator(config.dict())
    store = EngineAgentStore(str(agents.path)) if agents is not None else _AbsentStore()
    orchestrator.agent_store = store
    providers = {name for name, block in config.providers.items()
                 if not is_modular_provider_key(name) and block.get("enabled", True)
                 and is_full_agent_provider(name, block)}
    for call in calls:
        selector, value = call["selector"], call.get("selector_value")
        override = call.get("ai_provider")
        channel_vars = {selector: value}
        if override:
            channel_vars["AI_PROVIDER"] = override
        name, method = agent_selector(channel_vars, store)
        context = orchestrator.get_context_config(name, method)
        rejected = bool(name and context is None)
        provider = selected_provider(override, context, config.default_provider, config.default_provider)
        effective = effective_session_provider(provider, config.default_provider, providers)
        requested = context.pipeline if context else None
        if override:
            requested = None if override in providers else override
        pipeline = None
        if use_default_pipeline(requested, effective, providers):
            pipeline = selected_pipeline_name(requested, config.active_pipeline, config.pipelines)
            if requested and requested not in config.pipelines:
                rejected = True
        row = {
            "selector": selector, "selector_value": value,
            "agent": context.agent_slug if context and not rejected else None,
            "provider": None if rejected or pipeline else effective,
            "pipeline": None if rejected else pipeline,
            "outcome": "rejected" if rejected else ("resolved" if value is not None else "fallback_default"),
        }
        session = SimpleNamespace(call_id=call.get("id", "snapshot-call"), context_name=name,
                                  caller_name=call.get("caller_name"), caller_number=call.get("caller_number"),
                                  is_outbound=call.get("entry") == "outbound",
                                  outbound_custom_vars=call.get("outbound_custom_vars"))
        persona = None if rejected else render_persona(config, context, row["provider"], pipeline, session)
        yield call, row, context, persona


def snapshot(config, agents=None):
    """Inspect historical selector outcomes with a deterministic anonymous caller."""
    cases = ({"selector": key, "selector_value": value} for key, value in selectors_for(agents, config.contexts or {}))
    rows = []
    for _, row, context, text in _rows(config, agents, cases):
        row.update(greeting=text.greeting if text else None, greeting_source=text.greeting_source if text else None,
                   prompt_sha256=sha256(text.prompt.encode()).hexdigest() if text and text.prompt is not None else None,
                   prompt_source=text.prompt_source if text else None)
        if context and context.legacy_context_name:
            for field in ("greeting_source", "prompt_source"):
                if row[field] == "agent":
                    row[field] = "context:" + context.legacy_context_name
        rows.append(row)
    return rows


def snapshot_calls(config, agents, calls):
    """Inspect explicitly supplied synthetic calls, including channel overrides and rendered prompts."""
    return [{"id": call["id"], "agent": row["agent"], "provider": row["provider"], "pipeline": row["pipeline"],
             "greeting": text.greeting if text else None, "prompt": text.prompt if text else None}
            for call, row, _, text in _rows(config, agents, calls)]
