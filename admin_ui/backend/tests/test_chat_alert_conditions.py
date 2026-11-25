"""Pure synthetic evidence; no provider, call, filesystem or delivery I/O."""
import pytest
from services.chat_alert_conditions import *

def run(cls,previous=None,**values):
    for now in range(0,61,10):
        result=evaluate(cls(known=True,observed_at=float(now),**values),now=float(now),previous=previous);previous=result.memory
    return result

def test_line_holds_and_unknown_never_resolves_or_invents_missed_calls():
    result=run(Line,subject='trunk:carrier',state='bad',source='reachability')
    assert result.condition.active is True and result.condition.duration_seconds==60
    assert result.condition.missed_calls is None
    unknown=evaluate(Line(known=True,observed_at=70.,subject='trunk:carrier',state='unknown',source='reachability'),now=70.,previous=result.memory)
    assert unknown.condition.active is None and unknown.memory.active
    previous=unknown.memory
    for now in range(80,141,10):
        result=evaluate(Line(known=True,observed_at=float(now),subject='trunk:carrier',state='good',source='reachability'),now=float(now),previous=previous);previous=result.memory
    assert result.condition.active is False

def test_offline_only_after_configured_online_and_reset_after_gap():
    assert run(Extension,subject='extension:100',state='bad',configured=True).condition.active is None
    first=evaluate(Extension(known=True,observed_at=0.,subject='extension:100',state='good',configured=True),now=0.)
    previous=first.memory
    for now in range(10,81,10):
        result=evaluate(Extension(known=True,observed_at=float(now),subject='extension:100',state='bad',configured=True),now=float(now),previous=previous);previous=result.memory
    assert result.condition.active is True
    assert run(Extension,subject='extension:100',state='bad',configured=False).condition.active is None
    gap=evaluate(Extension(known=True,observed_at=100.,subject='extension:100',state='bad',configured=True),now=100.,previous=first.memory)
    assert gap.condition.active is None

def calls(count):return tuple(Call(id='call:'+str(i),at=100.+i,stage='provider',outcome='failed',verified=True) for i in range(count))

def test_failures_distinct_same_stage_no_idle_recovery():
    event=Failures(known=True,observed_at=110.,subject='agent:desk',calls=calls(3))
    result=evaluate(event,now=110.)
    assert result.condition.active is True and result.condition.kind=='agent_failing'
    idle=event.model_copy(update={'observed_at':120.,'calls':()})
    assert evaluate(idle,now=120.,previous=result.memory).condition.active is None
    assert evaluate(event.model_copy(update={'calls':(calls(1)[0],)*3}),now=110.).condition.active is None
    assert evaluate(event.model_copy(update={'calls':tuple(c.model_copy(update={'stage':str(i)}) for i,c in enumerate(calls(3)))}),now=110.).condition.active is None
    success=Call(id='call:success',at=115.,stage='provider',outcome='succeeded',verified=True)
    assert evaluate(idle.model_copy(update={'calls':(success,)}),now=120.,previous=result.memory).condition.active is False

def test_transfer_definitive_outcome_only():
    for outcome,expected in [('requested',None),('unanswered',True),('answered',False)]:
        assert evaluate(Transfer(known=True,observed_at=10.,subject='transfer:x',outcome=outcome),now=10.).condition.active is expected

def test_wait_duration_needs_entry_and_continuity():
    event=Waiter(known=True,observed_at=100.,subject='call:x',reason='queue',start_at=None,coverage_since=90.)
    assert evaluate(event,now=100.).condition.active is None
    assert evaluate(event.model_copy(update={'start_at':0.}),now=100.).condition.duration_seconds is None
    result=evaluate(event.model_copy(update={'start_at':40.,'coverage_since':0.}),now=100.)
    assert result.condition.active is True and result.condition.duration_seconds==60
    assert evaluate(event.model_copy(update={'reason':'no_destination'}),now=100.).condition.duration_seconds is None

def test_callback_structured_source_only():
    event=Callback(known=True,observed_at=10.,subject='callback:x',source='agent_callback_note',completed=False)
    assert evaluate(event,now=10.).condition.active is True
    assert evaluate(event.model_copy(update={'completed':True}),now=10.).condition.active is False
    with pytest.raises(ValueError):Callback(known=True,observed_at=10.,subject='callback:x',source='transcript',completed=False)

def test_activity_baseline_and_distinct_repeat_evidence():
    event=Activity(known=True,observed_at=120.,subject='volume:hour',mode='volume',comparable=True,calls=calls(10),baseline=(3,)*7,period_start=0.)
    assert evaluate(event,now=120.).condition.active is True
    assert evaluate(event.model_copy(update={'baseline':()}),now=120.).condition.active is None
    assert evaluate(event.model_copy(update={'comparable':False}),now=120.).condition.active is None
    assert evaluate(event.model_copy(update={'calls':(calls(1)[0],)*10}),now=120.).condition.active is False
    assert evaluate(Activity(known=True,observed_at=120.,subject='party:opaque',mode='repeat',calls=tuple(c.model_copy(update={'party':'party:opaque'}) for c in calls(5)),period_start=0.),now=120.).condition.active is True

