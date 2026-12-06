"""Bounded preparation reads only. No route, updater action, backup or record."""
import asyncio
import datetime
from functools import lru_cache
import importlib.util
import json
import logging
import os
from pathlib import Path
import signal
import socket
import re
import sys
import threading
import time

# The whole observation child (interpreter start, two YAML parses, Docker and
# health reads, final bracket) must finish inside this budget. Slow or busy
# hosts need well over 2 s; the request stays bounded by this single value.
READ_BUDGET_SECONDS = 8.0
MAX_METADATA_BYTES = 256 * 1024
_READ_SLOT = threading.BoundedSemaphore(1)
_LOG = logging.getLogger(__name__)
_DIAGNOSTIC_CODES = frozenset(("sources", "accounts", "configuration", "agents_database", "environment", "engine_selection", "engine_daemon", "engine_admin", "engine_siblings", "engine_mounts", "engine_listener", "engine_health", "receipt_binding", "final_bracket", "complete"))
_PARSER_BOOTSTRAP = """import sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_inputs import _parser_main
raise SystemExit(_parser_main(sys.argv[2:]))
"""
_COLLECTION_BOOTSTRAP = """import sys
sys.path.insert(0,sys.argv[1])
from services.upgrade_prep_collection import _collection_main
raise SystemExit(_collection_main(sys.argv[2:]))
"""


def _unavailable():
    return {'schema_version':1,'main':{'schema_version':1,'source_state':'unavailable'},
            'local':{'schema_version':1,'source_state':'unavailable'},'external_state':'not_checked'}


