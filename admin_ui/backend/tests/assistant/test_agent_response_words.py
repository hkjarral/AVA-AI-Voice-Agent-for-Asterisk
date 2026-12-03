import pytest
from services.agent_response_words import REFUSALS, refusal_sentence, self_description
from services.principal import Principal
from services.accounts import ROLE_CAPABILITIES

@pytest.mark.parametrize('code', sorted(REFUSALS))
def test_each_refusal_has_exact_fixed_sentence(code):
    assert refusal_sentence(code) == REFUSALS[code]
    assert 'approval process' not in refusal_sentence(code)


def test_self_description_intersects_grants():
    admin = Principal('user','a','Admin',ROLE_CAPABILITIES['admin'],True)
    viewer = Principal('user','v','Viewer',ROLE_CAPABILITIES['viewer'],False)
    assert 'You can confirm supported changes' in self_description(admin)
    assert 'separate administrator' not in self_description(admin)
    assert 'permitted call content' not in self_description(viewer)
    assert 'Ask a linked administrator' in self_description(viewer)
    from services.chat_authority import ChatPrincipal
    group = ChatPrincipal('service', 'gateway', 'gateway', frozenset({'calls.read'}), False,
                          group_id='g', audience='call_content')
    assert self_description(group) == "My access here follows this group's permissions and your current grants. I can read call history and call statistics."


def test_no_authority_from_role_name():
    admin_without_grants = Principal('user','a','admin',frozenset(),True)
    assert self_description(admin_without_grants) == 'I have no granted operations in this chat.'


def test_counts_chat_description_respects_real_audience_ceiling():
    from services.chat_authority import ChatPrincipal, CEILINGS
    from assistant.registry import REGISTRY, load_tools, permits_tool
    import catalog
    from assistant.tools.catalog import needs
    actor = ChatPrincipal('service', 'gateway', 'gateway', CEILINGS['counts'], False,
                          on_behalf_of=Principal('user','group-member','Member',CEILINGS['counts'],False),
                          group_id='group-fixture', audience='counts')
    load_tools()
    assert permits_tool(actor, REGISTRY['self_description'])
    assert not permits_tool(actor, REGISTRY['list_calls'])
    assert not permits_tool(actor, REGISTRY['get_agent'])
    assert needs(actor, catalog.resources()['calls.list']) is not None
    text = self_description(actor)
    assert 'call statistics' in text
    assert 'system status' in text
    assert 'read call history' not in text
    assert 'read configuration.' not in text
    assert 'prepare' not in text
    assert 'confirm' not in text
