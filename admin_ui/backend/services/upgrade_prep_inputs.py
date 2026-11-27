"""Native Admin YAML-to-metadata adapter; no readiness decisions or source writes.

Run parsing in the bounded preparation subprocess before route integration. Only
whitelisted metadata leaves this adapter; prompts and credential values do not.
"""
import json
import re

import yaml
from yaml.nodes import MappingNode, ScalarNode, SequenceNode

MAX_INPUT_BYTES = 1024 * 1024
MAX_METADATA_BYTES = 256 * 1024
MAX_ENTRIES = 1000
_LEGACY = {'yes', 'no', 'on', 'off', 'y', 'n'}
_FIELDS = {
    'providers': {'type':'identifier','enabled':'boolean','use_vertex_ai':'boolean',
                  'api_key':'credential','agent_id':'credential','api_key_env':'environment',
                  'agent_id_env':'environment','api_key_file':'file','agent_id_file':'file',
                  'credentials_path':'file','capabilities':'capabilities','base_url':'endpoint','ws_url':'endpoint'},
    'pipelines': {'provider':'identifier','enabled':'boolean','stt':'identifier','llm':'identifier','tts':'identifier','options':'options'},
    'contexts': {'provider':'identifier','pipeline':'identifier'},
}


class _TooLarge(Exception):
    pass


def _atom(node, kind):
    if not isinstance(node, ScalarNode):
        return {'typing':'ambiguous'}
    if node.tag == 'tag:yaml.org,2002:null':
        return None
    raw = node.value
    if len(raw) > 256:
        return {'typing':'ambiguous'}
    if kind == 'boolean':
        if node.tag == 'tag:yaml.org,2002:bool' and raw.lower() in ('true','false'):
            return {'value':raw.lower() == 'true'}
        return {'typing':'ambiguous'}
    if node.tag != 'tag:yaml.org,2002:str' or not node.style and raw.lower() in _LEGACY:
        return {'typing':'ambiguous'}
    if '${' in raw:
        return {'typing':'ambiguous'}
    pattern = (r'[A-Za-z_][A-Za-z0-9_]{0,127}' if kind == 'environment' else
               r'[\w -]{1,256}' if kind == 'context_name' else r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,127}')
    if not re.fullmatch(pattern,raw):
        return {'typing':'ambiguous'}
    return {'value':raw}


def _credential(node):
    if isinstance(node, ScalarNode) and node.tag == 'tag:yaml.org,2002:null':
        return None
    if not isinstance(node, ScalarNode) or node.tag != 'tag:yaml.org,2002:str':
        return {'typing':'ambiguous'}
    raw = node.value.strip()
    if len(raw) > 16384:
        return {'typing':'ambiguous'}
    # Lexical source metadata only, matching the existing finite reference
    # syntax. Canonical presence/precedence rules consume these booleans later.
    match = re.fullmatch(r'\$\{([A-Za-z_][A-Za-z0-9_]{0,127})(?::[-=]([^}]*))?\}', raw)
    if match:
        return {'environment':match[1], 'default_present':bool(match[2] and match[2].strip())}
    if '$' in raw or not node.style and raw.lower() in _LEGACY:
        return {'typing':'ambiguous'}
    return {'literal_present':bool(raw)}


def _mapping(loader, node):
    if not isinstance(node, MappingNode):
        raise ValueError
    # Native SafeConstructor handles merge/anchor precedence. No replacement
    # parser or hand-written merge expansion is introduced here.
    loader.flatten_mapping(node)
    if len(node.value) > MAX_ENTRIES:
        raise _TooLarge
    return node.value


def _node_budget(node, seen=None, depth=0, budget=None):
    if seen is None:
        seen, budget = set(), [10000]
    budget[0] -= 1
    if budget[0] < 0 or depth > 32:
        raise _TooLarge
    if id(node) in seen:
        return
    seen.add(id(node))
    if isinstance(node,MappingNode):
        children = [child for pair in node.value for child in pair]
    elif isinstance(node,SequenceNode):
        children = node.value
    else:
        children = []
    for child in children:
        _node_budget(child,seen,depth+1,budget)


