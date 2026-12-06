"""Identify configured persona keys without retaining their raw or expanded text."""
import os
import re

from src.config.loaders import deep_merge_dicts


def persona_sources(layers):
    merged = {}
    for layer in layers:
        if isinstance(layer, dict):
            merged = deep_merge_dicts(merged, {key: layer[key] for key in ("llm", "providers", "pipelines") if key in layer})
    declared = set()
    dynamic = set()

    def inspect(key, value):
        if isinstance(value, str) and value.strip():
            declared.add(key)
            if re.search(r"\$(?:\{|[A-Za-z_])", value):
                dynamic.add(key)

    llm = merged.get("llm") or {}
    for field, env in (("initial_greeting", "GREETING"), ("prompt", "AI_ROLE")):
        key = f"llm.{field}"
        value = llm.get(field) if isinstance(llm, dict) else None
        inspect(key, value)
        if key not in declared and os.environ.get(env) is not None:
            dynamic.add(key)
    providers = merged.get("providers")
    for name, block in providers.items() if isinstance(providers, dict) else ():
        if isinstance(block, dict):
            for field in ("greeting", "instructions", "prompt"):
                inspect(f"providers.{name}.{field}", block.get(field))
    pipelines = merged.get("pipelines")
    for name, block in pipelines.items() if isinstance(pipelines, dict) else ():
        options = block.get("options") if isinstance(block, dict) else None
        llm_options = options.get("llm") if isinstance(options, dict) else None
        if isinstance(llm_options, dict):
            inspect(f"pipelines.{name}.options.llm.system_prompt", llm_options.get("system_prompt"))
    return frozenset(declared), frozenset(dynamic)
