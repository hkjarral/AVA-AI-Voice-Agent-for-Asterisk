import json

import pytest

from services.config_diff import (MISSING, SECRET, apply_changes, diff, flatten, get_path, has_secret_change,
                                  invert, redact, revision_changes, set_path)


def test_changes_are_reversible_and_field_local():
    a={'agent':{'greeting':'Hi','voice':'v'}, 't':['a','b'], 'old':5}
    b={'agent':{'greeting':'Hey','voice':'v'}, 't':['a','c'], 'added':{}}
    changes=diff(a,b)
    assert changes == [{'path':'added','before':MISSING,'after':{}},
                       {'path':'agent.greeting','before':'Hi','after':'Hey'},
                       {'path':'old','before':5,'after':MISSING}, {'path':'t[1]','before':'b','after':'c'}]
    assert flatten({'a':{'b':[1,{}]}}) == {'a.b[0]':1,'a.b[1]':{}}
    assert apply_changes(a,changes) == b
    assert apply_changes({**b,'other':'kept'},invert(changes)) == {**a,'other':'kept'}
    with pytest.raises(ValueError):
        apply_changes({**b,'added':{'conflict':True}},invert(changes))


def test_literals_paths_types_and_numeric_list_order_roundtrip():
    a={'a.b':{'':[{'x[0]%':{'missing':True}},{'missing':1},{'literal':{'missing':True}}]},'items':list(range(15)),'flag':True}
    b={'a.b':{'':[{'x[0]%':5},None]},'items':list(range(2)),'flag':1}
    changes=json.loads(json.dumps(revision_changes(a,b)))
    assert not has_secret_change(changes)
    path=next(c['path'] for c in changes if '%2E' in c['path'] and '%5B' in c['path'])
    assert any(c['path']=='flag' for c in changes)
    assert apply_changes(a,changes)==b and apply_changes(b,invert(changes))==a
    assert get_path(b,path)==5
    set_path(b,path,'updated')
    assert b['a.b'][''][0]['x[0]%']=='updated'


def test_structural_redaction_parent_replacement_and_inverse():
    v='fixture-private-123456789012345678901234'
    old={'tools':{'look':{'url':'https://example.invalid/'+v,'headers':{'Content-Type':'text/plain','Version':v},'query_params':{'p':v}}},
         'providers':{'p':{'ws_extra_headers':{'Label':v}}},'mcp':{'servers':{'s':{'args':['--token',v],'env':{'REGION':v}}}},
         'group':{'nested':{'service_account_json':{'opaque':v}}},'body_template':'Token '+v,'instructions':'Read basic information.'}
    new={'tools':{'look':{'url':'https://example.invalid/new','headers':{'Content-Type':'text/html'},'query_params':{}}},
         'providers':{},'mcp':{'servers':{'s':{'args':['--ordinary','other']}}},'group':None,'body_template':'replacement','instructions':'Updated basic information.'}
    out=revision_changes(old,new)
    assert v not in json.dumps([out,invert(out)]) and has_secret_change(out)
    by={c['path']:c for c in out}
    assert by['group']['before']==SECRET and by['tools.look.url']['after']==SECRET
    assert by['tools.look.headers.Content-Type']['after']=='text/html' and by['instructions']['after']==new['instructions']
    assert redact(out)==out
    with pytest.raises(ValueError): apply_changes(new,invert(out))


def test_contextless_redaction_protects_parent_and_argument():
    c={'path':'providers.p','before':MISSING,'after':{'api_key':'private'}}
    assert redact([c])==[{**c,'after':SECRET}]
    assert redact([{'path':'mcp.servers.s.args[1]','before':'value','after':'other'}])[0]['after']==SECRET
    assert redact([{'path':'providers.p.api_key','before':'old','after':'new'}])[0]=={'path':'providers.p.api_key','before':SECRET,'after':SECRET}


