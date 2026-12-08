"""Fixed child-only source collection; no application/store initialization.

Only the parent fact request and final fixed observation cross stdout. Raw
configuration and credential bytes remain in this owned observer's memory.
"""
import json
import os
from pathlib import Path
import signal
import sqlite3
import stat
import time

from services.upgrade_prep import READ_BUDGET_SECONDS, _canonical
from services.upgrade_prep_inputs import (
    _TooLarge as _InputsTooLarge,
    _external_paths, _file_identity, parse_external_context_metadata, parse_metadata,
)
from services.upgrade_prep_presence import parse_env_presence_metadata, valid_fact


class _Changed(Exception):
    pass


class _TooLarge(Exception):
    pass


class _Unavailable(Exception):
    pass


class _Sources:
    """Descriptors/bytes for the four fixed configuration source families."""
    def __init__(self, root):
        self.root = Path(root)
        self.directories = {}
        self.files = {}
        self.missing = set()
        if not self.root.is_absolute():
            raise _Unavailable
        fd = os.open(root,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            self.directories[()] = (fd,_file_identity(os.fstat(fd)))
        except BaseException:
            os.close(fd)
            raise

    def _room(self):
        if len(self.directories)+sum(value is not None for value in self.files.values()) >= 384:
            raise _TooLarge

    def directory(self, parts):
        parts = tuple(parts)
        if parts in self.directories:
            return self.directories[parts][0]
        parent = self.directory(parts[:-1])
        if parent is None:
            return None
        try:
            before = os.stat(parts[-1],dir_fd=parent,follow_symlinks=False)
        except FileNotFoundError:
            self.missing.add((parts[:-1],parts[-1]))
            return None
        if not stat.S_ISDIR(before.st_mode):
            raise _Unavailable
        self._room()
        fd = os.open(parts[-1],os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,dir_fd=parent)
        try:
            identity = _file_identity(before)
            if identity != _file_identity(os.fstat(fd)):
                raise _Changed
            self.directories[parts] = (fd,identity)
            return fd
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _bytes(fd,limit):
        chunks,size = [],0
        while size <= limit:
            chunk = os.read(fd,min(65536,limit+1-size))
            if not chunk:
                return b''.join(chunks)
            size += len(chunk);chunks.append(chunk)
        raise _TooLarge

    def read(self, relative, limit, *, selected=False):
        parts = tuple(Path(relative).parts)
        allowed = (selected or parts in (('.env',),('config','ai-agent.yaml'),('config','ai-agent.local.yaml'),('config','users.json'))
                   or len(parts)==3 and parts[:2]==('config','contexts') and not parts[-1].startswith('.') and parts[-1].endswith(('.yaml','.yml'))
                   or len(parts)>=2 and parts[0]=='secrets')
        if (not allowed or any(part in ('','..','.') or '\x00' in part for part in parts)
                or len(parts)>10 or len(str(relative))>4096 or Path(relative).is_absolute()):
            raise _Unavailable
        if parts in self.files:
            record = self.files[parts]
            return None if record is None else record[2]
        if len(self.files)>=256:
            raise _TooLarge
        parent = self.directory(parts[:-1])
        if parent is None:
            self.files[parts] = None
            return None
        try:
            before = os.stat(parts[-1],dir_fd=parent,follow_symlinks=False)
        except FileNotFoundError:
            self.missing.add((parts[:-1],parts[-1]));self.files[parts] = None
            return None
        if not stat.S_ISREG(before.st_mode):
            raise _Unavailable
        if before.st_size>limit:
            raise _TooLarge
        self._room()
        fd = os.open(parts[-1],os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,dir_fd=parent)
        self.files[parts] = (fd,_file_identity(before),b'',limit)
        if _file_identity(before) != _file_identity(os.fstat(fd)):
            raise _Changed
        data = self._bytes(fd,limit)
        if len(data) != before.st_size:
            raise _Changed
        self.files[parts] = (fd,_file_identity(before),data,limit)
        return data

    def check(self):
        if self.directories[()][1] != _file_identity(os.lstat(self.root)):
            raise _Changed
        for parts,(fd,before) in self.directories.items():
            if before != _file_identity(os.fstat(fd)):
                raise _Changed
            if parts and before != _file_identity(os.stat(parts[-1],dir_fd=self.directories[parts[:-1]][0],follow_symlinks=False)):
                raise _Changed
        for parent,name in self.missing:
            try:
                os.stat(name,dir_fd=self.directories[parent][0],follow_symlinks=False)
            except FileNotFoundError:
                continue
            raise _Changed
        for parts,record in self.files.items():
            if record is None:
                continue
            fd,before,data,limit = record
            os.lseek(fd,0,os.SEEK_SET)
            if (before != _file_identity(os.fstat(fd)) or data != self._bytes(fd,limit)
                    or before != _file_identity(os.stat(parts[-1],dir_fd=self.directories[parts[:-1]][0],follow_symlinks=False))):
                raise _Changed

    def close(self):
        for record in self.files.values():
            if record is not None:
                try:os.close(record[0])
                except OSError:pass
        for fd,_ in reversed(list(self.directories.values())):
            try:os.close(fd)
            except OSError:pass


def _documents(sources):
    documents,references = {},{}
    for role,name in (('main','ai-agent.yaml'),('local','ai-agent.local.yaml')):
        data = sources.read('config/'+name,1024*1024)
        def reference(section,owner,field,path,role=role):
            if section=='providers':references[(owner,field)] = (role,path)
        documents[role] = ({'schema_version':1,'source_state':'missing'} if data is None else
                           parse_metadata(data.decode('utf-8'),file_reference=reference))
    fd = sources.directory(('config','contexts'))
    contexts = []
    if fd is not None:
        # The existing bounded native census owns direct-file semantics.
        try:
            selected = _external_paths(sources.root/'config/contexts')
        except _InputsTooLarge:
            raise _TooLarge from None
        if sum(value[5] for value in selected.values())>4*1024*1024:
            raise _TooLarge
        names = set()
        for name in sorted(selected):
            raw = sources.read('config/contexts/'+name,1024*1024)
            if raw is None:
                raise _Changed
            value = parse_external_context_metadata(raw.decode('utf-8'))
            if value['source_state'] == 'too_large':
                raise _TooLarge
            if value['source_state'] != 'observed':
                raise _Unavailable
            if value['context'] is not None:
                context_name = value['context']['name']['value']
                if context_name in names:
                    raise _Unavailable
                names.add(context_name);contexts.append(value['context'])
    documents['external'] = {'schema_version':1,'source_state':'observed','contexts':contexts}
    return {'schema_version':1,**documents},references


def _credential_files(sources, inputs, references, required):
    if len(required)>128:
        raise _TooLarge
    for entry in required:
        key = (entry['provider'],entry['field'])
        if key not in references:
            raise _Unavailable
        role,raw = references[key]
        raw = raw.strip()
        if not raw:
            present = False
        else:
            path = Path(raw)
            if (not path.is_absolute() or any(part in ('.','..') for part in path.parts)
                    or '\x00' in raw or len(raw)>4096):
                raise _Unavailable
            try:relative = path.relative_to(sources.root/'secrets')
            except ValueError:raise _Unavailable from None
            if not relative.parts:
                raise _Unavailable
            data = sources.read('secrets/'+str(relative),64*1024)
            present = bool(data.decode('utf-8').strip()) if data is not None else False
        entries = inputs[role].get('providers',[])
        selected = next(item['fields'] for item in entries if item['name']=={'value':entry['provider']})
        selected[entry['field']] = {'file_state':'present' if present else 'missing'}


def _account_observation(sources, configured_source, canonical, checked_at):
    unavailable = canonical._observation('accounts_unavailable',checked_at,item='accounts')
    try:
        # The configured source must match the qualified 7.x layout. Never
        # replace another configured path with a convenient default or probe it.
        if (configured_source is None or not Path(configured_source).is_absolute()
                or Path(configured_source) != sources.root/'config/users.json'):
            return unavailable
        raw = sources.read('config/users.json',256*1024)
        if raw is None:
            return unavailable
        return canonical.assess_accounts(json.loads(raw),checked_at=checked_at)
    except _TooLarge:
        return canonical._unchecked('input_too_large')
    except _Changed:
        return canonical._unchecked('input_changed')
    except (OSError,ValueError,TypeError,UnicodeError,RecursionError,_Unavailable):
        return unavailable


def _collect_observations(root, database, request_facts, *, checked_at, configured_source=None, engine_profile=None, request_health=None, receipt_context=None):
    """Child-only: one transaction and one bracket for all selected sources."""
    canonical = _canonical()
    def phase(code):
        if engine_profile is not None:
            import sys
            print(code, file=sys.stderr, flush=True)
    result = canonical._observation('config_inputs_unavailable',checked_at)
    accounts = canonical._observation('accounts_unavailable',checked_at,item='accounts')
    sources = connection = family = None
    handles = []
    engine = None
    pending_configuration = None
    engine_independent = False
    identity = {'schema_version':1,'source_state':'unavailable'}
    calls = {'state':'not_observed','reason':'calls_unavailable','checked_at':checked_at,'reachable':False}
    engine_changed = False
    receipt_result = {'receipt_binding':None,'backup':{'state':'not_verified','reason':'unavailable','receipt':None}}
    try:
        phase('sources')
        sources = _Sources(root)
        phase('accounts')
        accounts = _account_observation(sources,configured_source,canonical,checked_at)
        phase("configuration")
        inputs,references = _documents(sources)
        deadline = time.monotonic()+canonical.COLLECTION_SECONDS
        phase("agents_database")
        family = canonical._family_witness(database,handles)
        connection = sqlite3.connect(Path(database).absolute().as_uri()+'?mode=ro',uri=True,timeout=.25,isolation_level=None)
        reason,counts = canonical._agent_rows(connection,deadline)
        if reason not in ('agents_readable','agents_missing'):
            result = canonical._observation(reason,checked_at,counts)
        else:
            agents = canonical._agent_configuration(connection,deadline)
            if engine_profile is not None:
                # Static outcomes remain authoritative without engine facts,
                # even when requirement discovery cannot resolve a route.
                baseline = canonical.assess_configuration({**inputs,'schema_version':2,
                    'environment':{'schema_version':2,'source_state':'observed','process_profile':'engine_container',
                        'process':{},'file':{'schema_version':1,'source_state':'observed',
                            'parser_profile':'python_dotenv_last_binding','values':{}}}},
                    agents,checked_at=checked_at)
                engine_independent = baseline['reason'] in canonical.ENGINE_INDEPENDENT_REASONS
                if engine_independent:
                    result = baseline
            required = canonical.configuration_requirements(inputs,agents)
            if required['source_state']=='too_large':
                raise _TooLarge
            if required['source_state']=='changed':
                raise _Changed
            if required['source_state']!='observed':
                raise _Unavailable
            _credential_files(sources,inputs,references,required['file_fields'])
            names = required['environment_names']
            env = sources.read('.env',256*1024) if names else None
            file = parse_env_presence_metadata('' if env is None else env.decode('utf-8'),names)
            if file['source_state']!='observed':
                raise _Unavailable
            phase("environment")
            if engine_profile is not None:
                # The selected engine is witnessed below in the same final bracket.
                # Admin-process credentials never stand in for engine credentials.
                pending_configuration = (inputs,agents,names,file)
                # Ask the canonical evaluator whether routed blocks need any
                # engine facts. Unused credentials cannot create that dependency.
                baseline = canonical.assess_configuration({**inputs,'schema_version':2,
                    'environment':{'schema_version':2,'source_state':'observed','process_profile':'engine_container',
                        'process':{name:{'state':'unavailable'} for name in names},'file':file}},
                    agents,checked_at=checked_at)
                engine_independent = baseline['reason'] in canonical.ENGINE_INDEPENDENT_REASONS
                if engine_independent:
                    result = baseline
            else:
                process = request_facts(names)
                if (not isinstance(process,dict) or set(process)!=set(names)
                        or any(not valid_fact(value) for value in process.values())):
                    raise _Unavailable
                result = canonical.assess_configuration({**inputs,'schema_version':2,
                    'environment':{'schema_version':2,'source_state':'observed','process_profile':'caller_process',
                                   'process':process,'file':file}},agents,checked_at=checked_at)
    except (_Changed,canonical._ChangedInput):
        result = canonical._unchecked('input_changed')
    except (_TooLarge,canonical._OversizedInput):
        result = canonical._unchecked('input_too_large')
    except (OSError,ValueError,TypeError,KeyError,StopIteration,UnicodeError,sqlite3.Error,_Unavailable,canonical._UnavailableInput):
        pass
    finally:
        if engine_profile is not None and sources is not None:
            from services import upgrade_prep_engine as engine_module
            try:
                phase("engine_selection")
                engine = engine_module.Observer(sources,engine_profile,phase=phase)
                identity = engine.identity
                if pending_configuration is not None and not engine_independent:
                    inputs,agents,names,file = pending_configuration
                    process = engine.credential_presence(names)
                    result = canonical.assess_configuration({**inputs,'schema_version':2,
                        'environment':{'schema_version':2,'source_state':'observed','process_profile':'engine_container',
                                       'process':process,'file':file}},agents,checked_at=checked_at)
                phase("engine_health")
                calls = engine.calls(request_health(),checked_at)
                if receipt_context is not None:
                    from datetime import datetime, timezone
                    from services.upgrade_prep_receipt import collect_current
                    try:
                        phase("receipt_binding")
                        receipt_result = collect_current(sources,engine,receipt_context['source_commit'],
                            receipt_context['tool_identity'],now=datetime.now(timezone.utc))
                    except (OSError,ValueError,TypeError,KeyError,RecursionError,UnicodeError,_Unavailable,_Changed,_TooLarge):
                        pass
            except (engine_module.Changed,_Changed):
                engine_changed = True
            except (engine_module.TooLarge,_TooLarge):
                identity = {'schema_version':1,'source_state':'too_large'}
            except (engine_module.Unavailable,OSError,ValueError,TypeError,KeyError,RecursionError,UnicodeError):
                pass
            if engine is not None:
                try:engine.check()
                except engine_module.Changed:engine_changed = True
                except (engine_module.Unavailable,engine_module.TooLarge,OSError,ValueError,TypeError,KeyError):
                    identity = {'schema_version':1,'source_state':'unavailable'}
                    calls = engine_module.unavailable(checked_at)
                    if pending_configuration is not None and not engine_independent:
                        result = canonical._observation('config_inputs_unavailable',checked_at)
        try:
            phase("final_bracket")
            if sources is not None:sources.check()
            if family is not None:canonical._check_family(database,family,handles)
            if engine_changed:
                # Selected engine credentials are configuration authority too.
                if pending_configuration is not None and not engine_independent:
                    result = canonical._unchecked('input_changed')
                calls = canonical._unchecked('input_changed')
                identity = {'schema_version':1,'source_state':'changed'}
                receipt_result = {'receipt_binding':None,'backup':{'state':'not_verified','reason':'stale_or_changed','receipt':None}}
        except (_Changed,canonical._ChangedInput,OSError):
            result = canonical._unchecked('input_changed')
            accounts = canonical._unchecked('input_changed')
            calls = canonical._unchecked('input_changed')
            identity = {'schema_version':1,'source_state':'changed'}
            receipt_result = {'receipt_binding':None,'backup':{'state':'not_verified','reason':'stale_or_changed','receipt':None}}
        except (_TooLarge,canonical._OversizedInput):
            result = canonical._unchecked('input_too_large')
            accounts = canonical._unchecked('input_too_large')
            calls = canonical._unchecked('input_too_large')
            identity = {'schema_version':1,'source_state':'too_large'}
        except canonical._UnavailableInput:
            result = canonical._observation('config_inputs_unavailable',checked_at)
            accounts = canonical._observation('accounts_unavailable',checked_at,item='accounts')
            # The previously witnessed shared DB family could not be rechecked.
            # No earlier call count or selected identity survives that bracket.
            calls = canonical._observation('calls_unavailable',checked_at,item='active_calls')
            identity = {'schema_version':1,'source_state':'unavailable'}
        finally:
            if connection is not None:connection.close()
            for fd in handles:os.close(fd)
            if sources is not None:sources.close()
    phase('complete')
    observations = {'accounts':accounts,'config_agents':result}
    if engine_profile is not None:
        observations['active_calls'] = calls
        value = {'observations':observations,'engine_identity':identity}
        if receipt_context is not None:
            if identity.get('source_state')!='observed':
                receipt_result = {'receipt_binding':None,'backup':{'state':'not_verified','reason':'unavailable','receipt':None}}
            value.update(receipt_result)
        return value
    return observations


def collect_configuration_observation(root, database, request_facts, *, checked_at):
    return _collect_observations(root,database,request_facts,checked_at=checked_at)['config_agents']


def collect_preparation_observations(root, database, configured_source, request_facts, *, checked_at):
    return _collect_observations(root,database,request_facts,checked_at=checked_at,
                                 configured_source=configured_source)


def _collection_main(argv):
    """Fixed immutable Admin observer; not a route or operator command."""
    import sys
    installed = len(argv)==5 and argv[4]=='--engine-advisory-v1'
    if (len(argv) not in (3,4) and not installed) or _canonical()._timestamp(argv[2]) is None:
        return 2
    signal.signal(signal.SIGALRM,signal.SIG_DFL)
    signal.setitimer(signal.ITIMER_REAL,READ_BUDGET_SECONDS)
    def request(names):
        print(json.dumps({'schema_version':1,'kind':'environment_request','names':names}),flush=True)
        line = sys.stdin.buffer.readline(65537)
        if len(line)>65536 or not line.endswith(b'\n'):
            raise _Unavailable
        value = json.loads(line)
        if (not isinstance(value,dict) or set(value)!={'schema_version','kind','values'}
                or type(value['schema_version']) is not int or value['schema_version']!=1
                or value['kind']!='environment_facts'):
            raise _Unavailable
        return value['values']
    if installed:
        line = sys.stdin.buffer.readline(8193)
        if len(line)>8192 or not line.endswith(b'\n'):return 2
        profile = json.loads(line)
        receipt_context = profile.pop('receipt_context',None)
        if receipt_context is not None and (not isinstance(receipt_context,dict) or set(receipt_context)!={'source_commit','tool_identity'}):return 2
        def health():
            print(json.dumps({'schema_version':1,'kind':'health_process_request'}),flush=True)
            line = sys.stdin.buffer.readline(16385)
            if len(line)>16384 or not line.endswith(b'\n'):raise _Unavailable
            value = json.loads(line)
            if (not isinstance(value,dict) or set(value)!={'schema_version','kind','health_api_token'}
                    or type(value['schema_version']) is not int or value['schema_version']!=1
                    or value['kind']!='health_process_input'):raise _Unavailable
            return value['health_api_token']
        result = _collect_observations(argv[0],argv[1],request,checked_at=argv[2],
                    configured_source=argv[3],engine_profile=profile,request_health=health,receipt_context=receipt_context)
        value = {'schema_version':3,'kind':'observations',**result}
    elif len(argv)==4:
        observations = collect_preparation_observations(argv[0],argv[1],argv[3],request,checked_at=argv[2])
        value = {'schema_version':2,'kind':'observations','observations':observations}
    else:
        observation = collect_configuration_observation(argv[0],argv[1],request,checked_at=argv[2])
        value = {'schema_version':1,'kind':'observation','observation':observation}
    encoded = json.dumps(value,allow_nan=False)
    if len(encoded.encode())>16384:
        return 2
    print(encoded,flush=True)
    return 0
