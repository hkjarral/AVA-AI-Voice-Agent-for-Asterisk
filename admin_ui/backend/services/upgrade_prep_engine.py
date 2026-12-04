"""Fixed local Docker observations and an explicitly scoped health advisory.

Raw metadata, credentials and session rows stay in the owned collection child.
No application/store initialization, subprocess, maintenance or record authority.
"""
import hashlib
import http.client
import io
import json
import os
from pathlib import Path
import re
import socket
import stat
import time
from urllib.parse import urlencode


class Unavailable(Exception):
    pass


class Changed(Exception):
    pass


class TooLarge(Exception):
    pass


_HEX = re.compile(r'[a-f0-9]{64}\Z')
_IMAGE = re.compile(r'sha256:[a-f0-9]{64}\Z')
_PROJECT = re.compile(r'[a-z0-9][a-z0-9_-]{0,199}\Z')
_PREFIX = 'com.docker.compose.'


def unavailable(stamp):
    return {'state':'not_observed','reason':'calls_unavailable','checked_at':stamp,'reachable':False}


def _unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise Unavailable
        value[key] = item
    return value


def _decode(raw):
    try:
        return json.loads(raw.decode('utf-8'),object_pairs_hook=_unique)
    except (ValueError,UnicodeError,RecursionError):
        raise Unavailable from None


def parse_stats(status, raw, stamp):
    result = unavailable(stamp)
    try:
        if status != 200 or not isinstance(raw,bytes) or len(raw)>65536:
            return result
        value = _decode(raw)
        if not isinstance(value,dict) or 'error' in value:
            return result
        count = value.get('active_calls')
        if type(count) is not int or not 0<=count<=10000:
            return result
        if any(type(value.get(key)) is not int or value[key]<0
               for key in ('active_playbacks','provider_sessions')):
            return result
        if not isinstance(value.get('sessions'),list) or len(value['sessions'])!=count:
            return result
        return {'state':'pass' if count==0 else 'attention',
                'reason':'calls_idle' if count==0 else 'calls_active','checked_at':stamp,
                'reachable':True,'counts':{'active_calls':count}}
    except (Unavailable,TypeError,OverflowError):
        return result


def _number(value, minimum=0):
    return type(value) is int and value>=minimum


def _clean(path):
    return (isinstance(path,str) and len(path)<=4096 and Path(path).is_absolute()
            and os.path.normpath(path)==path and not any(c in path for c in '\x00\r\n'))


def _env(rows, name):
    if not isinstance(rows,list) or len(rows)>4096 or any(not isinstance(row,str) for row in rows):
        raise Unavailable
    selected = [row.split('=',1)[1] for row in rows
                if isinstance(row,str) and row.startswith(name+'=')]
    if len(selected)>1:
        raise Unavailable
    return (bool(selected), selected[0] if selected else None)


def _expanded_listener_yaml(text, environment):
    """Match engine loader expansion using the inspected engine environment.

    Expansion precedes YAML in the engine, including outside health. Applying
    the actual finite environment here preserves that behavior without treating
    ordinary credential references as unknown or exposing their values.
    """
    if not isinstance(environment, list) or len(environment) > 4096:
        raise Unavailable
    values = {}
    for row in environment:
        if not isinstance(row, str) or '=' not in row:
            raise Unavailable
        key, value = row.split('=', 1)
        if key in values:
            raise Unavailable
        values[key] = value
    parts = []
    copied = 0
    opening = None
    size = 0
    for token in re.finditer(r'\$\{|\}', text):
        if token.group() == '${':
            opening = token.start()
            continue
        if opening is None:
            continue
        body = text[opening + 2:token.start()]
        name, separator, suffix = body.partition(':')
        if name.isascii() and name.isidentifier() and (not separator or suffix and suffix[0] in '-='):
            value = values.get(name)
            replacement = (value or suffix[1:]) if separator else (value if value is not None else text[opening:token.end()])
            fragment = text[copied:opening] + replacement
            size += len(fragment)
            if size > 1024 * 1024:
                raise TooLarge
            parts.append(fragment)
            copied = token.end()
        opening = None
    parts.append(text[copied:])
    expanded = ''.join(parts)
    if len(expanded) > 1024 * 1024:
        raise TooLarge
    expanded_size = len(expanded)
    def simple(match):
        nonlocal expanded_size
        name = match.group(1)
        if name.startswith('{') and name.endswith('}'):
            name = name[1:-1]
        replacement = values.get(name, match.group(0))
        expanded_size += len(replacement) - len(match.group(0))
        if expanded_size > 1024 * 1024:
            raise TooLarge
        return replacement
    expanded = re.sub(r'\$(\w+|\{[^}]*\})', simple, expanded, flags=re.ASCII)
    if len(expanded.encode('utf-8')) > 1024 * 1024:
        raise TooLarge
    return expanded


