"""Renderer opt-in is signed, optional and does not alter Core authorization."""
import pytest

from .test_agent_gateway import agent, env  # noqa: F401


def test_core_advertises_exact_capability_renderer_contract(agent):
    post, turn, _, _ = agent
    assert post('context', env(turn)).json()['capability_block'] is True


@pytest.mark.parametrize('opt_in', [None, False, True])
def test_capability_wording_defaults_legacy_and_only_explicit_opt_in_continues(agent, opt_in):
    from services.agent_response_words import self_description
    post, turn, actor, _ = agent
    extra = {} if opt_in is None else {'capability_block': opt_in}
    response = post('tool', env(turn, name='self_description', arguments={}, declared_intent='read', **extra)).json()
    canonical = self_description(actor)
    assert response['result']['text'] == canonical
    if opt_in is True:
        assert response['capability_text'] == canonical and not response.get('terminal')
    else:
        assert response['terminal'] is True and response['answer_text'] == canonical
        assert 'capability_text' not in response


@pytest.mark.parametrize('flag', ['yes', 1, None, {}, 'unknown-v2'])
def test_unrecognized_renderer_flag_fails_closed(agent, flag):
    post, turn, _, _ = agent
    response = post('tool', env(turn, name='self_description', arguments={}, declared_intent='read', capability_block=flag))
    assert response.status_code == 400 and response.json() == {'error': 'bad_request'}
