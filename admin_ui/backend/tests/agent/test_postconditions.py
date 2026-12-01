"""Every registered action declares a post-condition; Core, not the model, evaluates it."""
from services import chat_actions
from services.agent_postconditions import INCONCLUSIVE, NOT_VERIFIED, VERIFIED, catalog_read, evaluate


def test_every_registered_action_declares_a_postcondition():
    assert set(chat_actions.ACTIONS) == {
        "service.restart", "pbx.reload_dialplan", "pbx.reload_pjsip", "pbx.qualify_endpoint", "pbx.channel_hangup",
        "pbx.queue_member_pause", "call.place", "engine.switch", "engine.switch_back", "agent.set_enabled",
        "agent.set_default", "proposal.apply", "proposal.undo"}
    assert all(action.postcondition is not None and action.postcondition.reads for action in chat_actions.ACTIONS.values())


def condition(name):
    return chat_actions.ACTIONS[name].postcondition


def test_service_restart_compares_the_named_component():
    health = {"components": [{"name": "ai_engine", "state": "ready"}, {"name": "admin_ui", "state": "error"}]}
    assert evaluate(condition("service.restart"), {"service": "ai_engine"}, {}, "system_health", health) == VERIFIED
    assert evaluate(condition("service.restart"), {"service": "admin_ui"}, {}, "system_health", health) == NOT_VERIFIED
    assert evaluate(condition("service.restart"), {"service": "local_ai_server"}, {}, "system_health", health) == INCONCLUSIVE
    assert evaluate(condition("service.restart"), {"service": "ai_engine"}, {}, "list_calls", health) == INCONCLUSIVE


def test_counts_and_missing_targets_are_never_verified():
    assert evaluate(condition("pbx.channel_hangup"), {"channel": "PJSIP/1-1"}, {}, "pbx_live_calls", {"live_channels": 3}) == INCONCLUSIVE
    assert evaluate(condition("pbx.channel_hangup"), {"channel": "PJSIP/1-1"}, {}, "pbx_live_calls",
                    {"live_channels": [{"channel": "PJSIP/2-1"}]}) == VERIFIED
    assert evaluate(condition("engine.switch"), {}, {}, "effective_settings", {"settings": {}}) == INCONCLUSIVE
    # Dispatch records come from Core's stores; see test_agent_review_fixes for the real shapes.
    assert evaluate(condition("agent.set_enabled"), {"slug": "a", "enabled": False}, {}, "get_agent",
                    {"found": True, "agent": {"slug": "a", "is_active": True}}) == NOT_VERIFIED


def test_service_restart_reads_the_catalog_health_shape_and_admin_from_the_dispatch():
    catalog = {"components": {"ai_engine": {"status": "connected"}, "local_ai_server": {"status": "error"}}}
    assert evaluate(condition("service.restart"), {"service": "ai_engine"}, {}, "system_health", catalog) == VERIFIED
    assert evaluate(condition("service.restart"), {"service": "local_ai_server"}, {}, "system_health", catalog) == NOT_VERIFIED
    # Admin never lists itself: Core's bound observation of the fresh start is the evidence.
    verified = {"state": "done", "result": "Admin restart verified: a fresh start is healthy."}
    assert evaluate(condition("service.restart"), {"service": "admin_ui"}, {}, "system_health", catalog) == INCONCLUSIVE
    assert evaluate(condition("service.restart"), {"service": "admin_ui"}, verified, "system_health", catalog) == VERIFIED
    assert evaluate(condition("service.restart"), {"service": "admin_ui"}, {"state": "observing", "result": "waiting"},
                    "system_health", catalog) == INCONCLUSIVE


def test_catalog_reads_map_to_the_postcondition_read_name_and_evidence():
    envelope = {"data": {"components": {"ai_engine": {"status": "connected"}}}, "next_cursor": None, "truncated": False}
    assert catalog_read("ava_read", {"resource": "system.health"}, envelope) == ("system_health", envelope["data"])
    assert catalog_read("system_health", {}, {"components": []}) == ("system_health", {"components": []})
    assert catalog_read("ava_read", {}, {"data": "x"}) == ("ava_read", {"data": "x"})
