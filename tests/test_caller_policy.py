import pytest
from pydantic import ValidationError

from src.config.caller_verification import CallerVerificationConfig
from src.config_apply import classify_config_change
from src.core.caller_identity import Requirement, Trust, VerificationPolicy
from src.core.caller_policy import CallerRules
from src.tools.runtime_config import ToolConfigPolicyError, ToolRuntimeGeneration


@pytest.mark.parametrize("bad", [
    None, False, {"enabled": "yes"}, {"default": "weaker"}, {"pin": "bogus"},
    {"tools": {"transfer": "pin"}}, {"agents": {"desk": "none"}},
    {"agents": {"Desk ": "pin"}}, {"tools": {"name ": "pin"}},
    {"ttl_seconds": True}, {"challenge_seconds": 121}, {"ttl_seconds": 0},
    {"allow_preference_enrollment": 1}, {"tools": {"lamp": ["external"]}},
])
def test_invalid_config_rejected_before_publication(bad):
    with pytest.raises(ValidationError):
        CallerVerificationConfig.model_validate(bad)
    with pytest.raises(ToolConfigPolicyError, match="Invalid caller verification"):
        ToolRuntimeGeneration.build(generation_id=2, config={"caller_verification": bad})


def test_generation_pins_rules_and_reloads_for_new_calls():
    raw = {"enabled": True, "default": "either", "agents": {"desk": "pin"}, "tools": {"lamp": "external"}}
    config = {"caller_verification": raw}
    assert classify_config_change({}, config).recommended_apply_method == "hot_reload"
    old = ToolRuntimeGeneration.build(generation_id=1, config=config).caller_rules
    raw["tools"].clear()
    new = ToolRuntimeGeneration.build(generation_id=2, config=config).caller_rules
    assert old.policy("desk", "lamp").accepted_methods() == frozenset()
    assert old.policy("other", "lamp").accepted_methods() == {Trust.EXTERNAL}
    assert old.policy("other", "public").accepted_methods() == set(Trust)
    assert new.policy("desk", "lamp").accepted_methods() == {Trust.PIN}


def test_trusted_policy_cannot_be_weakened():
    trusted = VerificationPolicy(True, tool=Requirement.PIN)
    for enabled in (True, False):
        for requirement in ("none", "pin", "either", "external"):
            rules = CallerRules.compile({"enabled": enabled, "default": requirement})
            merged = rules.restrict("desk", "lamp", trusted)
            assert merged.accepted_methods() == ({Trust.PIN} if enabled and requirement != "external" else set())
            assert not rules.restrict("desk", "lamp", VerificationPolicy(False, tool=Requirement.PIN)).accepted_methods()


def test_real_engine_binds_after_agent_resolution_and_preserves_admitted_generation():
    from src.core.models import CallSession
    from src.engine import Engine
    from src.tools.caller_access import AccessDenied, require_public

    engine = Engine.__new__(Engine)
    engine._tool_generation = ToolRuntimeGeneration.build(
        generation_id=1, config={"caller_verification": {"agents": {"desk": "pin"}}},
    )
    owner = CallSession("call", "call", context_name="route")
    engine._resolve_session_tool_runtime(owner)
    assert owner.caller_access is None
    with pytest.raises(AccessDenied):
        require_public(owner, "lookup")
    engine._tool_generation = ToolRuntimeGeneration.build(generation_id=2, config={})
    owner.agent_slug = "desk"
    engine._resolve_session_tool_runtime(owner, final_agent=True)
    with pytest.raises(AccessDenied):
        require_public(owner, "lookup")
    fresh = CallSession("call2", "call2", agent_slug="desk")
    engine._resolve_session_tool_runtime(fresh, final_agent=True)
    require_public(fresh, "lookup")