def test_env_names_and_registered_aliases():
    a={'API_TOKEN':'old','CUSTOM_ALIAS':'opaque','MODEL_URL':'https://public.invalid?model=nova-3'}
    changes=revision_changes({},a,target='env',secret_names={'CUSTOM_ALIAS'})
    assert {c['path']:c['after'] for c in changes}=={'API_TOKEN':SECRET,'CUSTOM_ALIAS':SECRET,'MODEL_URL':a['MODEL_URL']}


def test_normal_command_arguments_stay_reversible():
    a={'args':['--label','first']}; b={'args':['--label','second']}
    out=revision_changes(a,b)
    assert not has_secret_change(out)
    assert apply_changes(a,out)==b and apply_changes(b,invert(out))==a


def test_literal_secret_marker_is_data_for_wire_navigation_and_private_for_history():
    source = {'value': {'secret': True}}
    raw = diff(source, {'value': 'public'})
    assert raw[0]['before'] == {'literal': {'secret': True}}
    assert apply_changes({'value': 'public'}, invert(raw)) == source
    assert has_secret_change(revision_changes(source, {}))


def test_aliases_cannot_change_a_sibling_and_invalid_diffs_are_atomic():
    shared = {'x': 'original'}
    source = {'a': shared, 'b': shared}
    change = {'path': 'a.x', 'before': 'original', 'after': 'new'}
    after = apply_changes(source, [change])
    assert after == {'a': {'x': 'new'}, 'b': {'x': 'original'}} and source['a']['x'] == 'original'
    with pytest.raises(ValueError):
        apply_changes(source,[change, change])
    with pytest.raises(ValueError):
        apply_changes(source,[change, {'path':'a','before':{'x':'original'},'after':{}}])


def test_snapshot_hashes_whole_private_context_and_preserves_public_controls():
    from services.config_diff import state_snapshot
    import hashlib
    import hmac

    values = []
    def fingerprint(raw):
        values.append(raw)
        return hmac.new(b'fixture key', json.dumps(raw,sort_keys=True).encode(), hashlib.sha256).hexdigest()

    token = 'fixture-opaque-private-value-997344'
    command = ['--api-key', token]
    data = {'mcp':{'servers':{'s':{'args':command}}},'api_key':{token:'nested'},
            'private_template': 'Token '+token, 'x.y': {'description':'Collect basic information'}}
    snapshot = state_snapshot(data,target='yaml',secret_digest=fingerprint)
    assert token not in json.dumps(snapshot)
    assert snapshot['x%2Ey.description'] == 'Collect basic information'
    assert all(set(snapshot[path]) == {'secret_hmac'} for path in ['api_key','private_template','mcp.servers.s.args'])
    assert command in values and {token:'nested'} in values
    env = state_snapshot({'PUBLIC_URL':'https://example.invalid/?model=nova-3','CUSTOM':token},target='env',
                         secret_names={'CUSTOM'},secret_digest=fingerprint)
    assert env['PUBLIC_URL'].endswith('model=nova-3') and token not in json.dumps(env)


def test_numeric_mapping_keys_are_stable_through_journal_storage():
    a={'map':{5:'numeric','5':'text',2.5:{'$map':'literal'}},'changed':False}
    b={'map':{5:'new','5':'text',2.5:{'$map':'literal'}},'added':{5:True, '5':'text'}}
    changes=json.loads(json.dumps(revision_changes(a,b)))
    assert apply_changes(a, changes) == b
    assert apply_changes(b, invert(changes)) == a


def test_yaml_native_values_round_trip_without_losing_types():
    import math
    from datetime import date, datetime
    values = {"date": date(2024, 10, 1), "when": datetime.fromisoformat("2024-10-01T20:01:02+00:00"),
              "binary": b"ab", "set": {"a", 4}, "inf": float("inf"), "nan": float("nan"),
              "literal": {"$yaml": ["date", "yesterday"]}, date(2025, 6, 3): [("a", "b")]}
    changes = json.loads(json.dumps(revision_changes({}, values), allow_nan=False))
    restored = apply_changes({}, changes)
    assert math.isnan(restored.pop("nan"))
    assert restored == {key: value for key, value in values.items() if key != "nan"}
    assert revision_changes(values, dict(restored, nan=float("nan"))) == []
