"""Read-only Dashboard aggregates and configured catalog, never runtime route proof."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
from uuid import UUID

from agents_store import has_agent_routing
from services.agent_writes import _agent_reader
from services.onboarding import effective_config
from services.viewer_projection import routing_id
from src.core.call_history import ordinary_call_predicate
from src.core.models import canonical_agent_slug
from src.config.provider_instances import credential_provider_kind, provider_kind, FULL_AGENT_KINDS, MODULAR_ROLE_KINDS
from src.utils.voice_catalog import full_agent_kind

OUTCOMES = ('completed','transferred','abandoned','no_response','failed','unknown')
ROLES = ('stt','llm','tts')
DURATION_DENOMINATOR = 'Ordinary call records with a finite non-negative numeric duration in this window'
LATENCY_DEFINITION = 'AVA caller-turn processing to first reply audio; median of recorded turns, or the stored per-call average for calls recorded before 8.0'
_KEYS = {'deepgram':'DEEPGRAM_API_KEY','openai':'OPENAI_API_KEY','openai_realtime':'OPENAI_API_KEY',
         'google':'GOOGLE_API_KEY','google_live':'GOOGLE_API_KEY','grok':'XAI_API_KEY',
         'elevenlabs':'ELEVENLABS_API_KEY','elevenlabs_agent':'ELEVENLABS_API_KEY','minimax':'MINIMAX_API_KEY',
         'telnyx':'TELNYX_API_KEY','telenyx':'TELNYX_API_KEY','fishaudio':'FISH_AUDIO_API_KEY',
         'groq':'GROQ_API_KEY','azure':'AZURE_SPEECH_KEY','cambai':'CAMB_API_KEY'}


def _iso(value):
    return value.astimezone(timezone.utc).isoformat()


def _name(value, fallback='Unnamed agent'):
    from api.support import sanitize_text
    return sanitize_text(str(value or fallback)[:128], mask_phones=True)


def _caller_label(number, principal):
    # Caller names may already be identity placeholders. Only phone-number
    # characters can become a label; arbitrary imported text is not identity.
    if not isinstance(number, str): return 'Unknown caller'
    number = number.strip()
    if not re.fullmatch(r'\+?[0-9(][0-9(). -]{0,63}', number): return 'Unknown caller'
    digits = re.sub(r'\D', '', number)
    if not digits: return 'Unknown caller'
    if principal.has('calls.content'): return number
    return 'Caller ending ' + digits[-4:] if len(digits) >= 4 else 'Unknown caller'


def _outcome(value):
    if value == 'no_input_timeout': return 'no_response'
    if value in {'error','failed'}: return 'failed'
    return value if value in {'completed','transferred','abandoned'} else 'unknown'


def _number(value):
    return float(value) if type(value) in (int,float) and math.isfinite(value) and value >= 0 else None


def _roster():
    with _agent_reader() as db:
        if db is None: raise FileNotFoundError('Agent roster unavailable')
        # Name joins are optional; a locked roster must not hold call history.
        db.execute('PRAGMA busy_timeout=250')
        deadline=time.monotonic()+.25
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        return [dict(row) for row in db.execute('SELECT slug,display_name,provider,extra_json,is_active FROM agents ORDER BY slug LIMIT 10001')]


def _kind(name, config):
    if not isinstance(name,str) or not isinstance(config, dict): return None
    raw = config.get('type')
    if raw is not None and not isinstance(raw,str): return None
    if not raw and name in {'local_stt','local_llm','local_tts'}: return 'local'
    if raw in {'local','ollama'}: return raw
    # Legacy role declarations use the registered adapter prefix as their kind.
    if raw in {'modular','stt','llm','tts'}:
        config={**config,'type':name.rsplit('_',1)[0]}
    kind=provider_kind(name,config) or credential_provider_kind(name,config)
    return kind if kind in FULL_AGENT_KINDS | set().union(*MODULAR_ROLE_KINDS.values()) else None


def _component_kind(name, raw, role):
    kind=_kind(name,raw)
    return kind if kind in MODULAR_ROLE_KINDS[role] | {'local'} else None


def _resolve_component(name, role, providers):
    """Mirror registered canonical aliases, never guess a custom adapter name."""
    if not isinstance(name,str): return None,None
    if role=='stt' and name in {'azure_stt_fast','azure_stt_realtime'}:
        raw=next((providers[key] for key in ('azure_stt','azure_stt_fast','azure_stt_realtime') if isinstance(providers.get(key),dict) and providers[key]),None)
        return ({**raw,'type':'azure'},'azure') if raw is not None else (None,None)
    if name in {'telnyx_llm','telenyx_llm','minimax_llm'} and not providers.get(name):
        keys=('telnyx_llm','telenyx_llm','telnyx','telenyx') if name!='minimax_llm' else ('minimax_llm','minimax')
        raw=next((providers[key] for key in keys if isinstance(providers.get(key),dict) and providers[key]),None)
        if raw is not None:
            kind='telnyx' if name!='minimax_llm' else 'minimax'
            return {**raw,'type':kind},kind
    if name in providers:
        raw=providers[name]
        if not isinstance(raw,dict): return None,None
        if name in {'openai_stt','openai_llm','openai_tts'}:
            base=providers.get('openai')
            if isinstance(base,dict) and base.get('enabled') is not False: raw={**base,**raw}
        return raw,_component_kind(name,raw,role)
    aliases={**{f'{kind}_{slot}':kind for kind,slots in (
        ('local',ROLES),('openai',ROLES),('google',ROLES),('deepgram',('stt','tts')),
        ('elevenlabs',('tts',)),('cambai',('tts',)),('fishaudio',('tts',)),
        ('telnyx',('llm',)),('telenyx',('llm',)),('minimax',('llm',))) for slot in slots},
        'deepgram_flux_stt':'deepgram'}
    base=aliases.get(name)
    if name in {'groq_stt','groq_tts'}:
        for key,raw in providers.items():
            if isinstance(key,str) and key.endswith('_'+role) and isinstance(raw,dict) and raw.get('type')=='groq':
                return {**raw,'type':'groq'},'groq'
    if name=='elevenlabs_tts' and not providers.get('elevenlabs'):
        for key,raw in providers.items():
            if not isinstance(raw,dict): continue
            caps=raw.get('capabilities')
            kind=raw.get('type') if isinstance(raw.get('type'),str) else None
            if kind in {'elevenlabs_agent','full'} or isinstance(caps,list) and all(part in caps for part in ROLES): continue
            if (isinstance(key,str) and key.lower().startswith('elevenlabs_')) or kind=='elevenlabs':
                return {**raw,'type':'elevenlabs'},'elevenlabs'
    if base is None or name.rsplit('_',1)[-1]!=role: return None,None
    candidates=('telnyx_llm','telenyx_llm','telnyx','telenyx') if base in {'telnyx','telenyx'} else (base,)
    raw=next((providers[key] for key in candidates if isinstance(providers.get(key),dict)),None)
    if raw is None: return None,None
    # Base full-agent declarations and capabilities are not modular type hints.
    return {**raw,'type':base},base


def _full_agent(name, raw):
    """Configured grouping only; runtime route provenance remains authoritative."""
    if not isinstance(name,str) or not isinstance(raw,dict): return False
    if 'capabilities' in raw and not isinstance(raw['capabilities'],list): return False
    if _kind(name,raw)=='local' and 'capabilities' in raw:
        caps=raw['capabilities']
        if not isinstance(caps,list) or not all(role in caps for role in ROLES): return False
    return full_agent_kind(name,raw) is not None


def _credential_presence(name, config):
    """Presence only: no file contents, endpoint probe or credential value returned."""
    kind = _kind(name,config)
    if kind not in _KEYS: return True if kind in {'local','ollama'} else None
    from api.system import _dotenv_value
    from src.config.loaders import substitute_braced_env_vars
    def env(key):
        return str(os.getenv(key) or _dotenv_value(key) or '').strip()
    def expand(value):
        raw=str(value or '').strip()
        raw=substitute_braced_env_vars(raw,lambda key,operator,default,original:env(key) or (default if operator else ''))
        raw=re.sub(r'\$([A-Za-z_][A-Za-z0-9_]*)',lambda match:env(match[1]),raw)
        return None if '${' in raw else raw.strip()
    def file_present(path):
        try:
            path=expand(path)
            if not path: return False
            candidate=Path(path) if isinstance(path,str) and '\x00' not in path else None
            if candidate is None or '..' in candidate.parts or candidate.is_symlink(): return None
            item=candidate.stat()
            import stat
            return bool(stat.S_ISREG(item.st_mode) and item.st_size)
        except (OSError,ValueError): return None
    def present(field, defaults):
        file_state=file_present(config.get(field+'_file'))
        if file_state is True: return True
        selected=config.get(field+'_env')
        if selected: return True if env(str(selected)) else None if file_state is None else False
        if config.get(field):
            inline=expand(config[field])
            return True if inline else None if inline is None or file_state is None else False
        return True if any(env(key) for key in defaults) else None if file_state is None else False
    defaults=(_KEYS[kind],)
    if name.endswith('_llm'):
        prefix=name[:-4].upper()+'_API_KEY'
        defaults=(prefix,) if kind=='openai' else (prefix,*defaults)
    api_key=present('api_key',defaults)
    if kind in {'google','google_live'}:
        path=config.get('credentials_path') or env('GOOGLE_APPLICATION_CREDENTIALS')
        file_state=file_present(path)
        if api_key or file_state is True: return True
        # ADC may be supplied by the runtime identity. Its absence cannot be
        # established by this pure validator without an authentication probe.
        return None if api_key is None or file_state is None or config.get('use_vertex_ai') and not path else False
    if kind=='elevenlabs_agent':
        return api_key and present('agent_id',('ELEVENLABS_AGENT_ID',))
    return api_key


def _pipeline_mode(parts, providers):
    if parts.get('enabled') is False: return 'unresolved'
    kinds = []
    for role in ROLES:
        name = parts.get(role)
        raw,kind=_resolve_component(name,role,providers)
        if not isinstance(raw,dict) or raw.get('enabled') is False or kind is None:
            return 'unresolved'
        kinds.append(kind)
    local = [kind == 'local' for kind in kinds]
    return 'fully_local' if all(local) else 'hybrid' if any(local) else 'pipeline'


def _agent_pipeline(row):
    raw = row.get('extra_json')
    if isinstance(raw,str): raw=json.loads(raw or '{}')
    if raw is not None and not isinstance(raw,dict): raise ValueError('Invalid Agent route')
    pipeline=(raw or {}).get('pipeline')
    if pipeline is not None and not isinstance(pipeline,str): raise ValueError('Invalid Agent pipeline')
    return pipeline


def _route(row, providers, pipelines):
    try: pipeline = _agent_pipeline(row)
    except (ValueError,TypeError): pipeline = None
    if pipeline:
        parts = pipelines.get(pipeline)
        mode = _pipeline_mode(parts,providers) if isinstance(parts,dict) else 'unresolved'
        return {'kind':'pipeline' if mode!='unresolved' else 'unresolved','provider_instance':None,
                'pipeline_name':routing_id(pipeline,None),'mode':mode}
    name=row.get('provider')
    raw=providers.get(name) if isinstance(name,str) else None
    valid=isinstance(raw,dict) and raw.get('enabled') is not False and _full_agent(name,raw)
    return {'kind':'provider' if valid else 'unresolved','provider_instance':routing_id(name,None),
            'pipeline_name':None,'mode':'full_agent' if valid else 'unresolved'}


def _issues(row, providers, pipelines, presence):
    issues=[]
    def add(code,detail,href='/providers'):
        issues.append({'code':code,'detail':detail,'href':href})
    def provider(name, role=None):
        component=role is not None
        raw,kind=_resolve_component(name,role,providers) if component else (providers.get(name) if isinstance(name,str) else None,None)
        if not isinstance(raw,dict):
            add('component_missing' if component else 'provider_missing','A configured pipeline component is missing.' if component else 'The selected provider is missing.')
            return
        if raw.get('enabled') is False:
            add('component_disabled' if component else 'provider_disabled','A referenced provider is disabled.')
            return
        if (kind is None if component else not _full_agent(name,raw)):
            add('provider_invalid','The referenced provider type is invalid.')
            return
        try:
            from src.config import validate_provider_settings
            validate_provider_settings({**providers,name:raw}, provider_names={name})
        except Exception:
            add('provider_invalid','The referenced provider settings are invalid.')
            return
        if name in {'openai_stt','openai_llm','openai_tts'} and _kind(name,raw)=='openai':
            base=providers.get('openai')
            if isinstance(base,dict) and base.get('enabled') is not False: raw={**base,**raw}
        if presence(name,raw) is False: add('credential_missing','A required provider credential is not set.','/env')
    try:
        pipeline=_agent_pipeline(row)
    except (ValueError,TypeError):
        add('route_invalid','The Agent route settings cannot be read.','/agents')
        return issues
    if not has_agent_routing(row.get('provider'),row.get('extra_json')):
        add('route_missing','Choose a provider or pipeline for this Agent.','/agents')
    elif pipeline:
        entry=pipelines.get(pipeline)
        if not isinstance(entry,dict): add('pipeline_missing','The selected pipeline is missing.','/pipelines')
        elif entry.get('enabled') is False: add('pipeline_disabled','The selected pipeline is disabled.','/pipelines')
        else:
            for role in ROLES: provider(entry.get(role),role)
    else: provider(row.get('provider'))
    return issues


def agent_catalog(rows, config, *, credential_presence=_credential_presence):
    providers=config.get('providers') or {}
    pipelines=config.get('pipelines') or {}
    if not isinstance(providers,dict) or not isinstance(pipelines,dict): raise ValueError('Invalid route catalog')
    result=[]
    issue_count=0
    for row in rows:
        slug=canonical_agent_slug(row.get('slug'))
        enabled=row.get('is_active')==1
        problems=_issues(row,providers,pipelines,credential_presence) if enabled else []
        issue_count+=bool(problems)
        if slug is None: continue
        result.append({'slug':slug,'name':_name(row.get('display_name')),'enabled':enabled,
                       'issues':problems})
    return {'state':'ready','enabled':sum(row.get('is_active')==1 for row in rows),
            'disabled':sum(row.get('is_active')==0 for row in rows),'total':len(rows),
            'issues':issue_count,'rows':result}


def topology_catalog():
    stamp=_iso(datetime.now(timezone.utc))
    try:
        rows=_roster()
        if len(rows)>10000: raise ValueError('Roster exceeds bound')
        config=effective_config()
        providers=config.get('providers') or {}
        pipelines=config.get('pipelines') or {}
        if not isinstance(providers,dict) or not isinstance(pipelines,dict): raise ValueError('Invalid catalog')
        return {'state':'ready','observed_at':stamp,
                'providers':[{'name':name,'kind':_kind(name,raw),'enabled':raw.get('enabled') is not False,'full_agent':_full_agent(key,raw)}
                             for key,raw in providers.items() if (name:=routing_id(key,None)) and isinstance(raw,dict)],
                'pipelines':[{'name':name,'components':{role:routing_id(raw.get(role),None) for role in ROLES},
                              'component_kinds':{role:_resolve_component(raw.get(role),role,providers)[1] for role in ROLES},
                              'local_components':[role for role in ROLES if _resolve_component(raw.get(role),role,providers)[1]=='local'],
                              'enabled':raw.get('enabled') is not False,'mode':_pipeline_mode(raw,providers)}
                             for key,raw in pipelines.items() if (name:=routing_id(key,None)) and isinstance(raw,dict)],
                'agents':[{'slug':slug,'name':_name(row.get('display_name')),'enabled':row.get('is_active')==1,'route':_route(row,providers,pipelines)}
                          for row in rows if (slug:=canonical_agent_slug(row.get('slug')))]}
    except Exception:
        return {'state':'unavailable','observed_at':stamp,'providers':[],'pipelines':[],'agents':[]}


_HISTORY_BUDGET_SECONDS=2.0
_LATENCY_BUDGET_SECONDS=1.0
WINDOWS={'24h':24,'7d':168,'30d':720,'all':None}
# Calls card span in minutes; its sparkline always has 60 buckets.
CALLS_WINDOWS={'30m':30,'1h':60,'3h':180,'6h':360,'12h':720,'24h':1440}


def _window_filter(since,until):
    if since is None:
        # The all-time period has no lower bound; every ordinary record counts.
        return '1',()
    # Indexed ISO date bounds with slack retain offset timestamps; julianday
    # remains the exact authority for the frozen UTC interval.
    return ("start_time>=? AND start_time<? AND julianday(start_time)>=julianday(?) AND julianday(start_time)<julianday(?)",
            ((since-timedelta(days=1)).date().isoformat(),(until+timedelta(days=2)).date().isoformat(),_iso(since),_iso(until)))


def _latency(db,where,params):
    result={'median_ms':None,'sample_calls':0,'sample_turns':0,'coverage':'pipeline_calls_only','definition':LATENCY_DEFINITION}
    columns={row[1] for row in db.execute('PRAGMA table_info(call_turns)')}
    has_turns={'call_id','turn_index','total_ms'}<=columns
    has_average='avg_turn_latency_ms' in {row[1] for row in db.execute('PRAGMA table_info(call_records)')}
    if not has_turns and not has_average: return result
    observed=f"""SELECT t.call_id,t.turn_index,t.total_ms,1 FROM call_turns t
        WHERE t.call_id IN (SELECT call_id FROM call_records WHERE {where})
        AND typeof(t.total_ms) IN ('real','integer') AND t.total_ms>=0 AND t.total_ms<=1.7976931348623157e308""" if has_turns else \
        "SELECT NULL,NULL,NULL,1 WHERE 0"
    # Calls recorded before 8.0 have no turns; their stored per-call average is one sample.
    stored=f"""UNION ALL SELECT DISTINCT call_id,-1,avg_turn_latency_ms,0 FROM call_records WHERE {where}
        AND typeof(avg_turn_latency_ms) IN ('real','integer') AND avg_turn_latency_ms>0
        AND avg_turn_latency_ms<=1.7976931348623157e308 AND call_id NOT IN (SELECT call_id FROM turns)""" if has_average else ''
    median,turns,calls=db.execute(f"""WITH turns(call_id,turn_index,total_ms,observed) AS ({observed}),
        eligible AS (SELECT * FROM turns {stored}),
        ranked AS(SELECT *,row_number() OVER(ORDER BY total_ms,call_id,turn_index)-1 AS i,count(*) OVER() AS n FROM eligible)
        SELECT sum(CASE WHEN i IN ((n-1)/2,n/2) THEN total_ms / CASE WHEN n%2=0 THEN 2.0 ELSE 1.0 END END),
               coalesce(sum(observed),0),count(DISTINCT call_id) FROM ranked""",
        [*(params if has_turns else ()),*(params if has_average else ())]).fetchone()
    result.update(median_ms=median,sample_turns=turns,sample_calls=calls)
    return result


def _agent_calls(path, since, until, roster):
    """Ordinary calls per roster slug over the Overview window; calls for unknown agents count nowhere."""
    if not path.is_file(): raise FileNotFoundError('History unavailable')
    by_slug={row['slug']:row for row in roster}
    by_name={}
    for row in roster:
        key=str(row.get('display_name') or '').casefold()
        by_name[key]=row if key not in by_name else None
    counts={}
    with closing(sqlite3.connect(path.absolute().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        deadline=time.monotonic()+_HISTORY_BUDGET_SECONDS
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        window,params=_window_filter(since,until)
        for context,count in db.execute(f'SELECT context_name,count(*) FROM call_records WHERE {ordinary_call_predicate(db)} AND {window} GROUP BY context_name',params):
            agent=by_slug.get(context) or by_name.get(str(context or '').casefold())
            slug=canonical_agent_slug(agent['slug']) if agent else None
            if slug: counts[slug]=counts.get(slug,0)+count
    return counts


def _history(path, since, until, minutes, roster, principal, bucket_seconds=60):
    if not path.is_file(): raise FileNotFoundError('History unavailable')
    with closing(sqlite3.connect(path.absolute().as_uri()+'?mode=ro',uri=True,timeout=.25)) as db:
        db.row_factory=sqlite3.Row
        deadline=time.monotonic()+_HISTORY_BUDGET_SECONDS
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        db.execute('BEGIN')
        columns={row[1] for row in db.execute('PRAGMA table_info(call_records)')}
        if not {'start_time','outcome'} <= columns: raise sqlite3.DatabaseError('History schema unavailable')
        predicate=ordinary_call_predicate(db)
        window,params=_window_filter(since,until)
        where=f"{predicate} AND {window}"
        outcomes=dict.fromkeys(OUTCOMES,0)
        for outcome,count in db.execute(f'SELECT outcome,count(*) FROM call_records WHERE {where} GROUP BY outcome',params):
            outcomes[_outcome(outcome)]+=count
        periods={}
        for label,hours in WINDOWS.items():
            period,period_params=_window_filter(None if hours is None else until-timedelta(hours=hours),until)
            periods[label]=db.execute(f'SELECT count(*) FROM call_records WHERE {predicate} AND {period}',period_params).fetchone()[0]
        hangup={'caller':0,'ava':0,'unknown':sum(outcomes.values())}
        if 'diagnostics_snapshot' in columns:
            # Same side mapping as Call History's ended-by; pre-8.0 rows carry no evidence.
            side="CASE WHEN json_valid(diagnostics_snapshot) THEN json_extract(diagnostics_snapshot,'$.stage_events.hangup.side') END"
            caller,ava,total=db.execute(f"""SELECT coalesce(sum(s IN ('remote','caller')),0),coalesce(sum(s IN ('ava','agent')),0),count(*)
                FROM (SELECT {side} AS s FROM call_records WHERE {where})""",params).fetchone()
            hangup={'caller':caller,'ava':ava,'unknown':total-caller-ava}
        duration={'average_seconds':None,'median_seconds':None,'sample_calls':0,'denominator':DURATION_DENOMINATOR}
        if 'duration_seconds' in columns:
            # Divide before summing so individually finite samples cannot
            # overflow SQLite's intermediate AVG accumulator.
            avg,median,count=db.execute(f"""WITH eligible AS (
                SELECT duration_seconds FROM call_records WHERE {where}
                AND typeof(duration_seconds) IN ('integer','real') AND duration_seconds>=0
                AND duration_seconds<=1.7976931348623157e308),
                ranked AS(SELECT duration_seconds,row_number() OVER(ORDER BY duration_seconds)-1 AS i,count(*) OVER() AS n FROM eligible)
                SELECT (SELECT sum(duration_seconds / (SELECT count(*) FROM eligible)) FROM eligible),
                       sum(CASE WHEN i IN ((n-1)/2,n/2) THEN duration_seconds / CASE WHEN n%2=0 THEN 2.0 ELSE 1.0 END END),
                       count(*) FROM ranked""",params).fetchone()
            duration.update(average_seconds=avg,median_seconds=median,sample_calls=count)
        latency={'median_ms':None,'sample_calls':0,'sample_turns':0,'coverage':'pipeline_calls_only','definition':LATENCY_DEFINITION}
        start=until-timedelta(minutes=minutes)
        slots=minutes*60//bucket_seconds
        buckets=[{'since':_iso(start+timedelta(seconds=i*bucket_seconds)),'calls':0} for i in range(slots)]
        arrival_window,arrival_params=_window_filter(start,until)
        for slot,count in db.execute(f'SELECT (unixepoch(start_time)-?)/? AS slot,count(*) FROM call_records WHERE {predicate} AND {arrival_window} GROUP BY slot',
                                     (int(start.timestamp()),bucket_seconds,*arrival_params)):
            if type(slot) is int and 0<=slot<slots: buckets[slot]['calls']+=count
        fields=('id','start_time','duration_seconds','outcome','context_name','caller_name','caller_number')
        select=','.join(name if name in columns else 'NULL AS '+name for name in fields)
        if principal.has('calls.content') and 'conversation_history' in columns:
            select+=",CASE WHEN json_valid(conversation_history) THEN CASE WHEN json_type(conversation_history)='array' THEN json_array_length(conversation_history)>0 ELSE NULL END ELSE NULL END AS has_transcript"
        else: select+=',NULL AS has_transcript'
        recent=[]
        attention=[]
        by_slug={row['slug']:row for row in roster}
        by_name={}
        for row in roster:
            key=str(row.get('display_name') or '').casefold()
            by_name[key]=row if key not in by_name else None
        def project(raw):
            row=dict(raw)
            agent=by_slug.get(row.get('context_name')) or by_name.get(str(row.get('context_name') or '').casefold())
            try: record_id=str(UUID(row.get('id')))
            except (ValueError,TypeError,AttributeError): record_id=None
            label=_caller_label(row.get('caller_number'),principal)
            return {'record_id':record_id,'start_time':row.get('start_time'),'duration_seconds':_number(row.get('duration_seconds')),
                           'outcome':_outcome(row.get('outcome')),'caller_label':label,
                           'has_transcript':bool(row['has_transcript']) if row.get('has_transcript') is not None else None,'has_recording':None,
                           'agent_slug':canonical_agent_slug(agent['slug']) if agent else None,
                           'agent_name':_name(agent.get('display_name')) if agent else 'Unmatched or removed agent',
                           'agent_join_state':'matched' if agent else 'unmatched'}
        recent=[project(raw) for raw in db.execute(f'SELECT {select} FROM call_records WHERE {where} ORDER BY julianday(start_time) DESC,id DESC LIMIT 5',params)]
        attention=[project(raw) for raw in db.execute(f"SELECT {select} FROM call_records WHERE {where} AND outcome IN ('failed','error','abandoned') ORDER BY julianday(start_time) DESC,id DESC LIMIT 10",params)]
        deadline=time.monotonic()+_LATENCY_BUDGET_SECONDS
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        try: latency=_latency(db,where,params)
        except sqlite3.Error: pass  # Optional measurements cannot discard essential history.
        return {'state':'ready','total':sum(outcomes.values()),'outcomes':outcomes,'hangup':hangup,'duration':duration,'latency':latency,'recent_calls':recent,'attention_calls':attention,'attention_total':outcomes['failed']+outcomes['abandoned']},buckets,periods


def overview(principal, minutes=5, *, now=None, section='all', window='24h', calls_window=None):
    if section not in {'all','history','agents'}: raise ValueError('Unknown Overview section')
    if window not in WINDOWS: raise ValueError('Unknown Overview window')
    if calls_window is None:
        if minutes not in (5,30): raise ValueError('Arrivals window must be 5 or 30 minutes')
        bucket_seconds=60
    elif calls_window in CALLS_WINDOWS: minutes=CALLS_WINDOWS[calls_window]; bucket_seconds=minutes
    else: raise ValueError('Unknown Calls window')
    until=(now or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(microsecond=0)
    hours=WINDOWS[window]
    since=None if hours is None else until-timedelta(hours=hours)
    try:
        roster=_roster()
        if len(roster)>10000: raise ValueError('Roster exceeds bound')
    except (OSError,sqlite3.Error,ValueError): roster=None
    agents={'state':'unavailable','enabled':None,'disabled':None,'total':None,'issues':None,'rows':[]}
    if section != 'history' and roster is not None:
        try:
            config=effective_config()
        except Exception:
            try:
                agents=agent_catalog(roster,{'providers':{},'pipelines':{}})
                agents['issues']=None
                agents['issues_state']='unavailable'
                for row in agents['rows']: row['issues']=[]
            except Exception:
                pass  # This section stays unavailable; independent history remains usable.
        else:
            try: agents=agent_catalog(roster,config)
            except Exception: pass
    history_path=Path(os.getenv('CALL_HISTORY_DB_PATH') or '/app/data/call_history.db')
    if agents['rows']:
        counts=None
        if principal.has('calls.read'):
            try: counts=_agent_calls(history_path,since,until,roster or [])
            except (OSError,sqlite3.Error,ValueError,TypeError): pass
        for row in agents['rows']: row['calls']=counts.get(row['slug'],0) if counts is not None else None
    if section == 'agents':
        return {'observed_at':_iso(until),'agents':agents}
    state='unavailable' if principal.has('calls.read') else 'forbidden'
    history={'state':state,'total':None,'outcomes':None,'hangup':None,
             'duration':{'average_seconds':None,'median_seconds':None,'sample_calls':0,'denominator':DURATION_DENOMINATOR},
             'latency':{'median_ms':None,'sample_calls':0,'sample_turns':0,'coverage':'pipeline_calls_only','definition':LATENCY_DEFINITION},'recent_calls':[],'attention_calls':[],'attention_total':None}
    arrivals={'state':state,'minutes':minutes,'bucket_seconds':bucket_seconds,'buckets':[]}
    periods=None
    if principal.has('calls.read'):
        try:
            history,buckets,periods=_history(history_path,since,until,minutes,roster or [],principal,bucket_seconds)
            arrivals.update(state='ready',buckets=buckets)
        except (OSError,sqlite3.Error,ValueError,TypeError): pass
    span={'since':_iso(since),'until':_iso(until),'hours':hours,'timezone':'UTC'} if hours is not None else \
         {'since':None,'until':_iso(until),'hours':None,'label':window,'timezone':'UTC'}
    result={'window':span,'observed_at':_iso(until),'history':history,'arrivals':arrivals,'period_counts':periods}
    if section == 'all': result['agents']=agents
    return result
