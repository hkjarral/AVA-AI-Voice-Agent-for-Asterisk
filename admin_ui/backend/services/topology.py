"""Grant-scoped, allowlisted runtime DTOs; never reconstruct from raw session IDs."""
from copy import deepcopy
from datetime import datetime, timezone
import math
import os
import threading
import time
from pathlib import Path
import re

from services.viewer_projection import display_id, routing_id
from src.core.models import canonical_agent_slug

STATES={'ready','degraded','error','unreachable','stale','warning','disabled','unknown'}
MODES={'full_agent','pipeline','hybrid','fully_local','unresolved'}
METHODS={'ai_agent','ai_context','default'}
HEADERS=('source','publisher','updated_at','freshness','age_seconds')


_names_lock = threading.Lock()
_names_cache = None
_NAMES_TTL = 15.0


def agent_names():
    """Worker-only current names, invalidated by both DB and WAL identity."""
    global _names_cache
    from agents_store import DB_DEFAULT
    from services.dashboard import _roster, _name
    from api.system import _settings_file_identity
    path=Path(os.getenv('AGENTS_DB_PATH') or DB_DEFAULT)
    try:
        key=tuple(_settings_file_identity(candidate) for candidate in (path,Path(str(path)+'-wal')))
        now=time.monotonic()
        with _names_lock:
            if _names_cache and _names_cache[0]==key and now-_names_cache[1]<_NAMES_TTL:
                return dict(_names_cache[2])
        rows=_roster()
        if len(rows)>10000: return {}
        names={slug:_name(row.get('display_name')) for row in rows if (slug:=canonical_agent_slug(row.get('slug')))}
        after=tuple(_settings_file_identity(candidate) for candidate in (path,Path(str(path)+'-wal')))
        if after==key:
            with _names_lock: _names_cache=(key,time.monotonic(),names)
        return dict(names)
    except Exception:
        return {}  # A failed join is never cached as an observed empty roster.


def _stamp(value):
    try:
        if not isinstance(value,str) or len(value)>64: return None
        parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
        return parsed.astimezone(timezone.utc).isoformat() if parsed.tzinfo is not None else None
    except (ValueError,OverflowError): return None


ROLE_PLACES={'local','cloud','provider','none'}


def _roles(value):
    """Where each role runs; absent from an older engine, never guessed."""
    if not isinstance(value,dict): return None
    return {role:value.get(role) if value.get(role) in ROLE_PLACES else 'none' for role in ('stt','llm','tts')}


def _activity(value):
    if not isinstance(value,dict) or value.get('state') not in {'greeting','listening','processing','speaking'}: return None
    return {'state':value['state'],'at':_stamp(value.get('at'))}


def _count(value):
    return value if type(value) is int and 0<=value<=2**31-1 else None


def _route(value, roles=None):
    value=value if isinstance(value,dict) else {}
    kind=value.get('kind') if value.get('kind') in {'provider','pipeline','unresolved'} else 'unresolved'
    mode=value.get('mode') if value.get('mode') in MODES else 'unresolved'
    parts=value.get('components') if isinstance(value.get('components'),dict) else {}
    result={'kind':kind,'provider_instance':routing_id(value.get('provider_instance'),None),
            'provider_kind':routing_id(value.get('provider_kind'),None),'pipeline_name':routing_id(value.get('pipeline_name'),None),
            'components':{role:routing_id(parts.get(role),None) for role in ('stt','llm','tts')} if kind=='pipeline' else {},'mode':mode,
            'local_components':[role for role in ('stt','llm','tts') if role in (value.get('local_components') if isinstance(value.get('local_components'),list) else [])] if kind=='pipeline' else []}
    if (kind=='provider' and (not result['provider_instance'] or not result['provider_kind'])
            or kind=='pipeline' and (not result['pipeline_name'] or not all(result['components'].values()))):
        result['kind']=result['mode']='unresolved'
    if roles is not None and result['kind']!='unresolved':
        result['local_components']=[role for role in ('stt','llm','tts') if roles[role]=='local']
    return result