def _selected_fields(loader, declaration, fields, file_presence):
    selected = {}
    for field, field_node in _mapping(loader,declaration):
        name = field.value if isinstance(field,ScalarNode) else None
        kind = fields.get(name)
        if kind is None:
            continue
        if isinstance(field_node,ScalarNode) and field_node.tag == 'tag:yaml.org,2002:null':
            selected[name] = None
        elif kind == 'credential':
            selected[name] = _credential(field_node)
        elif kind == 'file':
            try:
                state = file_presence(field_node.value) if file_presence and isinstance(field_node,ScalarNode) else 'unknown'
            except (OSError,ValueError):
                state = 'unknown'
            selected[name] = {'file_state':state if state in ('present','missing','unknown') else 'unknown'}
        elif kind == 'endpoint':
            selected[name] = ({'endpoint_configured':bool(field_node.value.strip())}
                if isinstance(field_node,ScalarNode) and field_node.tag == 'tag:yaml.org,2002:str' else {'typing':'ambiguous'})
        elif kind == 'options':
            slots = {}
            option_fields = {key:value for key,value in _FIELDS['providers'].items()
                             if key in ('api_key','api_key_env','api_key_file','credentials_path','base_url','ws_url')}
            for slot, options in _mapping(loader,field_node):
                if slot.value not in ('stt','llm','tts'):
                    continue
                slots[slot.value] = (None if isinstance(options,ScalarNode) and options.tag == 'tag:yaml.org,2002:null'
                                    else _selected_fields(loader,options,option_fields,file_presence))
            selected[name] = slots
        elif kind == 'capabilities':
            if not isinstance(field_node,SequenceNode) or len(field_node.value) > 16:
                selected[name] = {'typing':'ambiguous'}
            else:
                selected[name] = [_atom(child,'identifier') for child in field_node.value]
        else:
            selected[name] = _atom(field_node,kind)
    return selected


def parse_metadata(text, *, file_presence=None):
    result = {'schema_version':1, 'source_state':'invalid'}
    loader = None
    try:
        if not isinstance(text, str):
            return result
        if len(text) > MAX_INPUT_BYTES or len(text.encode()) > MAX_INPUT_BYTES:
            raise _TooLarge
        # Use the actual runtime strict parser first, including duplicates and
        # recursive aliases. Its arbitrary exception text is never returned.
        loader_type = getattr(yaml, 'CSafeLoader', yaml.SafeLoader) if getattr(yaml, '__with_libyaml__', False) else yaml.SafeLoader
        loader = loader_type(text)
        node = loader.get_single_node()
        if node is not None:
            _node_budget(node)
        from api.config import _safe_load_no_duplicates
        value = _safe_load_no_duplicates(text)
        if isinstance(node,ScalarNode) and node.tag == 'tag:yaml.org,2002:null':
            return {'schema_version':1,'source_state':'observed','document_null':True}
        if value is None:
            value = {}
        if not isinstance(value, dict):
            return result
        root = {} if node is None else {key.value:child for key,child in _mapping(loader,node) if isinstance(key,ScalarNode)}
        result = {'schema_version':1, 'source_state':'observed'}
        for field in ('default_provider','active_pipeline'):
            if field in root:
                result[field] = _atom(root[field],'identifier')
        for section, fields in _FIELDS.items():
            if section not in root:
                continue
            section_node = root[section]
            if isinstance(section_node, ScalarNode) and section_node.tag == 'tag:yaml.org,2002:null':
                result[section] = None
                continue
            pairs = _mapping(loader, section_node)
            name_kind = 'context_name' if section == 'contexts' else 'identifier'
            if any(isinstance(_atom(key,name_kind),dict) and _atom(key,name_kind).get('typing') == 'ambiguous'
                   or _atom(key,name_kind) is None for key,_ in pairs):
                result[section] = {'typing':'ambiguous'}
                continue
            entries = []
            for key, declaration in pairs:
                entry = {'name':_atom(key,'context_name' if section == 'contexts' else 'identifier')}
                if isinstance(declaration, ScalarNode) and declaration.tag == 'tag:yaml.org,2002:null':
                    entry['fields'] = None
                elif section == 'pipelines' and isinstance(declaration,ScalarNode):
                    entry['fields'] = {'provider_shorthand':_atom(declaration,'identifier')}
                else:
                    entry['fields'] = _selected_fields(loader,declaration,fields,file_presence)
                entries.append(entry)
            result[section] = sorted(entries,key=lambda entry:json.dumps(entry,sort_keys=True,separators=(',',':'),ensure_ascii=False))
        if len(json.dumps(result,allow_nan=False).encode()) > MAX_METADATA_BYTES:
            raise _TooLarge
        return result
    except _TooLarge:
        return {'schema_version':1,'source_state':'too_large'}
    except Exception:
        return {'schema_version':1,'source_state':'invalid'}
    finally:
        if loader is not None:
            loader.dispose()