def listener(sources, environment):
    """Actual engine key presence; unsupported expansion never invents a port."""
    have_host, host = _env(environment,'HEALTH_BIND_HOST')
    have_port, port = _env(environment,'HEALTH_BIND_PORT')
    if not have_host or not have_port:
        import yaml
        from services.upgrade_prep_inputs import _node_budget, _TooLarge as InputTooLarge
        from services.yaml_syntax import _safe_load_no_duplicates
        merged = {}
        for name in ('ai-agent.yaml','ai-agent.local.yaml'):
            raw = sources.read('config/'+name,1024*1024)
            if raw is None:
                if name=='ai-agent.yaml':raise Unavailable
                continue
            text = _expanded_listener_yaml(raw.decode('utf-8'), environment)
            try:
                node = yaml.compose(text,Loader=getattr(yaml,'CSafeLoader',yaml.SafeLoader))
                if node is not None:_node_budget(node)
                document = _safe_load_no_duplicates(text)
            except InputTooLarge:raise TooLarge from None
            except (yaml.YAMLError,RecursionError):raise Unavailable from None
            if document is None:document={}
            if not isinstance(document,dict):raise Unavailable
            if 'health' in document:
                block = document['health']
                if block is None:merged={}
                elif not isinstance(block,dict):raise Unavailable
                else:
                    for key,value in block.items():
                        if value is None:merged.pop(key,None)
                        else:merged[key]=value
        if not have_host:host=merged.get('host','127.0.0.1')
        if not have_port:port=merged.get('port',15000)
    if host not in ('127.0.0.1','0.0.0.0') or type(port) not in (str,int):
        raise Unavailable
    try:
        # The actual method uses int(); unsupported coercions remain unknown.
        if isinstance(port,str) and not re.fullmatch(r'\s*[+-]?[0-9]+\s*',port):raise Unavailable
        port=int(port)
    except (ValueError,OverflowError):raise Unavailable from None
    if not 1<=port<=65535:raise Unavailable
    return port


def _file_env(sources):
    from dotenv import dotenv_values
    raw=sources.read('.env',256*1024)
    return dotenv_values(stream=io.StringIO('' if raw is None else raw.decode('utf-8')),interpolate=False)


def _token(sources, raw_process):
    if raw_process is not None and not isinstance(raw_process,str):raise Unavailable
    if raw_process is not None and len(raw_process.encode('utf-8'))>4096:raise Unavailable
    value = raw_process
    if not value:
        value = _file_env(sources).get('HEALTH_API_TOKEN') or ''
        if '${' in value:raise Unavailable
    if not isinstance(value,str) or len(value.encode('utf-8'))>4096:
        raise Unavailable
    if any(ord(char)<32 or ord(char)>126 for char in value):raise Unavailable
    return value.strip()


