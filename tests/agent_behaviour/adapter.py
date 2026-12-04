"""Explicit opt-in glue; importing this module never reads credentials or sends requests."""
import os
import uuid
from .budget import BudgetLedger
from .transport import OpenAITransport, Pricing

_transport = None
_sequence = 0


async def complete(wire, *, scenario, trial):
    global _transport, _sequence
    from src.core.assistant_model import _validate
    _validate(wire)
    if _transport is None:
        # Required explicit settings prevent an accidental default model or fresh ledger.
        ledger = BudgetLedger(os.environ['AVA_BASELINE_LEDGER'], global_cap='20',
                              run_cap=os.environ['AVA_BASELINE_RUN_CAP'])
        pricing = Pricing(os.environ['AVA_BASELINE_MODEL'], os.environ['AVA_BASELINE_INPUT_PRICE'],
                          os.environ['AVA_BASELINE_OUTPUT_PRICE'])
        _transport = OpenAITransport(ledger, pricing)
    _sequence += 1
    result = await _transport.complete(dict({k:wire[k] for k in ('messages','tools') if k in wire}, reasoning_effort='none'),
        attempt_id=f'{os.environ["AVA_BASELINE_RUN_ID"]}:{scenario}:{trial}:{_sequence}:{uuid.uuid4().hex}',
        run_id=os.environ['AVA_BASELINE_RUN_ID'], max_completion_tokens=wire.get('max_tokens', 1024))
    # Provider output is normalized through the production engine parser.
    from src.core.assistant_model import _call
    offered = {t['function']['name'] for t in wire.get('tools', [])}
    result['message']['tool_calls'] = [_call(c, offered, incoming=False)
                                      for c in result['message'].get('tool_calls') or []]
    return result