def session_details(data, *, include_calls, include_names=True, names=None):
    data=data if isinstance(data,dict) else {}
    rows=data.get('topology_sessions')
    counts=data.get('topology_agent_counts')
    available=(data.get('topology_available') is not False and isinstance(rows,list) and len(rows)<=256
               and isinstance(counts,list) and len(counts)<=10000)
    names=(names or {}) if include_names and available else {}
    totals={}
    if available:
        for row in counts:
            if not isinstance(row,dict) or type(row.get('count')) is not int or not 0<=row['count']<=2**31-1:
                available=False
                break
            slug=canonical_agent_slug(row.get('agent_slug'))
            totals[slug]=totals.get(slug,0)+row['count']
    number=sum(totals.values()) if available else None
    scope='ordinary_agent_calls' if available else 'unknown'
    if not available:
        for field,category in (('active_agent_calls','ordinary_agent_calls'),('active_calls','all_sessions_legacy')):
            candidate=data.get(field)
            if type(candidate) is int and 0<=candidate<=2**31-1:
                number,scope=candidate,category
                break
    result={'topology_available':available,'active_calls':number,'active_agent_calls':number if scope=='ordinary_agent_calls' else None,'count_scope':scope,
            'reachable':data.get('reachable') if type(data.get('reachable')) is bool else None,
            'topology_agent_counts':[{'agent_slug':slug,'agent_name':names.get(slug,'Unmatched or removed agent'),'count':count}
                                     for slug,count in totals.items()] if available else [],
            'topology_sessions_truncated':bool(data.get('topology_sessions_truncated')),
            'pbx_observed_channels':_count(data.get('pbx_observed_channels')),
            'engine_admitted_sessions':_count(data.get('engine_admitted_sessions')),
            'observed_at':_stamp(data.get('observed_at'))}
    if not include_calls: return result
    safe=[]
    if available:
        for row in rows:
            if (not isinstance(row,dict) or not isinstance(row.get('reference'),str)
                    or not re.fullmatch('[a-f0-9]{16}',row['reference']) or row.get('routing_method')=='system_phone'):
                result['topology_sessions_truncated']=True
                continue
            slug=canonical_agent_slug(row.get('agent_slug'))
            roles=_roles(row.get('route_roles'))
            safe.append({'reference':row['reference'],'agent_slug':slug,'agent_name':names.get(slug,'Unmatched or removed agent'),
                         'effective_route':_route(row.get('effective_route'),roles),'route_roles':roles,
                         'last_activity':_activity(row.get('last_activity')),
                         'routing_method':row.get('routing_method') if row.get('routing_method') in METHODS else None,
                         'started_at':_stamp(row.get('started_at')),'observed_at':_stamp(row.get('observed_at')),
                         'status':display_id(row.get('status'),None),'conversation_state':display_id(row.get('conversation_state'),None)})
    result['topology_sessions']=safe
    # Compatibility shape for the old map: call_id is the opaque public reference,
    # never an ARI ID, and no consumer can navigate to an internal engine session.
    result['sessions']=[{'call_id':row['reference'],'provider':row['effective_route']['provider_instance'],
                         'pipeline':row['effective_route']['pipeline_name'],'context':row['agent_slug'],
                         'status':row['status'],'conversation_state':row['conversation_state']} for row in safe]
    return result


def _headers(row):
    result={}
    for name in ('source','publisher'):
        if isinstance(row.get(name),str): result[name]=display_id(row[name])
    if (stamp:=_stamp(row.get('updated_at'))) is not None: result['updated_at']=stamp
    if row.get('freshness') in {'fresh','stale','expired'}: result['freshness']=row['freshness']
    age=row.get('age_seconds')
    if type(age) in (int,float) and math.isfinite(age) and age>=0: result['age_seconds']=age
    return result


def public_snapshot(snapshot, principal, *, names=None):
    snapshot=snapshot if isinstance(snapshot,dict) else {}
    components={}
    source=snapshot.get('components')
    for name,row in (source if isinstance(source,dict) else {}).items():
        if not isinstance(row,dict): continue
        if name not in {'ai_engine','local_ai_server','sessions','directories','platform','asterisk','metrics'}: continue
        if principal.is_admin and name!='sessions':
            components[name]=deepcopy(row)  # Preserve existing Admin health/metric contracts.
            continue
        state=row.get('state') if row.get('state') in STATES else 'unknown'
        projected={'state':state,**_headers(row)}
        if name=='sessions' and (principal.is_admin or principal.has('config.read')):
            details=session_details(row.get('details'),include_calls=principal.is_admin or principal.has('calls.read'),names=names)
            projected.update(summary='Active call observation',details=details)
        components[name]=projected
    summary=(snapshot.get('summary') or {}).get('state')
    result={'summary':{'state':summary if summary in STATES else 'unknown','component_count':len(components)},'components':components}
    cadence=snapshot.get('observation_cadence_seconds')
    if type(cadence) in (int,float) and math.isfinite(cadence) and cadence>0:
        result['observation_cadence_seconds']=cadence
    if (stamp:=_stamp(snapshot.get('generated_at'))) is not None: result['generated_at']=stamp
    if principal.is_admin:
        clock_id = snapshot.get('clock_id')
        mono = snapshot.get('generated_monotonic_ms')
        if isinstance(clock_id, str) and len(clock_id) == 32 and all(c in '0123456789abcdef' for c in clock_id) and type(mono) in (int, float) and math.isfinite(mono):
            result.update(clock_id=clock_id, generated_monotonic_ms=mono)
        for key in ('version','event_id'):
            if type(snapshot.get(key)) is int: result[key]=snapshot[key]
    return result


async def public_snapshot_for(snapshot, principal):
    snapshot=snapshot if isinstance(snapshot,dict) else {}
    components=snapshot.get('components')
    components=components if isinstance(components,dict) else {}
    session=components.get('sessions')
    details=session.get('details') if isinstance(session,dict) else None
    details=details if isinstance(details,dict) else {}
    names={}
    counts=details.get('topology_agent_counts')
    if ((principal.is_admin or principal.has('config.read')) and details.get('topology_available') is not False
            and isinstance(counts,list) and any(isinstance(row,dict) and canonical_agent_slug(row.get('agent_slug')) for row in counts)):
        from services.connection_check import _worker_read
        names=await _worker_read(agent_names)
    return public_snapshot(snapshot,principal,names=names)
