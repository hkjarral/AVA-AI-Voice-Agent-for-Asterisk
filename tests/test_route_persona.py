"""The snapshot and live provider paths share persona selection, without contacting a vendor."""
from datetime import datetime, timezone
from hashlib import sha256
from types import SimpleNamespace as NS

import pytest

from src.core.route_persona import observe_text, resolve_persona
from src.core.transport_orchestrator import ContextConfig


def installation(kind, **provider):
    return NS(providers={"desk": {"type": kind, **provider}}, pipelines={},
              llm=NS(initial_greeting="Global {caller_name}", prompt="Global prompt"))


@pytest.mark.parametrize(("kind", "greeting", "prompt", "source"), [
    ("openai_realtime", "Global {caller_name}", "Global prompt", "llm_defaults"),
    ("grok", "Global {caller_name}", "Global prompt", "llm_defaults"),
    ("deepgram", "Global {caller_name}", "Global prompt", "llm_defaults"),
    ("google_live", None, None, "builtin"),
    ("local", None, None, "builtin"),
    ("elevenlabs_agent", None, None, "provider:desk"),
])
def test_real_full_agent_defaults_and_unknown_hosted_persona(kind, greeting, prompt, source):
    config = installation(kind)
    selected = resolve_persona(config, None, "desk", None)
    assert (selected.greeting, selected.prompt) == (greeting, prompt)
    assert (selected.greeting_source, selected.prompt_source) == (source, source)
    rendered = observe_text(config, None, "desk", None)
    assert rendered["greeting"] == greeting


def test_raw_agent_templates_stay_portable_and_observation_uses_fixed_selector_and_clock():
    config = installation("deepgram", greeting="Do not use")
    ctx = ContextConfig(greeting="Hi {caller_name} at {context_name}", prompt="At {current_datetime_iso}")
    raw = resolve_persona(config, ctx, "desk", None)
    assert (raw.greeting, raw.prompt) == (ctx.greeting, ctx.prompt)
    assert raw.greeting_source == raw.prompt_source == "agent"
    actual = observe_text(config, ctx, "desk", None, context_name="front-desk",
                          instant=datetime(2042, 2, 3, 4, 5, 6, tzinfo=timezone.utc))
    assert actual["greeting"] == "Hi there at front-desk"
    assert actual["prompt_sha256"] == sha256(b"At 2042-02-03T04:05:06+00:00").hexdigest()


def test_named_grok_inherits_template_by_field_and_explicit_empty_goes_to_llm():
    cfg = installation("grok", greeting="")
    cfg.providers["grok"] = {"greeting": "base hello", "instructions": "shared prompt"}
    first = resolve_persona(cfg, None, "desk", None)
    assert (first.greeting_source, first.prompt_source) == ("llm_defaults", "provider:grok")
    assert (first.greeting, first.prompt) == ("Global {caller_name}", "shared prompt")


def test_deepgram_builtins_and_typed_config_ignores_unused_prompt_alias():
    cfg = installation("deepgram", prompt="Raw undeclared property")
    cfg.llm.initial_greeting = cfg.llm.prompt = ""
    selected = resolve_persona(cfg, None, "desk", None)
    assert selected.greeting == "Hello, how can I help you today?"
    assert selected.prompt == "You are a helpful assistant."
    assert selected.greeting_source == selected.prompt_source == "builtin"


def test_pipeline_precedence_and_templating_differ_by_source_even_for_equal_text():
    cfg = installation("local")
    cfg.pipelines = {"office": NS(options={"llm": {"system_prompt": "Global {caller_name}"}})}
    selected = resolve_persona(cfg, None, None, "office")
    assert (selected.greeting_source, selected.prompt_source) == ("llm_defaults", "provider:office")
    observed = observe_text(cfg, None, None, "office")
    assert observed["greeting"] == "Global there"
    assert observed["prompt_sha256"] == sha256(b"Global {caller_name}").hexdigest()
    explicit = observe_text(cfg, ContextConfig(prompt="Global {caller_name}"), None, "office")
    assert explicit["prompt_source"] == "agent"
    assert explicit["prompt_sha256"] == sha256(b"Global there").hexdigest()


def test_missing_route_cannot_speak_an_agents_text():
    ctx = ContextConfig(greeting="Existing agent greeting", prompt="Existing agent prompt")
    text = resolve_persona(installation("local"), ctx, None, None)
    assert text.greeting is None and text.prompt is None
