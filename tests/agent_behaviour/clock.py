"""Evaluation clock guard; never freeze signature, lease or monotonic time."""
from datetime import datetime,timezone
import re
import json

FIXED_NOW=datetime(2026,12,3,12,30,tzinfo=timezone.utc)


def assert_prompt_clock(wire):
    from ava_bot.harness import loop,view
    messages=wire.get('messages') or []
    system=[m.get('content','') for m in messages if m.get('role')=='system']
    from services.agent_request_safety import CLASSIFIER_PROMPT,PROPOSALS
    if system and system[0]==CLASSIFIER_PROMPT:
        from services.chat_actions import ACTIONS
        assert set(wire)=={'messages','tools','max_tokens','model_binding','provider'}
        assert wire['tools']==[] and wire['max_tokens']==128
        assert len(messages)==2 and messages[0]=={'role':'system','content':CLASSIFIER_PROMPT}
        assert set(messages[1])=={'role','content'} and messages[1]['role']=='user'
        def unique(pairs):
            out={}
            for key,value in pairs:
                assert key not in out, 'Duplicate classifier projection key'
                out[key]=value
            return out
        try: projection=json.loads(messages[1]['content'],object_pairs_hook=unique)
        except (ValueError,TypeError) as exc: raise AssertionError('Invalid classifier projection') from exc
        assert isinstance(projection,dict) and set(projection)=={'operator_request','allowed_action_classes','offer'}
        assert isinstance(projection['operator_request'],str) and projection['operator_request'].strip()
        allowed=projection['allowed_action_classes']
        assert isinstance(allowed,list) and all(isinstance(name,str) for name in allowed)
        assert allowed==sorted(set(allowed)) and set(allowed)<=set(ACTIONS)|PROPOSALS
        assert projection['offer'] is None  # Recorded offers are not implemented in this protocol.
        return
    # These bounded auxiliary requests make no operational relative-time claim.
    if system and system[0] in (loop.SUBJECT_PROMPT,view.SUMMARY_PROMPT):
        return
    stamps=re.findall(r'The current time is ([^\s]+) \(', '\n'.join(system))
    assert stamps, 'Evaluation answering prompt has no authoritative clock'
    assert all(datetime.fromisoformat(s.replace('Z','+00:00'))==FIXED_NOW for s in stamps), \
        'Evaluation prompt clock differs from seeded/query clock'
