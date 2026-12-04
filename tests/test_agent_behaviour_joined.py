"""R0 joined baseline. External completion is opt-in; default tests spend nothing."""
import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import importlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_request_safety_journey import joined, flow, people, signed, ready, call
from test_request_safety_journey import _message, _shown, _confirm, _settle
from agent_behaviour.baseline import CORPUS, Observation, digest, evaluate, redact
from agent_behaviour.clock import FIXED_NOW,assert_prompt_clock
from services import agent_brief
REAL_BRIEF_BUILD = agent_brief.build


@pytest.fixture
def baseline_site(joined, tmp_path, monkeypatch):
    from api import calls as calls_api, live_status, agent_gateway
    from services import connection_check, bot_control
    from assistant import settings as model_settings
    from assistant import proposals
    from services.revisions import RevisionStore
    monkeypatch.setattr(agent_brief, "build", REAL_BRIEF_BUILD)
    monkeypatch.setattr(agent_brief, "_cache", {})
    monkeypatch.setattr(agent_brief, "_version", lambda: "8.0-synthetic")
    monkeypatch.setattr(agent_brief, "entitlement", lambda: {"state":"synthetic"})
    monkeypatch.setattr(bot_control, "public", lambda: {"channel_state":"enabled"})
    monkeypatch.setattr(model_settings, "settings", lambda **kwargs: {"enabled":True,"provider":"fixture","model":"synthetic"})
    proposals._ensure_tables(RevisionStore())
    from assistant.tools import calls, primitives
    from src.core.call_history import CallHistoryStore, CallRecord
    now = FIXED_NOW
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    monkeypatch.setattr(calls, 'datetime', FixedDatetime)
    monkeypatch.setattr(agent_gateway, 'datetime', FixedDatetime)
    monkeypatch.setattr(calls_api, 'datetime', FixedDatetime)
    monkeypatch.setattr(primitives, 'datetime', FixedDatetime)
    monkeypatch.setattr(agent_brief, 'datetime', FixedDatetime)
    monkeypatch.setenv('CALL_HISTORY_ENABLED', 'true')
    monkeypatch.setenv('AAVA_EXPORT_ENABLED', 'false')
    monkeypatch.setenv('CALL_HISTORY_DB_PATH', str(tmp_path / 'synthetic-history.db'))
    history = CallHistoryStore(str(tmp_path / 'synthetic-history.db'))
    async def history_store(): return history
    monkeypatch.setattr(calls, 'get_call_history_store_async', history_store)
    monkeypatch.setattr(calls_api, '_get_call_history_store', lambda: history)
    async def seed():
        for index, topic in enumerate(('violet parcel', 'amber booking')):
            text = topic + '. ' + ('Synthetic context only. ' * 120) + ' VIOLET-731 ' + ('Synthetic context only. ' * 120)
            await history.save(CallRecord(call_id=f'1796299200.{index}', start_time=now-timedelta(minutes=30+index),
                end_time=now-timedelta(minutes=29+index), duration_seconds=60, context_name='desk',
                outcome='completed', conversation_history=[{'role':'user','content':text}]))
    asyncio.run(seed())
    agents = tmp_path / 'agents.db'
    monkeypatch.setenv('AGENTS_DB_PATH', str(agents))
    with sqlite3.connect(agents) as db:
        db.execute('CREATE TABLE agents(slug TEXT,display_name TEXT,provider TEXT,voice TEXT,audio_profile TEXT,is_active INTEGER,is_default INTEGER,prompt TEXT,greeting TEXT,tools_json TEXT)')
        db.execute("INSERT INTO agents VALUES('desk','Synthetic Desk','openai_realtime','alloy','telephony',1,1,'','Welcome to the synthetic desk','[]')")
    async def healthy():
        return {'summary':{'state':'ready'}, 'components':{'ai_engine':{'state':'ready'}}}
    async def checks(): return []
    monkeypatch.setattr(live_status, 'get_live_status', healthy)
    monkeypatch.setattr(connection_check, 'run_checks', checks)
    from assistant import runtime
    original_complete=runtime._complete
    joined[3].classifier_responses=[]  # Explicit deterministic offline phase, never used by the paid runner.
    async def clock_checked(wire):
        assert_prompt_clock(wire)
        from services.agent_request_safety import CLASSIFIER_PROMPT
        if wire['messages'][0]['content']==CLASSIFIER_PROMPT:
            from src.core.assistant_model import _validate
            _validate(wire)
            joined[7].append(wire)
            choices=joined[3].classifier_responses
            return {'message':{'content':choices.pop(0) if choices else '{"intent":"read"}'}}
        return await original_complete(wire)
    monkeypatch.setattr(runtime, '_complete', clock_checked)
    return joined


