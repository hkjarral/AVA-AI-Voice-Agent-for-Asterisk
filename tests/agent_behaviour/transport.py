"""Synthetic-only official OpenAI Chat Completions adapter, without retries."""
import asyncio
import json
import os
from dataclasses import dataclass
from decimal import Decimal
from .budget import BudgetError, money


class TransportError(RuntimeError):
    def __init__(self, message, *, attempt_id=None, metrics=None):
        super().__init__(message)
        self.attempt_id = attempt_id
        self.metrics = metrics or {}


@dataclass(frozen=True)
class Pricing:
    model: str
    input_per_million: str
    output_per_million: str

    def __post_init__(self):
        if not self.model or money(self.input_per_million) <= 0 or money(self.output_per_million) <= 0:
            raise BudgetError('Explicit model and positive verified prices required')

    def cost(self, input_tokens, output_tokens):
        return (Decimal(input_tokens) * money(self.input_per_million) +
                Decimal(output_tokens) * money(self.output_per_million)) / Decimal(1000000)


class OpenAITransport:
    def __init__(self, ledger, pricing, api_key=None, sender=None, timeout=60):
        self.ledger, self.pricing = ledger, pricing
        self._key = api_key
        self._sender = sender or self._send
        self.timeout = timeout

    async def _send(self, payload, api_key):
        import aiohttp
        async with aiohttp.ClientSession() as session:
            async with session.post('https://api.openai.com/v1/chat/completions',
                                    json=payload, headers={'Authorization': 'Bearer ' + api_key},
                                    allow_redirects=False) as response:
                if response.status != 200:
                    raise TransportError('Provider request failed (response body withheld)')
                return await response.json()

    async def complete(self, wire, *, attempt_id, run_id, max_completion_tokens,
                       validator=None):
        if type(max_completion_tokens) is not int or max_completion_tokens <= 0:
            raise TransportError('Positive integer max_completion_tokens required')
        if not isinstance(wire, dict) or not isinstance(wire.get('messages'), list):
            raise TransportError('Wire messages required')
        # Whitelist request fields: no URL overrides, files, audio or remote images.
        if set(wire) - {'messages', 'tools', 'tool_choice', 'parallel_tool_calls', 'temperature', 'reasoning_effort'}:
            raise TransportError('Unsupported synthetic request fields')
        if 'reasoning_effort' in wire and wire['reasoning_effort'] != 'none':
            raise TransportError('Only explicit reasoning_effort none is supported')
        for msg in wire['messages']:
            if not isinstance(msg, dict) or (msg.get('content') is not None and not isinstance(msg['content'], str)):
                raise TransportError('Only synthetic text message content supported')
        if validator is not None:
            validator(wire)
        payload = dict(wire, model=self.pricing.model, max_completion_tokens=max_completion_tokens, service_tier='default')
        encoded = json.dumps(payload, ensure_ascii=True, separators=(',', ':')).encode('utf-8')
        # Deliberately loose byte upper bound, including framing/tool schema overhead.
        # Text-only request: even one token per byte plus framing is below this bound.
        input_bound = 4 * len(encoded) + 4096
        reserve = self.pricing.cost(input_bound, max_completion_tokens)
        key = self._key if self._key is not None else os.environ.get('OPENAI_API_KEY')
        if not key:
            raise TransportError('OPENAI_API_KEY is required')
        self.ledger.reserve(attempt_id, run_id, reserve,
                            {'model': self.pricing.model, 'input_token_bound': input_bound,
                             'max_completion_tokens': max_completion_tokens,
                             'input_per_million': str(self.pricing.input_per_million),
                             'output_per_million': str(self.pricing.output_per_million)})
        metrics = {'requested_model': self.pricing.model, 'reported_model': None,
                   'attempt_id': attempt_id, 'estimated_input_token_bound': input_bound,
                   'reserved_usd': str(reserve), 'reported_usage': None,
                   'accounting': 'reserved_unknown'}
        try:
            result = await asyncio.wait_for(self._sender(payload, key), timeout=self.timeout)
        except asyncio.CancelledError as exc:
            exc.attempt_id, exc.metrics = attempt_id, metrics
            raise  # Full reservation remains durable, including caller cancellation.
        except Exception:
            raise TransportError('Provider request failed; reservation retained',
                                 attempt_id=attempt_id, metrics=metrics) from None
        try:
            if not isinstance(result, dict):
                raise ValueError()
            reported_model = result.get('model')
            if isinstance(reported_model, str) and len(reported_model) <= 128 and key not in reported_model:
                metrics['reported_model'] = reported_model
            raw_usage = result.get('usage')
            usage = {}
            if isinstance(raw_usage, dict):
                for field in ('prompt_tokens', 'completion_tokens', 'total_tokens'):
                    value = raw_usage.get(field)
                    if type(value) is int and value >= 0:
                        usage[field] = value
                for field in ('prompt_tokens_details', 'completion_tokens_details'):
                    details = raw_usage.get(field)
                    if isinstance(details, dict):
                        usage[field] = {name: value for name, value in details.items()
                                        if name in {'cached_tokens', 'reasoning_tokens', 'audio_tokens',
                                                    'accepted_prediction_tokens', 'rejected_prediction_tokens'}
                                        and type(value) is int and value >= 0}
            metrics['reported_usage'] = usage or None
            if 'prompt_tokens' in usage and 'completion_tokens' in usage:
                # Full uncached input and full output include cache/reasoning totals.
                actual = self.pricing.cost(usage['prompt_tokens'], usage['completion_tokens'])
                self.ledger.settle(attempt_id, actual, usage)
                metrics.update(accounting='settled', charged_usd=str(actual))
            message = result['choices'][0]['message']
            if not isinstance(message, dict) or message.get('refusal'):
                raise ValueError()
            text, calls = message.get('content'), message.get('tool_calls', [])
            if not isinstance(text, (str, type(None))) or not isinstance(calls, list) or len(calls) > 12:
                raise ValueError()
            from src.core.assistant_model import _call
            offered = {tool['function']['name'] for tool in wire.get('tools', [])}
            normalized = [_call(call, offered, incoming=False) for call in calls]
            if len({call['id'] for call in normalized}) != len(normalized):
                raise ValueError()
            if key in json.dumps([text, normalized], ensure_ascii=False):
                raise ValueError()
            message = {'role': 'assistant', 'content': text, 'tool_calls': normalized}
        except Exception:
            raise TransportError('Provider returned an invalid message or accounting record',
                                 attempt_id=attempt_id, metrics=metrics) from None
        return {'message': message, 'metrics': metrics}