@lru_cache(maxsize=1)
def _canonical():
    backend = Path(__file__).resolve().parents[1]
    packaged = backend/'upgrade_prep_report.py'
    if packaged.is_file():
        path = packaged
    else:
        # Development uses the same source copied into the immutable image.
        path = backend.parent.parent/'cli/internal/prepare8/report.py'
        if not path.is_file():
            raise FileNotFoundError
    spec = importlib.util.spec_from_file_location('_canonical_upgrade_prep',path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _validate_inputs(value):
    if not isinstance(value,dict) or set(value) != {'schema_version','main','local','external_state'} or type(value['schema_version']) is not int or value['schema_version'] != 1 or value['external_state'] != 'not_checked':
        raise ValueError
    canonical = _canonical()
    for role in ('main','local'):
        source = value[role]
        if not isinstance(source,dict) or type(source.get('schema_version')) is not int or source['schema_version'] != 1:
            raise ValueError
        if source.get('source_state') == 'observed':
            canonical._config_metadata_model(source)
        elif set(source) != {'schema_version','source_state'} or source.get('source_state') not in ('unavailable','missing','invalid','changed','too_large'):
            raise ValueError
    return value


async def _finish(task):
    # Retain read admission through repeated cancellation and child cleanup.
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            continue
        except Exception:
            break
    try:
        return task.result()
    except (Exception,asyncio.CancelledError):
        return None


async def _read_parser(project_root):
    process = None
    complete = False
    try:
        backend = str(Path(__file__).resolve().parents[1])
        process = await asyncio.create_subprocess_exec(
            sys.executable,'-I','-B','-c',_PARSER_BOOTSTRAP,backend,os.fspath(project_root),
            stdin=asyncio.subprocess.DEVNULL,stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,close_fds=True,start_new_session=True,
            env={'PATH':os.defpath,'LC_ALL':'C'},limit=MAX_METADATA_BYTES+1)
        output = bytearray()
        while True:
            chunk = await process.stdout.read(min(65536,MAX_METADATA_BYTES+1-len(output)))
            if not chunk:
                break
            output.extend(chunk)
            if len(output) > MAX_METADATA_BYTES:
                raise ValueError
        if await process.wait() != 0:
            raise ValueError
        result = _validate_inputs(json.loads(output))
        complete = True
        return result
    finally:
        if process is not None:
            if not complete:
                try:
                    os.killpg(process.pid,signal.SIGKILL)
                except ProcessLookupError:
                    pass
            await _finish(asyncio.create_task(process.wait()))


async def read_config_inputs(project_root):
    """One fixed parser child, with bounded output and cancellation draining.

    The budget starts before dispatch and includes spawn/read/wait. The slot is
    retained until cleanup ends, including a disconnect or repeated cancellation.
    Busy reads return unavailable; no unbounded thread/process queue is created.
    """
    if not _READ_SLOT.acquire(blocking=False):
        return _unavailable()
    work = None
    loop = asyncio.get_running_loop()
    deadline = loop.time()+READ_BUDGET_SECONDS
    try:
        work = asyncio.create_task(_read_parser(project_root))
        return await asyncio.wait_for(asyncio.shield(work),max(.001,deadline-loop.time()))
    except asyncio.CancelledError:
        if work is not None:
            work.cancel();await _finish(work)
        raise
    except Exception as error:
        _LOG.info("prepare8_result=%s", "deadline" if isinstance(error, asyncio.TimeoutError) else "protocol_unavailable")
        if work is not None and not work.done():
            work.cancel();await _finish(work)
        return _unavailable()
    finally:
        if work is not None and not work.done():
            work.cancel();await _finish(work)
        _READ_SLOT.release()


def _sample_environment(names):
    # Raw selected strings live only in this caller until the final comparison.
    # Only definition/truthiness facts enter the child, never values or hashes.
    from services.upgrade_prep_presence import binding_fact
    before = {name:os.environ.get(name) for name in names}
    return {name:binding_fact(value,defined=value is not None) for name,value in before.items()},before


def _validate_collected_observation(name,observation,stamp):
    if (not isinstance(observation,dict) or set(observation)-({'state','reason','checked_at','counts','reachable'} if name=='active_calls' else {'state','reason','checked_at','counts'})
            or observation.get('checked_at') not in (stamp,None)
            or 'counts' in observation and (not isinstance(observation['counts'],dict)
                or set(observation['counts'])-set(_canonical().COUNT_FIELDS[name]))):
        raise ValueError
    if name=='active_calls' and 'reachable' in observation and type(observation['reachable']) is not bool:raise ValueError
    result = _canonical()._item(name,observation)
    if result['reason']=='invalid_observation':
        raise ValueError
    result.pop('id')
    if name=='active_calls' and 'reachable' in observation:result['reachable']=observation['reachable']
    return result


def _validate_collection_message(value,stamp,aggregate=False,installed=False,receipts=False):
    field,version,kind = ('observations',3 if installed else 2,'observations') if aggregate else ('observation',1,'observation')
    fields = {'schema_version','kind',field}|({'engine_identity'} if installed else set())|({'receipt_binding','backup'} if receipts else set())
    if (not isinstance(value,dict) or set(value)!=fields
            or type(value['schema_version']) is not int or value['schema_version']!=version
            or value['kind']!=kind):
        raise ValueError
    if not aggregate:
        return _validate_collected_observation('config_agents',value[field],stamp)
    if not isinstance(value[field],dict) or set(value[field])!=({'accounts','config_agents','active_calls'} if installed else {'accounts','config_agents'}):
        raise ValueError
    observations = {name:_validate_collected_observation(name,observation,stamp)
            for name,observation in value[field].items()}
    if installed:
        from services.upgrade_prep_engine import validate_identity
        result={'observations':observations,'engine_identity':validate_identity(value['engine_identity'])}
        if receipts:
            from services.upgrade_prep_receipt import validate_private
            result.update(validate_private({key:value[key] for key in ('receipt_binding','backup')}))
        return result
    return observations


async def _read_collection(project_root,database,stamp,configured_source=None,aggregate=False,engine_profile=None,installed=False,deadline_ns=None,receipt_context=None):
    process = None
    complete = False
    before = None
    try:
        backend = str(Path(__file__).resolve().parents[1])
        arguments = [os.fspath(project_root),os.fspath(database),stamp]
        process_before = {name:os.environ.get(name) for name in ('HEALTH_API_TOKEN','DOCKER_HOST','DOCKER_CONTEXT','AI_ENGINE_HEALTH_URL')} if installed else None
        if aggregate:
            arguments.append(os.fspath(configured_source))
        if installed:arguments.append('--engine-advisory-v1')
        process = await asyncio.create_subprocess_exec(
            sys.executable,'-I','-B','-c',_COLLECTION_BOOTSTRAP,backend,
            *arguments,
            stdin=asyncio.subprocess.PIPE,stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,close_fds=True,start_new_session=True,
            env={'PATH':os.defpath,'LC_ALL':'C'},limit=128*1024)
        if installed:
            profile = {**engine_profile,'deadline_monotonic_ns':deadline_ns}
            if receipt_context is not None:profile['receipt_context']=receipt_context
            encoded = json.dumps(profile,allow_nan=False).encode()+b'\n'
            if len(encoded)>8192:raise ValueError
            process.stdin.write(encoded);await process.stdin.drain()
        line = await process.stdout.readline()
        if len(line)>65536 or not line.endswith(b'\n'):
            raise ValueError
        value = json.loads(line)
        if isinstance(value,dict) and value.get('kind')=='environment_request':
            names = value.get('names')
            if (set(value)!={'schema_version','kind','names'} or type(value['schema_version']) is not int
                    or value['schema_version']!=1 or not isinstance(names,list) or len(names)>256
                    or any(not isinstance(name,str) or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]{0,127}',name) is None for name in names)
                    or names!=sorted(set(names))):
                raise ValueError
            facts,before = _sample_environment(names)
            reply = json.dumps({'schema_version':1,'kind':'environment_facts','values':facts},allow_nan=False).encode()+b'\n'
            if len(reply)>65536:
                raise ValueError
            process.stdin.write(reply)
            await process.stdin.drain()
            if not installed:process.stdin.close()
            line = await process.stdout.readline()
            if len(line)>16384 or not line.endswith(b'\n'):
                raise ValueError
            value = json.loads(line)
        if installed and isinstance(value,dict) and value.get('kind')=='health_process_request':
            if value!={'schema_version':1,'kind':'health_process_request'} or type(value['schema_version']) is not int:raise ValueError
            token = process_before['HEALTH_API_TOKEN']
            if token is not None and len(token.encode('utf-8'))>4096:raise ValueError
            reply = json.dumps({'schema_version':1,'kind':'health_process_input','health_api_token':token},allow_nan=False).encode()+b'\n'
            if len(reply)>16384:raise ValueError
            process.stdin.write(reply);await process.stdin.drain();process.stdin.close()
            line = await process.stdout.readline()
            if len(line)>16384 or not line.endswith(b'\n'):raise ValueError
            value = json.loads(line)
        if len(line)>16384:
            raise ValueError
        result = _validate_collection_message(value,stamp,aggregate,installed,receipt_context is not None)
        if await process.stdout.read(1) or await process.wait()!=0:
            raise ValueError
        if before is not None and before!={name:os.environ.get(name) for name in before}:
            result = ({'observations':{name:_canonical()._unchecked('input_changed') for name in result['observations']},'engine_identity':{'schema_version':1,'source_state':'changed'}} if installed else
                      {name:_canonical()._unchecked('input_changed') for name in result} if aggregate else _canonical()._unchecked('input_changed'))
        if installed and process_before!={name:os.environ.get(name) for name in process_before}:
            result = {'observations':{name:_canonical()._unchecked('input_changed') for name in result['observations']},'engine_identity':{'schema_version':1,'source_state':'changed'}}
        if installed and receipt_context is not None and result['engine_identity'].get('source_state')!='observed':
            result.update({'receipt_binding':None,'backup':{'state':'not_verified','reason':'unavailable','receipt':None}})
        complete = True
        return result
    finally:
        if process is not None:
            if not complete:
                try:os.killpg(process.pid,signal.SIGKILL)
                except ProcessLookupError:pass
            if process.stdin is not None:process.stdin.close()
            await _finish(asyncio.create_task(process.wait()))
            if process.stderr is not None:
                diagnostic = await process.stderr.read(65536)
                lines = diagnostic.decode('ascii',errors='ignore').splitlines()
                for line in lines:
                    if line in _DIAGNOSTIC_CODES:
                        _LOG.info('prepare8_phase=%s', line)
                if not complete:
                    _LOG.info('prepare8_result=child_incomplete')
                    # Phase codes alone hide the cause. Keep a bounded tail of
                    # the child's other stderr (tracebacks) on one line.
                    detail = ' | '.join(line for line in lines if line and line not in _DIAGNOSTIC_CODES)
                    if detail:
                        _LOG.warning('prepare8_child_stderr=%s', detail[-2048:])


async def _read_admitted_observations(project_root,database,checked_at,configured_source=None,aggregate=False,engine_profile=None,installed=False,receipt_context=None):
    """Fixed internal collection; no API, arbitrary worker or action dispatch.

    One shared preparation read slot and deadline include both finite protocol
    phases and cancellation draining. SQLite is never opened in this process.
    """
    canonical = _canonical()
    stamp = (datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
             if checked_at is None else canonical._timestamp(checked_at))
    unavailable = canonical._observation('config_inputs_unavailable',stamp)
    if aggregate:
        unavailable = {'accounts':canonical._observation('accounts_unavailable',stamp,item='accounts'),
                       'config_agents':unavailable}
    if installed:
        unavailable['active_calls']={'state':'not_observed','reason':'calls_unavailable','checked_at':stamp,'reachable':False}
        unavailable={'observations':unavailable,'engine_identity':{'schema_version':1,'source_state':'unavailable'}}
        if receipt_context is not None:unavailable.update({'receipt_binding':None,'backup':{'state':'not_verified','reason':'unavailable','receipt':None}})
    if (stamp is None or installed and not isinstance(engine_profile,dict) or aggregate and not isinstance(configured_source,(str,os.PathLike))
            or not _READ_SLOT.acquire(blocking=False)):
        return unavailable
    work = None
    deadline = asyncio.get_running_loop().time()+READ_BUDGET_SECONDS
    try:
        if installed:
            work=asyncio.create_task(_read_collection(project_root,database,stamp,configured_source,True,engine_profile,True,
                time.monotonic_ns()+max(1,int((deadline-asyncio.get_running_loop().time())*1e9)),receipt_context))
        else:
            work = asyncio.create_task(_read_collection(project_root,database,stamp,configured_source,aggregate))
        return await asyncio.wait_for(asyncio.shield(work),max(.001,deadline-asyncio.get_running_loop().time()))
    except asyncio.CancelledError:
        if work is not None:
            work.cancel();await _finish(work)
        raise
    except Exception:
        if work is not None and not work.done():
            work.cancel();await _finish(work)
        return unavailable
    finally:
        _READ_SLOT.release()


async def read_configuration_observation(project_root,database,*,checked_at=None):
    """Compatible configuration-only observation with the same owned lifecycle."""
    return await _read_admitted_observations(project_root,database,checked_at)


async def read_preparation_observations(project_root,database,configured_source,*,checked_at=None):
    """Internal bound legacy-source/config pair; never infer a users path."""
    return await _read_admitted_observations(project_root,database,checked_at,configured_source,True)


async def read_installed_preparation_observations(project_root,database,configured_source,*,engine_profile,checked_at=None,source_commit=None,tool_identity=None):
    """Trusted internal profile only; not a public fact/URL/credential endpoint."""
    # Engine eligibility belongs to the calls observation. A missing profile
    # must not prevent the same child reading accounts and configuration.
    engine_profile = {} if engine_profile is None else engine_profile
    context=None if source_commit is None else {'source_commit':source_commit,'tool_identity':tool_identity}
    return await _read_admitted_observations(project_root,database,checked_at,configured_source,True,engine_profile,True,context)



def installed_engine_profile():
    """Pure default Admin caller derivation; never accept endpoint facts from HTTP."""
    if not sys.platform.startswith('linux'):
        _LOG.info('prepare8_profile=platform_unavailable')
        return None
    if any(os.environ.get(name) for name in ('DOCKER_CONTEXT','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH')):
        _LOG.info('prepare8_profile=docker_context_unavailable')
        return None
    endpoint=(os.environ.get('DOCKER_HOST') or 'unix:///var/run/docker.sock').strip()
    hint=socket.gethostname()
    if (not endpoint.startswith('unix:///') or '?' in endpoint or '#' in endpoint
            or '\x00' in endpoint or '\n' in endpoint or '\r' in endpoint
            or os.path.normpath(endpoint[7:])!=endpoint[7:]):
        _LOG.info('prepare8_profile=socket_unavailable')
        return None
    witness = None
    if re.fullmatch(r'(?:[a-f0-9]{12}|[a-f0-9]{64})',hint) is None:
        from services.upgrade_prep_engine import hostname_mount_witness, Unavailable
        try:
            witness = hostname_mount_witness()
            hint = witness['container_id']
        except (OSError,ValueError,Unavailable):
            _LOG.info('prepare8_profile=hostname_unavailable')
            return None
    _LOG.info('prepare8_profile=qualified')
    return {**({'self_mount_witness':witness} if witness is not None else {}),
            'schema_version':1,'kind':'engine_profile','profile':'admin_container_hostnet_v1',
            'docker_endpoint':endpoint,'self_container_hint':hint,
            'custom_health_url_configured':bool((os.environ.get('AI_ENGINE_HEALTH_URL') or '').strip())}
