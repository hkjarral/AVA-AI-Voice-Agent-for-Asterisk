"""Decode stored Agent JSON consistently for editor and journal privacy."""
import json
import math

from src.tools.runtime_config import dump_agent_tool_configs
from src.tools.telephony.hangup_policy import dump_agent_hangup_policy

JSON_COLUMNS = ('extra_json', 'mcp_json', 'tools_json', 'tool_configs_json', 'hangup_policy_json')
_POLICY = {"tool_configs_json": dump_agent_tool_configs, "hangup_policy_json": dump_agent_hangup_policy}
INVALID = object()


def _unique(pairs):
    doc = {}
    for key, value in pairs:
        if key in doc:
            raise ValueError('Duplicate JSON key')
        doc[key] = value
    return doc


def _invalid_constant(_):
    raise ValueError('Invalid JSON number')


def _finite_float(text):
    number = float(text)
    if not math.isfinite(number):
        raise ValueError('Non-finite JSON number')
    return number


def decode(text):
    try:
        value = json.loads(text, object_pairs_hook=_unique, parse_constant=_invalid_constant, parse_float=_finite_float)
    except (ValueError, TypeError, RecursionError):
        return INVALID
    return value


def is_opaque(value, column):
    if not isinstance(value, (list, dict)) or (column == 'extra_json' and not isinstance(value, dict)):
        return True
    if column == 'tools_json':
        if isinstance(value, dict):
            # Reconciled legacy contexts also store a map of tool names to settings.
            return not all(isinstance(settings, (dict, bool)) for settings in value.values())
        return not all(isinstance(tool, str) for tool in value)
    if column in _POLICY:
        try:
            _POLICY[column](value)
        except ValueError:
            return True
    return False
