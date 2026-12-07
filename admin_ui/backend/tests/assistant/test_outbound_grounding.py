from types import SimpleNamespace
import pytest
from assistant.draft_grounding import verified_quotes
from services.chat_call_request import quoted_number


def candidate(number='+0044 (020) 1234', message='The work has finished.', verbatim=False):
    return {'name':'call.place','inputs':{'number':number,'message':message,'verbatim':verbatim},
            'operator_quotes':{'name':'Call +0044 (020) 1234','inputs.number':'+0044 (020) 1234',
                               'inputs.message':'explain that the work is complete','inputs.verbatim':'explain that the work is complete'}}


def test_literal_destination_and_natural_message():
    args=candidate()
    words=('Call +0044 (020) 1234 and explain that the work is complete',)
    assert verified_quotes('request_action',args,words,directory=[])
    args['inputs']['number']='44201234'
    assert verified_quotes('request_action',args,words,directory=[]) is None
    args=candidate();args['operator_quotes']['inputs.number']='5559999'
    assert verified_quotes('request_action',args,words,directory=[]) is None


def test_verbatim_message_cannot_be_rephrased():
    args=candidate(verbatim=True)
    words=('Call +0044 (020) 1234 and explain that the work is complete',)
    assert verified_quotes('request_action',args,words,directory=[]) is None
    args['inputs']['message']='explain that the work is complete'
    assert verified_quotes('request_action',args,words,directory=[])


def test_typed_edit_references_must_be_current_core_values(monkeypatch):
    from services import chat_call_flow
    pending={'job_id':'a'*32,'version':3,'content_hash':'b'*64,'field':'greeting'}
    monkeypatch.setattr(chat_call_flow,'pending_edit',lambda *a:pending)
    args={'name':'call.place','inputs':{**pending,'value':'Hello, this is Ava.'},
          'operator_quotes':{'name':'Change the greeting','inputs.value':'greet them warmly'}}
    words=('Change the greeting and greet them warmly',)
    conversation=SimpleNamespace(actor=object(),room='r')
    assert verified_quotes('request_action',args,words,directory=[],conversation=conversation)
    args['inputs']['version']=2
    assert verified_quotes('request_action',args,words,directory=[],conversation=conversation) is None


def test_number_provenance_twenty_digits_and_preserved_prefix():
    assert quoted_number('Call +00123456789012345678','+00123456789012345678')
    assert not quoted_number('Call +00123456789012345678','123456789012345678')
    assert not quoted_number('Call 123456789012345678901','123456789012345678901')
    assert not quoted_number('Call ２７６５','2765')


@pytest.mark.parametrize("changed",["hello world","Hello  WORLD","Hello WORLD ","Hello"])
def test_verbatim_preserves_case_and_spacing(changed):
    words=('Call 7. Say exactly "Hello WORLD"',)
    args={'name':'call.place','inputs':{'number':'7','message':changed,'verbatim':True},
          'operator_quotes':{'name':'Call 7','inputs.number':'7','inputs.message':'Hello WORLD','inputs.verbatim':'Say exactly'}}
    assert verified_quotes('request_action',args,words,directory=[]) is None
    args['inputs']['message']='Hello WORLD'
    assert verified_quotes('request_action',args,words,directory=[])
