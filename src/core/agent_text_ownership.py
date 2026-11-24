"""Evaluate whether moving legacy text onto an agent preserves every call route."""
from dataclasses import dataclass
import re

from src.config.provider_instances import is_full_agent_provider, is_modular_provider_key
from src.core.agent_text_markers import owns_text
from src.core.route_persona import builtin_text, resolve_persona
from src.config.provider_instances import provider_kind
from src.core.transport_orchestrator import ContextConfig


@dataclass(frozen=True)
class RouteText:
    name: str
    kind: str
    value: str | None
    source: str
    key: str | None
    environment_managed: bool = False
    builtin: str | None = None
    provider_disabled: bool = False


@dataclass(frozen=True)
class FieldDecision:
    materializable: bool
    value: str | None
    sources: tuple[str, ...]
    routes: tuple[RouteText, ...]


def _source_key(field, source, pipeline):
    if source == "llm_defaults":
        return "llm.initial_greeting" if field == "greeting" else "llm.prompt"
    if source.startswith("provider:"):
        name = source.removeprefix("provider:")
        if pipeline:
            return f"pipelines.{name}.options.llm.system_prompt"
        return f"providers.{name}." + ("greeting" if field == "greeting" else "instructions")
    return None


def _decision(field, explicit, routes):
    sources = tuple(dict.fromkeys(route.source for route in routes))
    if explicit and explicit.strip():
        return FieldDecision(True, explicit, sources, routes)
    values = {route.value for route in routes}
    if len(values) != 1 or explicit or all(route.provider_disabled for route in routes):
        return FieldDecision(False, None, sources, routes)
    value = next(iter(values))
    if any(route.environment_managed for route in routes):
        return FieldDecision(False, None, sources, routes)
    if sources == ("builtin",):
        return FieldDecision(all(route.builtin == value for route in routes), None, sources, routes)
    if not value:
        # ElevenLabs may supply an unknown hosted persona. It cannot be materialised locally.
        return FieldDecision(False, None, sources, routes)
    for route in routes:
        if field == "prompt" and route.kind == "provider":
            # The old engine appends outbound lead data to an explicit full-agent
            # prompt. It does not append that data to a provider-owned prompt.
            return FieldDecision(False, None, sources, routes)
        if route.kind == "pipeline" and route.source == "llm_defaults":
            # Legacy pipelines already interpolate global text through the agent template renderer.
            continue
        if re.search(r"\{[\w.]+\}", value):
            # Includes arbitrary metadata supplied by pre-call tools as well as known caller variables.
            return FieldDecision(False, None, sources, routes)
    return FieldDecision(True, value, sources, routes)


def assess_agent_text(config, row):
    """Compare current and re-enabled full-agent routes plus selectable pipeline routes.

    AI_PROVIDER can select another route independently of an agent's default.
    Network readiness is transient, so include configured routes even when
    a provider has no usable credentials at the time the migration runs.
    """
    context = ContextConfig(prompt=row.get("prompt"), greeting=row.get("greeting"))
    routes = [(key, "provider") for key, block in config.providers.items()
              if not is_modular_provider_key(key)
              and is_full_agent_provider(key, block)]
    routes.extend((key, "pipeline") for key in config.pipelines)
    fields = {"greeting": [], "prompt": []}
    for name, kind in routes:
        pipeline = kind == "pipeline"
        disabled = not pipeline and not config.providers[name].get("enabled", True)
        declared = getattr(config, "_declared_persona_keys", None)
        persona = resolve_persona(config, context, None if pipeline else name, name if pipeline else None)
        for field, observations in fields.items():
            value = getattr(persona, field)
            source = getattr(persona, field + "_source")
            key = _source_key(field, source, pipeline)
            # A dormant explicitly configured value remains an operator-editable source.
            # A disabled placeholder with no text does not participate in active calls.
            if disabled and (not source.startswith("provider:") or (declared is not None and key not in declared)):
                continue
            external = key in getattr(config, "_dynamic_persona_keys", ())
            actual_kind = "pipeline" if pipeline else provider_kind(name, config.providers[name])
            observations.append(RouteText(name, kind, None if external else value, source, key,
                                          external, builtin_text(field, actual_kind),
                                          disabled))
    return {field: _decision(field, getattr(context, field), tuple(observations))
            for field, observations in fields.items()}


def ownership_report(config, db_path):
    """Describe editing locations for the persisted operator configuration, without creating a DB."""
    from contextlib import closing
    from pathlib import Path
    from src.core.agent_store import EngineAgentStore

    path = Path(db_path)
    rows = []
    if path.is_file():
        with closing(EngineAgentStore(str(path))._conn()) as conn:
            rows = [dict(row) for row in conn.execute("SELECT * FROM agents ORDER BY slug")]
    unmanaged = not any(row["is_active"] and row["is_default"] for row in rows)
    declared = getattr(config, "_declared_persona_keys", frozenset())
    usage = {}
    agents = {}
    for row in rows:
        fields = {}
        slug = row["slug"]
        for field, decision in assess_agent_text(config, row).items():
            owned = bool(row.get(field)) or owns_text(row, field)
            routes = []
            if not owned:
                seen = set()
                for route in decision.routes:
                    key = route.key
                    if key and key not in seen and key in declared:
                        usage.setdefault(key, []).append({"slug": slug, "display_name": row["display_name"]})
                        seen.add(key)
                    routes.append({"name": route.name, "kind": route.kind, "value": route.value,
                                   "source": route.source, "key": key, "environment_managed": route.environment_managed,
                                   **({"provider_disabled": True} if route.provider_disabled else {})})
            fields[field] = {"owned": owned, "routes": routes}
        agents[slug] = fields
    return {"deprecations": [] if unmanaged else sorted(declared.difference(usage)), "usage": usage,
            "agent_text": agents, "unmanaged_routes": unmanaged}