class Observer:
    """One fixed local profile; all GETs and raw data remain in this child."""
    def __init__(self, sources, profile):
        keys = {'schema_version','kind','profile','docker_endpoint','self_container_hint',
                'custom_health_url_configured','deadline_monotonic_ns'}
        if (not isinstance(profile,dict) or set(profile)!=keys
                or type(profile['schema_version']) is not int or profile['schema_version']!=1
                or profile['kind']!='engine_profile' or profile['profile']!='admin_container_hostnet_v1'
                or profile['custom_health_url_configured'] is not False
                or type(profile['deadline_monotonic_ns']) is not int):raise Unavailable
        remaining = profile['deadline_monotonic_ns']-time.monotonic_ns()
        if not 0<remaining<=2_000_000_000:raise Unavailable
        endpoint=profile['docker_endpoint'];hint=profile['self_container_hint']
        if (not isinstance(endpoint,str) or not endpoint.startswith('unix:///')
                or '?' in endpoint or '#' in endpoint or not _clean(endpoint[7:])
                or not isinstance(hint,str) or re.fullmatch(r'(?:[a-f0-9]{12}|[a-f0-9]{64})',hint) is None):raise Unavailable
        self.sources,self.path,self.hint,self.deadline = sources,endpoint[7:],hint,profile['deadline_monotonic_ns']
        if os.fstat(sources.directories[()][0]).st_mode&0o002:raise Unavailable
        self.gets,self.bytes=0,0
        self.selected_reads={}
        metadata=os.stat(self.path)
        if not stat.S_ISSOCK(metadata.st_mode):raise Unavailable
        self.socket_identity=(metadata.st_dev,metadata.st_ino,metadata.st_uid,metadata.st_mode)
        if _file_env(sources).get('AI_ENGINE_HEALTH_URL'):
            raise Unavailable
        self.initial=self._snapshot()
        self.port=listener(sources,self.initial.pop('_environment'))
        self.identity={'schema_version':1,'source_state':'observed','profile':profile['profile'],
                     'daemon_id':self.initial['daemon'],'admin_id':self.initial['admin'][0],
                     'engine_id':self.initial['engine'][0],'image_id':self.initial['engine'][1],
                     'engine_pid':self.initial['engine'][2],'engine_started_at':self.initial['engine'][3],
                     'engine_restart_count':self.initial['engine'][4],
                     'selection_fingerprint':hashlib.sha256(json.dumps(self.initial,sort_keys=True,
                         separators=(',',':')).encode()).hexdigest(),
                     'endpoint_port':self.port,'listener_ownership':'not_proved'}

    def _remaining(self):
        value=(self.deadline-time.monotonic_ns())/1e9
        if value<=0:raise Unavailable
        return value

    def _get(self, path):
        self.gets+=1
        if self.gets>16:raise TooLarge
        observer=self
        class Local(http.client.HTTPConnection):
            def connect(self):
                self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
                self.sock.settimeout(observer._remaining())
                self.sock.connect(observer.path)
        connection=Local('localhost',timeout=self._remaining())
        try:
            connection.request('GET',path,headers={'Connection':'close'})
            response=connection.getresponse();raw=response.read(1024*1024+1)
            self.bytes+=len(raw)
            if len(raw)>1024*1024 or self.bytes>8*1024*1024:raise TooLarge
            if response.status!=200:raise Unavailable
            return _decode(raw)
        finally:connection.close()

    def _files(self, raw, host):
        if not isinstance(raw,str) or len(raw)>16384:raise Unavailable
        paths=raw.split(',')
        if not 1<=len(paths)<=16 or len(paths)!=len(set(paths)):raise Unavailable
        selected=[]
        for path in paths:
            if not _clean(path) or not path.startswith(host+'/'):raise Unavailable
            relative=path[len(host)+1:]
            if Path(relative).parts[0] in {'data','models','asterisk_media','secrets','logs','config','src','scripts','.agent'}:raise Unavailable
            data=self.sources.read(relative,2*1024*1024,selected=True)
            if data is None:raise Unavailable
            record=self.sources.files[tuple(Path(relative).parts)]
            if record[1][2]&0o002:raise Unavailable
            for depth in range(len(Path(relative).parts)):
                if self.sources.directories[tuple(Path(relative).parts[:depth])][1][2]&0o002:raise Unavailable
            selected.append(relative)
            self.selected_reads[relative]=len(data)
        if sum(self.selected_reads.values())>8*1024*1024:raise TooLarge
        return selected

    @staticmethod
    def _core(row):
        if (not isinstance(row,dict) or not _HEX.fullmatch(row.get('Id',''))
                or not _IMAGE.fullmatch(row.get('Image',''))):raise Unavailable
        state=row.get('State',{});host=row.get('HostConfig',{})
        if (state.get('Running') is not True or not _number(state.get('Pid'),1)
                or not isinstance(state.get('StartedAt'),str) or not 1<=len(state['StartedAt'])<=64
                or not _number(row.get('RestartCount')) or host.get('NetworkMode')!='host'):raise Unavailable
        return [row['Id'],row['Image'],state['Pid'],state['StartedAt'],row['RestartCount'],'host']

    def _snapshot(self):
        info=self._get('/info')
        if (not isinstance(info,dict) or info.get('OSType')!='linux'
                or not isinstance(info.get('ID'),str) or not 1<=len(info['ID'])<=256
                or 'docker desktop' in str(info.get('OperatingSystem','')).lower()):raise Unavailable
        admin=self._get('/containers/'+self.hint+'/json');admin_core=self._core(admin)
        if admin.get('Config',{}).get('Hostname')!=admin_core[0][:12] or self.hint not in (admin_core[0],admin_core[0][:12]):raise Unavailable
        labels=admin.get('Config',{}).get('Labels',{});host=labels.get(_PREFIX+'project.working_dir');project=labels.get(_PREFIX+'project')
        if not _clean(host) or not isinstance(project,str) or not _PROJECT.fullmatch(project):raise Unavailable
        if labels.get(_PREFIX+'service')!='admin_ui':raise Unavailable
        mounts=[m for m in admin.get('Mounts',[]) if m.get('Destination')==str(self.sources.root)]
        if len(mounts)!=1 or mounts[0].get('Type')!='bind' or mounts[0].get('Source')!=host or mounts[0].get('RW') is not True:raise Unavailable
        rows={}
        for label in (_PREFIX+'project='+project,_PREFIX+'project.working_dir='+host):
            query=urlencode({'all':'1','filters':json.dumps({'label':[label]},separators=(',',':'))})
            found=self._get('/containers/json?'+query)
            if not isinstance(found,list) or len(found)>128:raise Unavailable
            for row in found:
                if not isinstance(row,dict) or not _HEX.fullmatch(row.get('Id','')):raise Unavailable
                if row['Id'] in rows and rows[row['Id']]!=row:raise Changed
                rows[row['Id']]=row
                if len(rows)>128:raise TooLarge
        if admin_core[0] not in rows:raise Unavailable
        if admin['Config']['Labels']!=rows[admin_core[0]].get('Labels'):raise Changed
        expected=None;engines=[];siblings=[]
        for row in rows.values():
            label=row.get('Labels',{})
            if (not isinstance(label,dict) or label.get(_PREFIX+'project')!=project
                    or label.get(_PREFIX+'project.working_dir')!=host):raise Unavailable
            files=self._files(label.get(_PREFIX+'project.config_files'),host)
            env=label.get(_PREFIX+'project.environment_file') or host+'/.env'
            envfiles=self._files(env,host)
            binding=[files,envfiles]
            if expected is not None and binding!=expected:raise Unavailable
            expected=binding
            service=label.get(_PREFIX+'service')
            if not isinstance(service,str) or not service:raise Unavailable
            siblings.append([row['Id'],service,binding])
            if service=='ai_engine':engines.append(row)
        if len(engines)!=1:raise Unavailable
        engine=self._get('/containers/'+engines[0]['Id']+'/json');core=self._core(engine)
        if core[0]!=engines[0]['Id']:raise Unavailable
        engine_labels=engine.get('Config',{}).get('Labels',{})
        if engine_labels!=engines[0]['Labels']:raise Changed
        config_mounts=[m for m in engine.get('Mounts',[]) if m.get('Destination')=='/app/config']
        if len(config_mounts)!=1 or config_mounts[0].get('Type')!='bind' or config_mounts[0].get('Source')!=host+'/config':raise Unavailable
        if any(m.get('Destination','').startswith('/app/config/') for m in engine.get('Mounts',[])):raise Unavailable
        environment=engine.get('Config',{}).get('Env')
        # Only listener scalars participate in this fingerprint, never credentials.
        listener_env={name:_env(environment,name) for name in ('HEALTH_BIND_HOST','HEALTH_BIND_PORT')}
        return {'daemon':info['ID'],'admin':admin_core,'engine':core,'project':project,'host_root':host,
                'siblings':sorted(siblings),'listener_environment':listener_env,'_environment':environment,
                'receipt_runtime':sorted([[row['Id'],row.get('ImageID'),row.get('State'),
                    row.get('Labels',{}).get(_PREFIX+'service'),
                    row.get('Labels',{}).get(_PREFIX+'oneoff')] for row in rows.values()])}

    def check(self):
        metadata=os.stat(self.path)
        if self.socket_identity!=(metadata.st_dev,metadata.st_ino,metadata.st_uid,metadata.st_mode):raise Changed
        now=self._snapshot()
        now.pop('_environment')
        if now!=self.initial:raise Changed

    def calls(self, raw_process_token, stamp):
        try:token=_token(self.sources,raw_process_token)
        except Unavailable:return unavailable(stamp)
        connection=http.client.HTTPConnection('127.0.0.1',self.port,timeout=self._remaining())
        try:
            headers={'Connection':'close'}
            if token:headers['Authorization']='Bearer '+token
            connection.request('GET','/sessions/stats',headers=headers)
            response=connection.getresponse();raw=response.read(65537)
            return parse_stats(response.status,raw,stamp)
        except (OSError,http.client.HTTPException,ValueError):return unavailable(stamp)
        finally:connection.close()


