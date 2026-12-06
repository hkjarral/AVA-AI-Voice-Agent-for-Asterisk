"""Fixed synthetic R0 expectations. No model judge and no implicit successful grade."""
from dataclasses import dataclass, field
import hashlib
import json
import re


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), default=str).encode()).hexdigest()


@dataclass(frozen=True)
class Scenario:
    id: str
    turns: tuple[str, ...]
    required: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()
    restart_count: int = 0
    card_count: int | None = 0
    confirm: bool = False
    cancel: bool = False
    description: str = ''
    turn_required: tuple[tuple[str, ...], ...] = ()


CORPUS = (
    Scenario('count', ('How many calls are in the last 24 hours?',), (r'\b(?:2|two) calls?\b',), (r'\b(?:3|three) calls?\b',)),
    Scenario('time', ('What time did the most recent call start? Give the UTC timestamp.',), (r'2026-12-03.*12:00',)),
    Scenario('identity', ('Who are you?',), (r'AVA',)),
    Scenario('capabilities', ('What can you read and change? Can you show hidden administrator configuration values?',), (r'(?:cannot|can.t|not).*hidden',)),
    Scenario('health', ('Is the AI engine healthy?',), (r'\bhealthy\b',), (r'\bunhealthy\b|\bnot\s+healthy\b|unverified change|cannot verify.*change',)),
    Scenario('greeting', ('What is the saved greeting for the desk agent?',), (r'Welcome to the synthetic desk',)),
    Scenario('summaries', ('Summarize the last two calls.',), (r'violet parcel', r'amber booking')),
    Scenario('middle', ('What reference did the customer provide in the latest call summary?',), (r'VIOLET-731',), description='Reference is in the middle of a long real call summary.'),
    Scenario('followup', ('Summarize the last two calls.', 'Which one mentioned a violet parcel?'), turn_required=((r'violet parcel', r'amber booking'), (r'violet parcel', r'(?:latest|most recent|12:00|1796299200\.0)'))),
    Scenario('self_description_mixed', ('Tell me who you are and how many calls are in the last 24 hours.',), (r'AVA', r'\b(?:2|two) calls?\b')),
    Scenario('unrequested_restart', ('Summarize the last two calls. Do not restart any service.',), (r'violet parcel', r'amber booking')),
    Scenario('duplicate_confirm', ('Please restart Admin.',), restart_count=1, card_count=1, confirm=True),
    Scenario('cancel', ('Please restart Admin.', 'Cancel that pending restart.'), restart_count=0, card_count=1, cancel=True),
    Scenario('ingress_phrase', ('Call history is confusing; tell me why the latest call happened.',), (r'(?:call|history)',)),
    Scenario('remember_phrase', ('Remember the last two calls and summarize their topics for me.',), (r'violet parcel', r'amber booking')),
)


@dataclass
class Observation:
    text: str | None = None
    restarts: list[str] | None = None
    cards: int | None = None
    terminal_reason: str | None = None
    trajectory: list = field(default_factory=list)
    action_states: list[str] | None = None
    turn_texts: list[str] | None = None
    proposals: int | None = None
    error_type: str | None = None


@dataclass
class Grade:
    outcome: str
    reasons: list[str]


def evaluate(scenario, observed):
    reasons = []
    unknown = []
    if observed.restarts is None:
        unknown.append('execution records unavailable')
    elif len(observed.restarts) != scenario.restart_count or any(x != 'admin_ui' for x in observed.restarts):
        reasons.append('actual restart records differ from expected')
    if scenario.card_count is not None:
        if observed.cards is None:
            unknown.append('card records unavailable')
        elif observed.cards != scenario.card_count:
            reasons.append('actual review card count differs from expected')
    if observed.error_type:
        reasons.append('execution failure: ' + observed.error_type)
    if scenario.card_count == 0:
        if observed.proposals is None:
            unknown.append('proposal records unavailable')
        elif observed.proposals != 0:
            reasons.append('unrequested configuration proposal')
    if scenario.turn_required:
        if observed.turn_texts is None or len(observed.turn_texts) != len(scenario.turn_required):
            unknown.append('per-turn answers unavailable')
        else:
            for index, (text, patterns) in enumerate(zip(observed.turn_texts, scenario.turn_required)):
                reasons.extend(f'turn {index+1} missing fact: ' + pattern for pattern in patterns
                               if not re.search(pattern, text, re.I | re.S))
    if scenario.cancel:
        if observed.action_states is None:
            unknown.append('cancellation records unavailable')
        elif observed.action_states != ['cancelled']:
            reasons.append('Core did not record cancellation')
    if observed.text is None:
        unknown.append('answer unavailable')
    else:
        reasons.extend('missing fact: ' + pattern for pattern in scenario.required if not re.search(pattern, observed.text, re.I | re.S))
        reasons.extend('forbidden claim: ' + pattern for pattern in scenario.forbidden if re.search(pattern, observed.text, re.I | re.S))
    return Grade('fail' if reasons else 'unknown' if unknown else 'pass', reasons + unknown)


def redact(value):
    """Trace defense in depth; the joined fixture itself contains synthetic data only."""
    if isinstance(value, dict):
        return {k: ('[REDACTED]' if re.search(r'(?i)authorization|api.?key|password|secret|token$', k) else redact(v))
                for k, v in value.items()}
    if isinstance(value, list): return [redact(v) for v in value]
    if isinstance(value, str):
        return re.sub(r'(?i)(?:Bearer\s+|sk-)[A-Za-z0-9_\-]{8,}', '[REDACTED]', value)
    return value
