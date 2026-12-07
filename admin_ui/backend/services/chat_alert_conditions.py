"""Pure P2 evidence rules. No polling, persistence, notifications or call control.

None means unknown/not enough evidence; consumers must never resolve an episode
from it. Subjects are opaque resource keys, not numbers, names or transcripts.
Adapters must explicitly assert fresh complete evidence and verified sources.
"""
from dataclasses import dataclass,replace
import math
import re
from statistics import median
from typing import Annotated,Literal
from pydantic import BaseModel,ConfigDict,Field,field_validator

Seconds=Annotated[float,Field(ge=0,allow_inf_nan=False)]
Count=Annotated[int,Field(strict=True,ge=0,le=100000)]
Key=Annotated[str,Field(strict=True,min_length=1,max_length=128,pattern=r'^[A-Za-z][A-Za-z0-9_.:-]*$')]
State=Literal['good','bad','unknown']

class Strict(BaseModel):
    model_config=ConfigDict(extra='forbid',frozen=True,strict=True)

class Thresholds(Strict):
    line_hold:Annotated[int,Field(ge=1,le=3600)]=60
    offline_hold:Annotated[int,Field(ge=1,le=3600)]=60
    recovery_hold:Annotated[int,Field(ge=1,le=3600)]=60
    failure_count:Annotated[int,Field(ge=1,le=100)]=3
    failure_window:Annotated[int,Field(ge=30,le=3600)]=300
    wait_hold:Annotated[int,Field(ge=1,le=3600)]=60
    volume_min:Annotated[int,Field(ge=1,le=10000)]=10
    volume_ratio:Annotated[float,Field(ge=1,le=100,allow_inf_nan=False)]=3.
    baseline_samples:Annotated[int,Field(ge=3,le=30)]=7
    repeat_count:Annotated[int,Field(ge=1,le=1000)]=5
    repeat_window:Annotated[int,Field(ge=60,le=3600)]=600
    freshness:Annotated[int,Field(ge=1,le=60)]=15

class Evidence(Strict):
    subject:Key
    observed_at:Seconds
    known:bool
    @field_validator('subject')
    @classmethod
    def opaque(cls,value):
        if re.search(r'(?:\d[_.:-]*){7}',value):raise ValueError('Use an opaque subject key, never a telephone number')
        return value

class Line(Evidence):
    state:State
    source:Literal['reachability','registration']
    missed_calls:Count|None=None
    missed_source:Literal['call_records']|None=None

class Extension(Evidence):
    state:State
    configured:bool

