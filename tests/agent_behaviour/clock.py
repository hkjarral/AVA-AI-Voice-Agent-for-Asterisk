"""Evaluation clock guard; never freeze signature, lease or monotonic time."""
from datetime import datetime,timezone
import re

FIXED_NOW=datetime(2026,12,3,12,30,tzinfo=timezone.utc)


def assert_prompt_clock(wire):
    from ava_bot.harness import loop,view
    messages=wire.get('messages') or []
    system=[m.get('content','') for m in messages if m.get('role')=='system']
    # These bounded auxiliary requests make no operational relative-time claim.
    if system and system[0] in (loop.SUBJECT_PROMPT,view.SUMMARY_PROMPT):
        return
    stamps=re.findall(r'The current time is ([^\s]+) \(', '\n'.join(system))
    assert stamps, 'Evaluation answering prompt has no authoritative clock'
    assert all(datetime.fromisoformat(s.replace('Z','+00:00'))==FIXED_NOW for s in stamps), \
        'Evaluation prompt clock differs from seeded/query clock'
