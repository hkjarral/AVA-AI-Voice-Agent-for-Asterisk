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
    assert set(fact)=={'state','nonblank','yaml_value'}


def test_missing_optional_yaml_keeps_raw_presence(monkeypatch):
    import builtins
    original=builtins.__import__
    def without_yaml(name,*args,**kwargs):
        if name=='yaml' or name.startswith('yaml.'):
            raise ImportError('synthetic missing optional parser')
        return original(name,*args,**kwargs)
    monkeypatch.setattr(builtins,'__import__',without_yaml)
    assert binding_fact('synthetic-private-key',defined=True)=={'state':'nonempty','nonblank':True,'yaml_value':'unknown'}