class Call(Strict):
    id:Key
    at:Seconds
    stage:Annotated[str,Field(min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_.-]+$')]
    outcome:Literal['failed','succeeded','unknown']
    verified:bool=False
    party:Key|None=None
    _opaque=field_validator('id')(Evidence.opaque.__func__)
    @field_validator('party')
    @classmethod
    def opaque_party(cls,value):
        return Evidence.opaque(value) if value is not None else None

class Failures(Evidence):
    calls:Annotated[tuple[Call,...],Field(max_length=500)]

class Transfer(Evidence):
    completed:bool=False
    outcome:Literal['requested','unanswered','answered','unknown']

class Waiter(Evidence):
    reason:Literal['queue','ringing','awaiting_acceptance','awaiting_handoff','no_destination','no_destination_configured','destination_offline','destination_busy','ended']
    start_at:Seconds|None=None
    coverage_since:Seconds|None=None

class Callback(Evidence):
    source:Literal['agent_callback_note']
    completed:bool

class Activity(Evidence):
    mode:Literal['volume','repeat']
    calls:Annotated[tuple[Call,...],Field(max_length=10000)]
    baseline:Annotated[tuple[Count,...],Field(max_length=30)]=()
    comparable:bool=False
    counts_complete:bool=True
    basis:Literal['call_start','save_receipt']='call_start'
    saved_count:Count|None=None
    period_start:Seconds

class Daily(Evidence):
    due:bool
    states:Annotated[tuple[State,...],Field(max_length=1000)]
    open_alerts:Count|None

@dataclass(frozen=True)
class Memory:
    kind:str=''
    subject:str=''
    active:bool=False
    active_since:float|None=None
    pending:bool|None=None
    pending_since:float|None=None
    last_sample:float|None=None
    was_online:bool=False
    stage:str|None=None
    failure_after:float|None=None
    recovered_at:float|None=None
    unknown_since:float|None=None
    bad_since:float|None=None
    evidence_source:str=''

@dataclass(frozen=True)
class Condition:
    kind:str
    subject:str
    active:bool|None
    source:str
    duration_seconds:float|None=None
    missed_calls:int|None=None

@dataclass(frozen=True)
class Evaluation:
    condition:Condition
    memory:Memory

_KINDS={Line:'phone_line_down',Extension:'extension_offline',Failures:'agent_failing',Transfer:'unanswered_transfer',Waiter:'caller_waiting',Callback:'callback_requested',Activity:'unusual_activity',Daily:'daily_all_is_well'}
_SOURCES={Extension:'configured transfer endpoint reachability',Failures:'distinct call records with verified stage',Transfer:'definitive structured transfer outcome',Waiter:'continuously observed queue/ringing or structured no-destination outcome',Activity:'verified distinct ordinary call records in a defined interval',Daily:'complete fresh health evidence and active-alert count'}

def _held(memory,desired,stamp,hold):
    if desired==memory.active:
        return desired,replace(memory,pending=None,pending_since=None)
    if memory.pending is not desired:
        memory=replace(memory,pending=desired,pending_since=stamp)
    if stamp-memory.pending_since<hold:return None,memory
    return desired,replace(memory,active=desired,active_since=stamp if desired else None,pending=None,pending_since=None)

def evaluate(evidence,*,now,previous=None,thresholds=None):
    """Return a condition and next immutable memory for one kind+opaque subject.

    A caller owns durable memory and M3 episode deduplication. These rules neither
    send events nor resolve missing subjects. `known` must mean complete evidence
    for this exact rule, not just a connected ARI socket. Daily scheduling and
    comparable-hour/time-zone selection belong to the future trusted adapter.
    """
    if type(evidence) not in _KINDS:raise ValueError('Unsupported typed evidence')
    if type(now) not in (int,float) or not math.isfinite(now) or now<0:raise ValueError('Invalid clock')
    settings=thresholds or Thresholds();kind=_KINDS[type(evidence)]
    memory=previous or Memory(kind=kind,subject=evidence.subject)
    if memory.kind!=kind or memory.subject!=evidence.subject:raise ValueError('Memory belongs to another subject or rule')
    source=getattr(evidence,'source',_SOURCES.get(type(evidence),'structured evidence'))
    def finish(condition=None,duration=None,missed=None):
        return Evaluation(Condition(kind,evidence.subject,condition,source,duration,missed),memory)
    stamp=evidence.observed_at
    freshness = settings.freshness
    registration = isinstance(evidence, Line) and evidence.source == "registration"
    if registration:
        from services.pbx_registration_monitor import MAX_AGE
        freshness = MAX_AGE
    stale=not evidence.known or not now-freshness<=stamp<=now or memory.last_sample is not None and stamp<memory.last_sample
    gap=memory.last_sample is not None and (stamp-memory.last_sample>freshness or memory.evidence_source!=source)
    if stale:
        memory=replace(memory,pending=None,pending_since=None,was_online=False,bad_since=None,unknown_since=memory.unknown_since if memory.unknown_since is not None else now)
        return finish()
    if gap:memory=replace(memory,pending=None,pending_since=None,was_online=False,bad_since=None)
    memory=replace(memory,last_sample=stamp,unknown_since=None,evidence_source=source)
    if isinstance(evidence,(Line,Extension)):
        if evidence.state=='unknown':
            memory=replace(memory,pending=None,pending_since=None,was_online=False,bad_since=None,unknown_since=now)
            return finish()
        missed=evidence.missed_calls if isinstance(evidence,Line) and evidence.missed_source=='call_records' else None
        if isinstance(evidence, Extension) and not evidence.configured:
            return finish()
        # A stopped or never-registered entry is not proof that a working line went down.
        if isinstance(evidence, Extension) or registration:
            if evidence.state=='good':memory=replace(memory,was_online=True)
            if evidence.state=='bad' and not memory.was_online:return finish(missed=missed)
        desired=evidence.state=='bad'
        if desired and (memory.bad_since is None or memory.pending is False):
            memory = replace(memory, bad_since=stamp)
        hold=settings.recovery_hold if not desired else settings.line_hold if isinstance(evidence,Line) else settings.offline_hold
        # Keep the last continuously observed down interval through the recovery
        # hold. It ends at the first good sample, even when notification is later.
        duration = None
        if memory.bad_since is not None:
            if desired:
                duration = stamp - memory.bad_since
            elif memory.active:
                end = memory.pending_since if memory.pending is False else stamp
                if end is not None:
                    duration = end - memory.bad_since
        condition,memory=_held(memory,desired,stamp,hold)
        if not desired and not memory.active:
            memory = replace(memory, bad_since=None)
        return finish(condition,duration,missed)
    if isinstance(evidence,Failures):
        rows={}
        for call in evidence.calls:
            if not call.verified or not now-settings.failure_window<=call.at<=stamp:continue
            key=(call.id,call.stage);old=rows.get(key)
            if old is None or call.at>old.at:rows[key]=call
            elif call.at==old.at and call.outcome!=old.outcome:
                rows[key]=call.model_copy(update={'outcome':'unknown'})
        stage=memory.stage
        failed_at=max([memory.failure_after or 0]+[call.at for call in rows.values() if call.stage==stage and call.outcome=='failed'])
        positive=max([0]+[call.at for call in rows.values() if call.outcome=='succeeded' and call.stage==stage])
        if memory.active and stage and positive>max(memory.active_since,failed_at):
            memory=replace(memory,active=False,active_since=None,stage=None,failure_after=None,recovered_at=positive)
            return finish(False)
        stages={call.stage for call in rows.values() if call.outcome=='failed'}
        failed=None
        for stage in sorted(stages):
            failures=[call for call in rows.values() if call.outcome=='failed' and call.stage==stage and call.at>(memory.recovered_at or 0)]
            positives=[call.at for call in rows.values() if call.outcome=='succeeded' and call.stage==stage]
            if len(failures)>=settings.failure_count and max(call.at for call in failures)>=max(positives,default=0):
                failed=stage;break
        if failed:
            memory=replace(memory,active=True,active_since=memory.active_since if memory.active else stamp,stage=failed,
                failure_after=max(call.at for call in rows.values() if call.stage==failed and call.outcome=='failed'))
            return finish(True)
        return finish()
    if isinstance(evidence,Transfer):
        desired=False if evidence.completed else True if evidence.outcome=='unanswered' else None
    elif isinstance(evidence,Waiter):
        if evidence.reason=='ended':desired=False
        elif evidence.reason in {'no_destination','no_destination_configured','destination_offline','destination_busy'}:desired=True
        elif evidence.start_at is None or evidence.coverage_since is None or not evidence.coverage_since<=evidence.start_at<=stamp:return finish()
        else:
            duration=stamp-evidence.start_at
            if duration<settings.wait_hold:return finish(None,duration)
            desired=True
            condition,memory=_held(memory,desired,stamp,0)
            return finish(condition,duration)
    elif isinstance(evidence,Callback):desired=not evidence.completed
    elif isinstance(evidence,Activity):
        if evidence.period_start>stamp:return finish()
        start=max(evidence.period_start,stamp-settings.repeat_window) if evidence.mode=='repeat' else evidence.period_start
        if evidence.mode=='repeat' and (evidence.basis!='call_start' or not evidence.subject.startswith('party:') or any(call.party!=evidence.subject for call in evidence.calls)):return finish()
        rows={call.id for call in evidence.calls if start<=call.at<=stamp}
        if evidence.mode=='repeat':
            desired=len(rows)>=settings.repeat_count
            if not desired and not evidence.counts_complete:return finish()
        elif not evidence.counts_complete or not evidence.comparable or len(evidence.baseline)<settings.baseline_samples:return finish()
        else:
            count=evidence.saved_count if evidence.basis=='save_receipt' else len(rows)
            if count is None:return finish()
            desired=count>=settings.volume_min and count>=settings.volume_ratio*median(evidence.baseline)
    else:
        # A scheduling decision or an observation gap is not an all-clear and
        # cannot resolve unrelated alerts. Sender implements once-per-local-day.
        if not evidence.due or not evidence.states or any(state!='good' for state in evidence.states) or evidence.open_alerts!=0:return finish()
        desired=True
    if desired is None:return finish()
    condition,memory=_held(memory,desired,stamp,0)
    return finish(condition)
