"""Explicit future browser parity contracts; currently expected to fail until implemented."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[2]/'tests'))
from test_agent_browser_parity_joined import (
    browser_site,ask,joined,flow,people,signed,ready,draft,
)


def test_eligible_named_browser_ask_uses_real_signed_harness(browser_site):
    site=browser_site
    response=ask(site)
    assert response.status_code==200,response.text
    assert 'AVA' in response.json()['text']
    # Similar fallback prose is not proof: the real signed harness must receive a turn.
    assert len(site[0][3].turns)==1
    local_events=[r[0] for r in site[0][8]._db.execute('SELECT kind FROM events')]
    assert 'request_intent' in local_events and 'assistant' in local_events



def test_browser_request_identity_is_durable_and_retries_do_not_repeat_model_work(browser_site):
    from services import agent_store
    site=browser_site
    first=ask(site,'browser-synthetic-request-1')
    assert first.status_code==200,first.text
    requests=len(site[3])
    again=ask(site,'browser-synthetic-request-1')
    assert again.status_code==200,again.text
    assert again.json()['text']==first.json()['text']
    assert len(site[3])==requests  # Explicit transport retry, not a second operator question.
    assert agent_store.read('SELECT count(*) FROM agent_turns')[0][0]==1



def test_uncertain_harness_handoff_never_runs_browser_fallback(browser_site,monkeypatch):
    from services import agent_client,agent_store
    site=browser_site
    accepted=[]
    async def uncertain(path,payload):
        if path=='/turn':
            accepted.append(payload)
            raise agent_client.AgentUnavailable('synthetic accepted handoff lost its response')
        return await site[0][3].post(path,payload)
    monkeypatch.setattr(agent_client,'post',uncertain)
    response=ask(site,'browser-synthetic-uncertain-1')
    assert 1<=len(accepted)<=2  # Existing transport permits one retry of the same admitted turn.
    turn_ids={payload['turn_id'] for payload in accepted}
    assert len(turn_ids)==1
    assert {row[0] for row in agent_store.read('SELECT turn_id FROM agent_turns')}==turn_ids
    assert not site[3]  # No second inference through runtime.ask after unknown acceptance.
    assert agent_store.read('SELECT count(*) FROM agent_turns')[0][0]==1
    assert response.status_code in {200,202,503}
    assert 'I am AVA.' not in response.text

