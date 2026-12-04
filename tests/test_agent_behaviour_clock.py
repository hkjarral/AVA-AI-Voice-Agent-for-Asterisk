"""Evaluation clocks must agree before an answering request can leave the fixture."""
import json
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))
from test_agent_behaviour_joined import baseline_site,joined,flow,people,signed,ready,call
from test_request_safety_journey import _message


def test_prompt_query_window_and_brief_share_seed_clock(baseline_site):
    site=baseline_site
    def query(wire):
        system=wire['messages'][0]['content']
        assert 'The current time is 2026-12-03T12:30:00+00:00 (UTC).' in system
        return call('query_calls',{'last_minutes':1440,'declared_intent':'read'})
    def finish(wire):
        result=json.loads(wire['messages'][-1]['content'])
        assert result['coverage']['period_resolved']['end']=='2026-12-03T12:30:00+00:00'
        assert result['totals']['calls']==2
        assert '2026-12-03T12:30:00+00:00' in wire['messages'][0]['content']
        return {'content':'There were 2 calls.'}
    site[6].extend([query,finish])
    response=_message(site[2],site[1],'How many calls in the last 24 hours?')
    assert response['text']=='There were 2 calls.'


def test_prompt_clock_guard_rejects_drift_before_transport():
    import pytest
    from agent_behaviour.clock import assert_prompt_clock
    with pytest.raises(AssertionError,match='differs'):
        assert_prompt_clock({'messages':[{'role':'system','content':'The current time is 2026-12-04T16:21:44+00:00 (UTC).'}]})
    with pytest.raises(AssertionError,match='no authoritative clock'):
        assert_prompt_clock({'messages':[{'role':'system','content':'An answering prompt without its clock.'}]})


def test_catalog_window_and_deployment_brief_share_fixed_clock(baseline_site):
    import asyncio
    from api import calls as calls_api
    from services import agent_brief
    from assistant.dispatcher import call_tool
    assert calls_api._utcnow().isoformat()=='2026-12-03T12:30:00+00:00'
    actor=baseline_site[1]
    brief=asyncio.run(agent_brief.build(actor))['untrusted_deployment_brief']
    assert brief['calls']['last_30_days']=={'completed':2}
    async def proof():
        result=await call_tool(actor,'call_stats',{'window_hours':24})
        assert result['total']==2
        result=await call_tool(actor,'ava_read',{'resource':'calls.recent_summaries','params':{'limit':2}})
        assert len(result['data']['calls'])==2
    asyncio.run(proof())
