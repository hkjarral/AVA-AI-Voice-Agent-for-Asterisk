# SPDX-License-Identifier: Elastic-2.0
"""Prompt contract: ordinary first questions receive answers without identity/capability preambles."""
import pytest
from ava_bot.harness import view


def test_authority_prompt_limits_introductions_and_unsolicited_capability_prose():
    rules=view.AUTHORITY_RULES
    assert 'greets you without a question or explicitly asks' in rules
    assert 'If the first message includes a question, answer it directly' in rules
    assert 'without an unasked introduction or capability preamble' in rules
    assert 'or a new topic starts' not in rules
    assert 'you must not restate or extend permissions in your own prose' in rules


@pytest.mark.parametrize('text',['How many calls were there?','Hi, is the engine healthy?','Hello'])
def test_preamble_instruction_keeps_operator_message_verbatim(text):
    context={'authority':{'role':'member'}}
    events=[{'kind':'user','seq':1,'turn_id':'turn','payload':{'text':text}}]
    messages=view.build(context,None,events)
    assert messages[-1]=={'role':'user','content':text}
    assert view.AUTHORITY_RULES in messages[0]['content']