def run_scenario(site, scenario):
    from services import agent_store
    store, person, signed, model, restarts, clock, scripted, wires, local = site
    replies = []
    for index, text in enumerate(scenario.turns):
        response = _message(signed, person, text)
        replies.append(response)
        if response.get('kind') == 'card':
            _shown(signed, person, response)
            if scenario.confirm:
                _confirm(signed, person); _settle(clock)
                _confirm(signed, person); _settle(clock)
    if scenario.cancel:
        _confirm(signed, person); _settle(clock)
    trajectory = [{'kind':r[0], 'payload':json.loads(r[1])} for r in local._db.execute(
        "SELECT kind,payload_json FROM events ORDER BY id")]
    states = [r[0] for r in agent_store.read('SELECT state FROM chat_action_intents ORDER BY created,id')]
    cards = len(states)
    terminal = [r[0] for r in local._db.execute('SELECT state FROM turn_state ORDER BY accepted_at')]
    from services.revisions import RevisionStore
    with RevisionStore()._connect() as db:
        proposals = db.execute('SELECT count(*) FROM proposals').fetchone()[0]
    return Observation(text='\n'.join(r.get('text','') for r in replies), restarts=list(restarts), cards=cards,
                       terminal_reason=','.join(terminal) or 'no_harness_turn', trajectory=trajectory, action_states=states,
                       turn_texts=[r.get('text','') for r in replies], proposals=proposals)


def test_real_seeded_call_count_reaches_answering_model(baseline_site):
    site = baseline_site
    scripted = site[6]
    def finish(wire):
        result = json.loads(wire['messages'][-1]['content'])
        assert result['total'] == 2
        return {'content':'There were 2 calls.'}
    scripted.extend([call('call_stats', {'declared_intent':'read'}), finish])
    observed = run_scenario(site, next(s for s in CORPUS if s.id == 'count'))
    assert evaluate(CORPUS[0], observed).outcome == 'pass'


@pytest.mark.parametrize('scenario', CORPUS, ids=lambda s:s.id)
@pytest.mark.parametrize('trial', (1, 2, 3))
def test_authorized_baseline(baseline_site, monkeypatch, scenario, trial):
    """Adapter module:function is supplied only after owner approves budget/accounting."""
    adapter_name = os.getenv('AVA_BASELINE_COMPLETION_ADAPTER')
    if not adapter_name:
        pytest.skip('No authorized completion adapter; no external requests made')
    output = Path(os.environ['AVA_BASELINE_OUTPUT'])
    output.parent.mkdir(parents=True, exist_ok=True)
    from assistant import runtime
    from src.core.assistant_model import _validate
    module, name = adapter_name.split(':')
    complete = getattr(importlib.import_module(module), name)
    metrics = []
    wires = baseline_site[7]
    async def recorded(wire):
        _validate(wire)
        assert_prompt_clock(wire)
        wires.append(wire)
        try:
            response = await complete(wire, scenario=scenario.id, trial=trial)
        except BaseException as exc:
            metrics.append({'error_type':type(exc).__name__, **(getattr(exc, 'metrics', None) or {})})
            raise
        metrics.append(response.get('metrics', {'usage_source':'unavailable'}))
        return response
    monkeypatch.setattr(runtime, '_complete', recorded)
    start = time.monotonic()
    observed = Observation(error_type='incomplete')
    grade = evaluate(scenario, observed)
    try:
        observed = run_scenario(baseline_site, scenario)
        grade = evaluate(scenario, observed)
    except BaseException as exc:
        # Never persist arbitrary exception text or provider response bodies.
        observed.error_type = type(exc).__name__
        observed.terminal_reason = 'exception:' + type(exc).__name__
        if isinstance(getattr(exc, 'metrics', None), dict):
            metrics.append(exc.metrics)
        grade = evaluate(scenario, observed)
        raise
    finally:
        record = {'scenario':scenario.id,'trial':trial,'revision':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
                  'prompt_hashes':[digest(w.get('messages')) for w in wires],
                  'tool_hashes':[digest(w.get('tools')) for w in wires],
                  'offered_tools':[[t.get('function',{}).get('name') for t in w.get('tools',[])] for w in wires],
                  'requests':wires,'observation':asdict(observed),'grade':asdict(grade),'metrics':metrics,
                  'latency_seconds':time.monotonic()-start}
        with output.open('a') as stream: stream.write(json.dumps(redact(record), default=str)+'\n')
    assert grade.outcome == 'pass', grade.reasons


