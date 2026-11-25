"""Bounded read-only projections of P1. Never query Asterisk or infer registration."""
import asyncio
import re
from typing import Annotated,Literal
from pydantic import BaseModel,ConfigDict,Field,field_validator
from assistant.registry import tool
from services.pbx_state import PBXStateClient

NAMES=frozenset({'pbx_trunk_status','pbx_extension_status','pbx_live_calls','pbx_diagnose'})
SOURCE='Cached signed AI engine ARI observation.'
LIMITS='Endpoint roles are not classified by this source. Endpoint reachability is not registration or proof that calls can arrive. Trunk registration is unknown. Only engine-observed queue waits are available; other PBX queues and ring groups may be invisible.'
DIAGNOSIS='The underlying cause is not established by this observation.'
_client=PBXStateClient()
_lock=asyncio.Lock()
Health=Literal['healthy','not_healthy','unknown']
Identifier=Annotated[str,Field(strict=True,min_length=1,max_length=64,pattern=r'^[A-Za-z0-9_][A-Za-z0-9_.-]*$')]

class NoArgs(BaseModel):
    model_config=ConfigDict(extra='forbid')

class Selection(NoArgs):
    resource:Identifier|None=None
    @field_validator('resource')
    @classmethod
    def safe(cls,value):
        if value is not None and _identifier(value) is None:raise ValueError('Use a public endpoint identifier')
        return value

class DiagnoseArgs(NoArgs):
    subject:Annotated[str,Field(strict=True,max_length=80,pattern=r'^(pbx|(?:extension|trunk):[A-Za-z0-9_][A-Za-z0-9_.-]{0,63})$')]
    @field_validator('subject')
    @classmethod
    def safe(cls,value):
        if ':' in value and _identifier(value.split(':',1)[1]) is None:raise ValueError('Use a public endpoint identifier')
        return value

class Endpoint(BaseModel):
    technology:str
    resource:str
    state:Literal['online','offline','unknown']
    since:float

class Wait(BaseModel):
    state:Literal['known','unknown']
    wait_seconds:float|None

class Result(BaseModel):
    state:Health
    source:str=SOURCE
    limitations:str=LIMITS
    observed_at:float|None=None
    unknown_since:float|None=None
    endpoints:list[Endpoint]=Field(default_factory=list,max_length=50)
    omitted:int=0
    registration:Literal['unknown']='unknown'
    live_channels:int|None=None
    queued_callers:int|None=None
    waits:list[Wait]=Field(default_factory=list,max_length=50)
    cause:str=DIAGNOSIS


def _identifier(value):
    from services.credential_spans import credential_spans
    from services.viewer_projection import routing_id
    if not isinstance(value,str) or re.search(r'(?:\d[_.-]*){7}',value) or credential_spans(value,template=True):return None
    # Numeric extension labels are public selectors, not telephone identities.
    if re.fullmatch(r'\d{1,6}',value):return value
    return routing_id(value,None)

async def _read():
    async with asyncio.timeout(4):
        async with _lock:return await _client.read()


def _state(snapshot,endpoints=None):
    if snapshot.coverage.state!='known':return 'unknown'
    rows=snapshot.endpoints if endpoints is None else endpoints
    if any(e.state=='offline' for e in rows):return 'not_healthy'
    if not rows or any(e.state=='unknown' for e in rows):return 'unknown'
    return 'healthy'


def _base(snapshot,state):
    return {'state':state,'observed_at':snapshot.observed_at,'unknown_since':snapshot.coverage.since if snapshot.coverage.state=='unknown' else None}

async def health_word(name,args):
    # Audience projection occurs before any detail is returned to dispatcher/model.
    snapshot=await _read()
    if name=='pbx_trunk_status' or name=='pbx_diagnose' and args.subject.startswith('trunk:'):state='unknown'
    elif name=='pbx_live_calls':state='healthy' if snapshot.coverage.state=='known' else 'unknown'
    else:
        resource=getattr(args,'resource',None) or (args.subject.split(':',1)[1] if name=='pbx_diagnose' and ':' in args.subject else None)
        state=_state(snapshot,[e for e in snapshot.endpoints if e.resource==resource] if resource else None)
    return {'state':state}

async def _endpoints(args,trunk=False):
    snapshot=await _read()
    rows=[e for e in snapshot.endpoints if args.resource is None or e.resource==args.resource]
    safe=[e for e in rows if _identifier(e.resource) and _identifier(e.technology)]
    return {**_base(snapshot,'unknown' if trunk else _state(snapshot,rows)),
        'endpoints':[e.model_dump() for e in safe[:50]],'omitted':len(rows)-min(50,len(safe))}

@tool('pbx_trunk_status',capability='config.read',args=Selection,returns=Result,
      summary='Read observed endpoint reachability only; trunk registration remains unknown.')
async def trunk_status(principal,args):return await _endpoints(args,True)

@tool('pbx_extension_status',capability='config.read',args=Selection,returns=Result,
      summary='Read bounded observed endpoint reachability, optionally for one public extension identifier.')
async def extension_status(principal,args):return await _endpoints(args)

@tool('pbx_live_calls',capability='calls.read',args=NoArgs,returns=Result,
      summary='Read observed live-channel and queue counts and waits, without caller or channel identity.')
async def live_calls(principal,args):
    snapshot=await _read()
    known=snapshot.coverage.state=='known'
    return {**_base(snapshot,'healthy' if known else 'unknown'),'live_channels':snapshot.live_channels if known else None,
        'queued_callers':snapshot.queued_callers if known else None,
        'waits':[{'state':q.state,'wait_seconds':q.wait_seconds if known else None} for q in snapshot.queues[:50]],'omitted':max(0,len(snapshot.queues)-50)}

@tool('pbx_diagnose',capability='config.read',args=DiagnoseArgs,returns=Result,
      summary='Explain the limited observed state of pbx, extension:<identifier> or trunk:<identifier>; no CLI or add-on query.')
async def diagnose(principal,args):
    snapshot=await _read()
    rows=[e for e in snapshot.endpoints if e.resource==args.subject.split(':',1)[1]] if ':' in args.subject else snapshot.endpoints
    state='unknown' if args.subject.startswith('trunk:') else _state(snapshot,rows)
    cause=('AVA observed an offline endpoint. '+DIAGNOSIS if state=='not_healthy' else DIAGNOSIS)
    return {**_base(snapshot,state),'cause':cause,'limitations':LIMITS+' A fuller diagnosis needs the FreePBX add-on; it was not queried.'}
