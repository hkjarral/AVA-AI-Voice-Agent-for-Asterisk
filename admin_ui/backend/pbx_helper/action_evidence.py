"""Pure, bounded evidence shared by the helper and private approval cards."""
import re

CHECKED_VERSION = '20.20.1'
VERSION_PATTERN = r'20\.[0-9]{1,3}\.[0-9]{1,3}(?:[-+~][A-Za-z0-9._+~-]{1,40})?'
DISPLAY_VERSION = re.compile(r'[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?:[-+~][A-Za-z0-9._+~-]{1,40})?')
STATES = frozenset({'Down', 'Ring', 'Ringing', 'Up', 'Busy'})
MASK_PATTERN = r'(?:No caller reported|Caller identity withheld|\+[0-9] … [0-9]{4}|… [0-9]{2,4})'


def supported_version(value):
    return isinstance(value, str) and re.fullmatch(VERSION_PATTERN, value) is not None


class InspectionRefused(ValueError):
    def __init__(self, code, version=None):
        super().__init__(code)
        self.observed_version = version if isinstance(version, str) and DISPLAY_VERSION.fullmatch(version) else None


def mask_caller(value):
    if not value:
        return 'No caller reported'
    if not re.fullmatch(r'\+?[0-9 ()-]{3,32}', value):
        return 'Caller identity withheld'
    digits = re.sub('[^0-9]', '', value)
    if len(digits) < 4:
        return 'Caller identity withheld'
    if value.startswith('+') and len(digits) >= 8:
        return '+' + digits[0] + ' … ' + digits[-4:]
    return '… ' + digits[-(4 if len(digits) >= 8 else 2):]


def connected_requires_ack(proof):
    # Concise supplies channel age, not time since answer. Without actual
    # answer-age evidence every Up connection may be a recent conversation.
    return proof['state'] == 'Up'


def risk_confirmation(proof):
    return (f"I understand that {proof['channel']} (call {proof['uniqueid']}, "
            f"{proof['caller_masked']}) is connected; its channel age does not establish "
            "time since answer, and hanging up will end this call.")


def same_hangup(before, after):
    volatile = {'duration_seconds', 'observed_at', 'risk_ack'}
    if {k:v for k,v in before.items() if k not in volatile} != {k:v for k,v in after.items() if k not in volatile}:
        return False
    elapsed = after['observed_at'] - before['observed_at']
    return (0 <= elapsed <= 600
            and abs(after['duration_seconds'] - before['duration_seconds'] - elapsed) <= 2)
