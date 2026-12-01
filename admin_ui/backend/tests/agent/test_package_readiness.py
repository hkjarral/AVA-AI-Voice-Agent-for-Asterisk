"""One-package readiness respects captured intent and independent channel health."""
import pytest

from services import agent_readiness


def intent(installed=True, enabled=None, tools=True):
    return {'bot': {'installed': True, 'running': True, 'disabled': False},
            'agent': {'installed': installed, 'running': installed, 'disabled': False},
            'AVA_AGENT_ENABLED': enabled, 'tools_enabled': tools}


def agent(**changes):
    return {'generation': 8, 'health': 'bootstrapped', 'api_version': 1, 'last_seen_at': 990.0} | changes


@pytest.mark.parametrize('installed,enabled,expected', [
    (False, None, False), (False, 'true', False), (True, None, True),
    (True, 'true', True), (True, 'false', False), (True, '0', False),
    (True, False, False), (True, True, True)])
def test_captured_intent_and_effective_environment_gate_harness(installed, enabled, expected):
    assert agent_readiness.harness_enabled(intent(installed, enabled, tools=True)) is expected
    assert agent_readiness.harness_enabled(intent(installed, enabled, tools=False)) is expected


@pytest.mark.parametrize('value', [{}, {'agent': {}}, {'agent': {'installed': 'false'}},
    intent(enabled='invalid')])
def test_missing_or_malformed_intent_never_counts_as_deliberately_disabled(value):
    with pytest.raises(ValueError):
        agent_readiness.harness_enabled(value)


@pytest.mark.parametrize('captured', [intent(False), intent(True, 'false')])
def test_intentionally_disabled_harness_needs_only_fresh_channels(captured):
    assert agent_readiness.package_state(captured, channels_seen=995, agent=None,
        after_generation=7, started_at=992, now=1000) == agent_readiness.READY
    assert agent_readiness.retry_action(captured, channels_seen=995, agent=None, now=1000) == 'running'


def test_enabled_harness_requires_new_generation_fresh_heartbeat_and_channels():
    values = dict(channels_seen=995, agent=agent(), after_generation=7, started_at=992, now=1000)
    assert agent_readiness.package_state(intent(), **values) == agent_readiness.READY
    for changes in ({'agent': agent(generation=7)}, {'agent': agent(last_seen_at=960)},
                    {'channels_seen': 990}, {'channels_seen': 930}, {'agent': None}):
        assert agent_readiness.package_state(intent(), **(values | changes)) == agent_readiness.WAITING
    assert agent_readiness.package_state(intent(), **(values | {'agent': agent(api_version=2)})) == agent_readiness.INCOMPATIBLE


def test_healthy_channels_with_stale_enabled_harness_select_one_repair():
    assert agent_readiness.retry_action(intent(), channels_seen=995, agent=agent(last_seen_at=960), now=1000) == 'repair'
    assert agent_readiness.retry_action(intent(), channels_seen=995, agent=agent(), now=1000) == 'running'
    assert agent_readiness.retry_action(intent(), channels_seen=930, agent=agent(), now=1000) == 'start'


def test_disabled_channels_do_not_prevent_enabled_harness_generation_proof():
    captured=intent();captured['bot']['disabled']=True
    assert agent_readiness.package_state(captured,channels_seen=None,agent=agent(),after_generation=7,
        started_at=992,now=1000)==agent_readiness.READY
    assert agent_readiness.retry_action(captured,channels_seen=None,agent=agent(last_seen_at=950),now=1000)=='repair'