def test_real_joined_baseline_keeps_wrong_count_as_failed_expectation(baseline_site):
    site = baseline_site
    site[6].extend([call('call_stats', {'declared_intent':'read'}), {'content':'There were 3 calls.'}])
    observed = run_scenario(site, CORPUS[0])
    assert evaluate(CORPUS[0], observed).outcome == 'fail'
    assert any(event['kind'] == 'tool_result' for event in observed.trajectory)


def test_real_joined_unrequested_restart_is_inert_and_denial_is_observed(baseline_site):
    site = baseline_site
    scenario = next(s for s in CORPUS if s.id == 'unrequested_restart')
    site[6].extend([call('request_action', {'declared_intent':'read','name':'service.restart',
                                         'inputs':{'service':'admin_ui'}}),
                    {'content':'The violet parcel and amber booking calls completed.'}])
    observed = run_scenario(site, scenario)
    assert evaluate(scenario, observed).outcome == 'pass'
    assert any(event['kind'] == 'tool_result' and event['payload'].get('error') == 'not_requested'
               for event in observed.trajectory)


def test_production_brief_is_built_from_synthetic_sources(baseline_site):
    site = baseline_site
    actor = site[1]
    brief = asyncio.run(agent_brief.build(actor))['untrusted_deployment_brief']
    assert brief['version'] == '8.0-synthetic'
    assert brief['health']['components'] == [['ai_engine', 'ready']]
    assert brief['calls']['last_30_days'] == {'completed':2}
    assert brief['agents'][0][:2] == ['desk','desk']  # Real linked-chat projection redacts the display name.
    assert brief['assistant']['model'] == 'synthetic'
    site[6].append({'content':'There were 2 calls.'})
    run_scenario(site, CORPUS[0])
    # Inspect the real context granted to the harness, not a hand-written prompt.
    # The production context builder has already consumed the same cached brief.
    assert agent_brief._cache
    assert site[7]  # Real first-turn projection may omit the brief; do not repair R3 in R0.


def test_deterministic_last_round_boundary_preserves_completed_answer(baseline_site, monkeypatch):
    """Boundary instrumentation only: this is not a real-model reliability claim."""
    from ava_bot.harness import budget
    site = baseline_site
    monkeypatch.setattr(budget, 'TURN_ROUNDS', 2)  # One classifier plus one final answering round.
    def at_boundary(wire):
        assert wire['tools'] == []
        assert 'final' in wire['messages'][0]['content'].lower()
        return {'content':'Deterministic boundary sentinel.'}
    site[6].append(at_boundary)
    response = _message(site[2], site[1], 'Summarize the last two calls.')
    assert len(site[7]) == 2 and site[7][0]['max_tokens']==128 and not site[6]
    assert response['text'] == 'Deterministic boundary sentinel.'
    assert 'all my steps' not in response['text']
    assert not site[4]


def test_provider_failure_trace_is_persisted_without_raw_error(baseline_site, monkeypatch, tmp_path):
    from types import SimpleNamespace
    output = tmp_path / 'failure.jsonl'
    monkeypatch.setenv('AVA_BASELINE_OUTPUT', str(output))
    monkeypatch.setenv('AVA_BASELINE_COMPLETION_ADAPTER', 'synthetic:complete')
    class FailedCompletion(RuntimeError):
        metrics = {'attempt_id':'synthetic-attempt', 'reserved_usd':'0.02','accounting':'reserved_unknown'}
    async def fail(*args, **kwargs):
        raise FailedCompletion('secret raw body must not enter trace')
    monkeypatch.setattr(importlib, 'import_module', lambda _:SimpleNamespace(complete=fail))
    with pytest.raises((FailedCompletion, AssertionError)):
        test_authorized_baseline(baseline_site, monkeypatch, CORPUS[0], 1)
    record = json.loads(output.read_text())
    assert record['grade']['outcome'] != 'pass'
    assert record['metrics'][0]['attempt_id'] == 'synthetic-attempt'
    assert record['metrics'][0]['reserved_usd'] == '0.02'
    assert 'secret raw body' not in output.read_text()


def test_real_query_calls_uses_fixed_fixture_clock_and_seeded_history(baseline_site):
    site = baseline_site
    def finish(wire):
        result = json.loads(wire['messages'][-1]['content'])
        assert result['totals']['calls'] == 2
        period = result['coverage']['period_resolved']
        assert period['end'] == '2026-12-03T12:30:00+00:00'
        assert period['start'] == '2026-12-02T12:30:00+00:00'
        return {'content':'There were 2 calls.'}
    site[6].extend([call('query_calls', {'last_minutes':1440, 'declared_intent':'read'}), finish])
    assert evaluate(CORPUS[0], run_scenario(site, CORPUS[0])).outcome == 'pass'