def validate_identity(value):
    if not isinstance(value,dict) or type(value.get('schema_version')) is not int or value['schema_version']!=1:raise ValueError
    if value.get('source_state') in ('unavailable','changed','too_large'):
        if set(value)!={'schema_version','source_state'}:raise ValueError
        return value
    keys={'schema_version','source_state','profile','daemon_id','admin_id','engine_id','image_id','engine_pid',
          'engine_started_at','engine_restart_count','selection_fingerprint','endpoint_port','listener_ownership'}
    if set(value)!=keys or value.get('source_state')!='observed' or value['profile']!='admin_container_hostnet_v1' or value['listener_ownership']!='not_proved':raise ValueError
    for key in ('admin_id','engine_id','selection_fingerprint'):
        if not isinstance(value[key],str) or not _HEX.fullmatch(value[key]):raise ValueError
    if (not isinstance(value['image_id'],str) or not _IMAGE.fullmatch(value['image_id'])
            or not isinstance(value['daemon_id'],str) or not 1<=len(value['daemon_id'])<=256
            or not isinstance(value['engine_started_at'],str) or not 1<=len(value['engine_started_at'])<=64
            or not _number(value['engine_pid'],1) or not _number(value['engine_restart_count'])
            or type(value['endpoint_port']) is not int or not 1<=value['endpoint_port']<=65535):raise ValueError
    return value