def test_daily_requires_all_evidence_and_no_open_alert():
    event=Daily(known=True,observed_at=10.,subject='daily:day',due=True,states=('good',),open_alerts=0)
    assert evaluate(event,now=10.).condition.active is True
    for change in ({'states':('unknown',)},{'open_alerts':1},{'states':()},{'due':False}):
        assert evaluate(event.model_copy(update=change),now=10.).condition.active is None

@pytest.mark.parametrize('kwargs',[{'line_hold':-1},{'line_hold':True},{'failure_count':0},{'repeat_count':0},{'baseline_samples':1},{'volume_ratio':float('inf')}])
def test_threshold_validation(kwargs):
    with pytest.raises(ValueError):Thresholds(**kwargs)

@pytest.mark.parametrize('subject',['','+15551234567','call:15551234567','private person','call:../x'])
def test_subject_required_and_never_raw_number(subject):
    with pytest.raises(ValueError):Transfer(known=True,observed_at=10.,subject=subject,outcome='unanswered')

def test_gap_and_cross_subject_memory():
    prior=run(Line,subject='trunk:a',state='bad',source='reachability')
    result=evaluate(Line(known=True,observed_at=100.,subject='trunk:a',state='bad',source='reachability'),now=100.,previous=prior.memory)
    assert result.condition.active is True and result.memory.active and result.condition.duration_seconds==0
    with pytest.raises(ValueError):evaluate(Line(known=True,observed_at=70.,subject='trunk:b',state='bad',source='reachability'),now=70.,previous=prior.memory)

def test_every_rule_gates_unknown_and_stale_evidence():
    signals=[Line(known=True,observed_at=10.,subject='trunk:a',state='bad',source='reachability'),
        Extension(known=True,observed_at=10.,subject='extension:a',configured=True,state='bad'),
        Failures(known=True,observed_at=10.,subject='agent:a',calls=()),
        Transfer(known=True,observed_at=10.,subject='transfer:a',outcome='unanswered'),
        Waiter(known=True,observed_at=10.,subject='call:a',reason='no_destination'),
        Callback(known=True,observed_at=10.,subject='callback:a',source='agent_callback_note',completed=False),
        Activity(known=True,observed_at=10.,subject='volume:a',mode='volume',calls=(),period_start=0.),
        Daily(known=True,observed_at=10.,subject='daily:a',states=('good',),due=True,open_alerts=0)]
    assert len(signals)==8
    for signal in signals:
        assert evaluate(signal.model_copy(update={'known':False}),now=10.).condition.active is None
        assert evaluate(signal,now=26.).condition.active is None
        assert evaluate(signal,now=9.).condition.active is None

def test_live_wait_never_resolves_without_end_evidence():
    event=Waiter(known=True,observed_at=100.,subject='call:x',reason='queue',start_at=0.,coverage_since=0.)
    opened=evaluate(event,now=100.)
    assert opened.condition.active is True
    shorter=event.model_copy(update={'observed_at':110.,'start_at':100.,'coverage_since':100.})
    assert evaluate(shorter,now=110.,previous=opened.memory).condition.active is None
    ended=shorter.model_copy(update={'reason':'ended'})
    assert evaluate(ended,now=110.,previous=opened.memory).condition.active is False

def test_explicit_missed_count_only_with_independent_source_and_no_prose_fields():
    evidence=Line(known=True,observed_at=10.,subject='trunk:a',state='bad',source='registration',missed_calls=7)
    assert evaluate(evidence,now=10.).condition.missed_calls is None
    assert evaluate(evidence.model_copy(update={'missed_source':'call_records'}),now=10.).condition.missed_calls==7
    with pytest.raises(ValueError):Callback(known=True,observed_at=10.,subject='callback:a',source='agent_callback_note',completed=False,transcript='private')

def test_repeat_caller_group_requires_matching_opaque_party_on_each_call():
    event=Activity(known=True,observed_at=120.,subject='party:opaque',mode='repeat',calls=calls(5),period_start=0.)
    assert evaluate(event,now=120.).condition.active is None

def test_failure_unverified_or_old_success_never_resolves():
    event=Failures(known=True,observed_at=110.,subject='agent:a',calls=calls(3))
    opened=evaluate(event,now=110.)
    for success in [Call(id='call:new',at=115.,stage='provider',outcome='succeeded'),Call(id='call:old',at=105.,stage='provider',outcome='succeeded',verified=True),Call(id='call:other',at=115.,stage='routing',outcome='succeeded',verified=True)]:
        assert evaluate(event.model_copy(update={'observed_at':120.,'calls':(success,)}),now=120.,previous=opened.memory).condition.active is None
