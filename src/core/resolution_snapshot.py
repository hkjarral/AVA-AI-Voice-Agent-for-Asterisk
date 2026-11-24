"""Inspect agent routing without opening a call, registering providers or writing state."""
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from src.config.provider_instances import is_full_agent_provider, is_modular_provider_key
from src.core.agent_store import EngineAgentStore
from src.core.transport_orchestrator import (
    TransportOrchestrator, agent_selector, selected_provider, use_default_pipeline,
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


def snapshot(config, agents=None):
    """Snapshot configured, eligible destinations. Network and device readiness are outside this view."""
    from src.core.route_persona import observe_text
    from src.pipelines.orchestrator import selected_pipeline_name

    orchestrator = TransportOrchestrator(config.dict())
    store = EngineAgentStore(str(agents.path)) if agents is not None else _AbsentStore()
    orchestrator.agent_store = store
    providers = {name for name, block in config.providers.items()
                 if not is_modular_provider_key(name) and block.get("enabled", True)
                 and is_full_agent_provider(name, block)}
    rows = []
    for selector, value in selectors_for(agents, config.contexts or {}):
        name, method = agent_selector({selector: value}, store)
        context = orchestrator.get_context_config(name, method)
        rejected = bool(name and context is None)
        provider = selected_provider(None, context, config.default_provider, config.default_provider)
        effective = provider if provider in providers else config.default_provider
        requested = context.pipeline if context else None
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
        if rejected:
            row.update(greeting=None, greeting_source=None, prompt_sha256=None, prompt_source=None)
        else:
            row.update(observe_text(config, context, row["provider"], pipeline, context_name=name))
            if context and context.legacy_context_name:
                for field in ("greeting_source", "prompt_source"):
                    if row[field] == "agent":
                        row[field] = "context:" + context.legacy_context_name
        rows.append(row)
    return rows
