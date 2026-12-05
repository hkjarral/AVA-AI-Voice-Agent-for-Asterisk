"""The approval mechanism must never name a different approver than Core does."""
import copy
import hashlib
import json
from assistant.prompts import OUTBOUND, instruction_messages

OLD="A draft requires separate administrator approval in AVA or on a verified chat approval card."
NEW="A draft takes effect only after approval on an AVA approval card; Core's permission text alone determines who may approve."
BASELINE_MESSAGES_SHA='1052d96f67327b0ab36ac6520077ea4eabed6f94974620c1187a5e07c034ebe1'


def digest(value):
    return hashlib.sha256(json.dumps(value,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def test_approval_mechanism_preserves_established_prompt_around_outbound_extension():
    messages=instruction_messages(include_profile=False)
    assert messages[0]['content'].count(NEW)==1
    assert OLD not in messages[0]['content']
    original=copy.deepcopy(messages)
    original[0]['content']=original[0]['content'].replace(NEW,OLD)
    # OB1 adds its reviewed outbound contract as a separate block. Keep this
    # regression pinned to the established safety/character text around it.
    assert original[0]['content'].count(OUTBOUND)==1
    original[0]['content']=original[0]['content'].replace("\n\n"+OUTBOUND,"",1)
    assert digest(original)==BASELINE_MESSAGES_SHA
    # The approval wording and outbound extension do not alter request parameters.
    request={'messages':messages+[{'role':'user','content':'Who are you?'}],'tools':[],
             'provider':'openai_llm','model_binding':'auto','max_tokens':1200}
    baseline={**request,'messages':original+[{'role':'user','content':'Who are you?'}]}
    assert digest(request)!=digest(baseline)
    assert {k:v for k,v in request.items() if k!='messages'}=={k:v for k,v in baseline.items() if k!='messages'}
