import pytest
from services.upgrade_prep_presence import binding_fact
@pytest.mark.parametrize('raw,want', [
 ('null','null'), (' null ','null'), (' ','null'), ('\u00a0null\u00a0','truthy'),
 ('false','falsy'), ('0','falsy'), ('-0','falsy'), ('+0','falsy'), ('[]','falsy'), ('{}','falsy'),
 ("'false'",'truthy'), ("'0'",'truthy'), ("''",'falsy'), ("' '",'blank'),
 ('true','truthy'), ('42','truthy'), ('012','unknown'), ('1.2','unknown'), ('1e3','unknown'),
 ('yes','unknown'), ('on','unknown'), ('[a]','unknown'), ('{a: b}','unknown'),
 ('&a null','unknown'), ('!!str null','unknown'), ('x\ny','unknown'), ('1:20','unknown'),
 ('2026-12-07','unknown'), ('123abc','truthy'), ('0abcd','truthy'),
 ('123e4567-e89b-12d3-a456-426614174000','truthy'),
])
def test_common_scalar_grammar(raw,want):
    fact=binding_fact(raw,defined=True)
    assert fact['yaml_value']==want
    assert fact.get('yaml_null',False)==(want=='null')

@pytest.mark.parametrize('raw', ['x\r', 'x\n', 'x\x00', '\t', '!local null', '!!str null', '&x null', '*x', 'null\n---\nnull', 'null\nx: y', '['*100+']'*100, 'a'*4097])
def test_unproved_scalar_input_is_value_free_unknown(raw):
    fact=binding_fact(raw,defined=True)
    assert fact['yaml_value']=='unknown'
    assert 'yaml_null' not in fact
    assert set(fact)=={'state','nonblank','yaml_value','yaml_quoted_safe'}


def test_missing_optional_yaml_keeps_raw_presence(monkeypatch):
    import builtins
    original=builtins.__import__
    def without_yaml(name,*args,**kwargs):
        if name=='yaml' or name.startswith('yaml.'):
            raise ImportError('synthetic missing optional parser')
        return original(name,*args,**kwargs)
    monkeypatch.setattr(builtins,'__import__',without_yaml)
    assert binding_fact('synthetic-private-key',defined=True)=={'state':'nonempty','nonblank':True,'yaml_value':'unknown','yaml_quoted_safe':True}

@pytest.mark.parametrize('raw', ['$EMPTY', '${SET}', 'ordinary$SET', "'$EMPTY'"])
def test_second_expansion_stays_unknown(raw):
    assert binding_fact(raw,defined=True)['yaml_value']=='unknown'
    assert binding_fact(raw,defined=True)['yaml_quoted_safe'] is False


@pytest.mark.parametrize('raw,safe', [
 ('ordinary-key',True), ('false',True), ('0',True), ('\u00a0null\u00a0',True),
 ('a\tb',True), ('é',True), ('😀',True), ('a'*4096,True),
 ('$EMPTY',False), ('synthetic-private-"broken',False), ("synthetic-private-'broken",False),
 ('a\\b',False), ('a\r',False), ('a\n',False), ('a\x00',False), ('\u2028',False), ('\u2029',False),
 ('\x7f',False), ('\u0085',False), ('\ufffe',False), ('\uffff',False), ('\ud800',False), ('a'*4097,False),
])
def test_literal_safety_in_both_quote_contexts(raw,safe):
    fact=binding_fact(raw,defined=True)
    assert fact['yaml_quoted_safe'] is safe
    if safe:
        import yaml
        for quote in ('"', "'"):
            assert yaml.safe_load('v: '+quote+raw+quote)['v']==raw


@pytest.mark.parametrize('second,value', [('EMPTY',''),('SET','synthetic-private-value')])
def test_actual_loader_second_expansion_is_not_a_scalar_witness(monkeypatch,second,value):
    from src.config.loaders import _expand_env_vars_with_defaults
    import yaml
    monkeypatch.setenv('KEY','$'+second)
    monkeypatch.setenv(second,value)
    expanded=_expand_env_vars_with_defaults('v: ${KEY}')
    assert yaml.safe_load(expanded)['v']==(value or None)
    fact=binding_fact('$'+second,defined=True)
    assert fact['nonblank'] is True
    assert fact['yaml_value']=='unknown'
    assert fact['yaml_quoted_safe'] is False

@pytest.mark.parametrize('flag', [True,False])
def test_optional_quoted_safety_witness_is_strict_boolean(flag):
    from services.upgrade_prep_presence import valid_fact
    assert valid_fact({'state':'nonempty','nonblank':True,'yaml_quoted_safe':flag})
    assert not valid_fact({'state':'empty','yaml_quoted_safe':flag})


@pytest.mark.parametrize('flag', [None,0,1,'true',[],{}])
def test_invalid_quoted_safety_witness_is_rejected(flag):
    from services.upgrade_prep_presence import valid_fact
    assert not valid_fact({'state':'nonempty','nonblank':True,'yaml_quoted_safe':flag})
