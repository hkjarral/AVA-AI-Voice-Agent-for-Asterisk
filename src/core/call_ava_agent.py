"""Closed route and tool policy for the built-in operator phone agent."""
from collections.abc import Mapping

from src.config.provider_instances import FULL_AGENT_KINDS, provider_kind


def _field(source, name, default=None):
    return source.get(name, default) if isinstance(source, Mapping) else getattr(source, name, default)


def _route(config, selector, default_context):
    providers = _field(config, "providers", {}) or {}
    pipelines = _field(config, "pipelines", {}) or {}
    if not isinstance(providers, Mapping) or not isinstance(pipelines, Mapping):
        return None, "unavailable"
    if selector is None:
        if default_context is None:
            return None, "unavailable"
        pipeline = _field(default_context, "pipeline")
        provider = _field(default_context, "provider") or _field(config,"default_provider")
        if pipeline:
            kind, name = "pipeline", pipeline
        elif provider in providers:
            kind, name = "provider", provider
        elif not _field(default_context, "provider"):
            kind, name = "pipeline", _field(config,"active_pipeline")
        else:
            return None, "unavailable"
    else:
        kind, name = _field(selector, "kind"), _field(selector, "name")
    if not isinstance(name, str) or not name:
        return None, "unavailable"
    if kind == "pipeline" and name in pipelines and _field(pipelines[name],"enabled",True) is not False:
        return (kind,name), None
    if kind == "provider" and name in providers and _field(providers[name],"enabled",True) is not False:
        implementation = provider_kind(name,providers[name])
        if implementation == "elevenlabs_agent":
            return None, "hosted_actions"
        if implementation in FULL_AGENT_KINDS:
            return (kind,name), None
    return None,"unavailable"


def phone_route(config, selector, default_context):
    return _route(config, selector, default_context)[0]


def phone_route_reason(config, selector, default_context):
    return _route(config, selector, default_context)[1]
