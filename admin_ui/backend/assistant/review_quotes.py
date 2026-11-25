"""Preserve the sender's verified excerpts with the values an operator reviews."""

import re


def checked_quotes(quotes):
    if quotes is None or quotes == {}:
        return {}
    if type(quotes) is not dict or len(quotes) > 64:
        raise ValueError("invalid_operator_quotes")
    from assistant.proposals import _text
    from services.agent_files import _context

    _, hidden = _context()
    total = 0
    for operand, quote in quotes.items():
        if not isinstance(operand, str) or not re.fullmatch(
            r"[a-zA-Z0-9_.]{1,128}", operand
        ):
            raise ValueError("invalid_operator_quotes")
        _text(quote, hidden, limit=65536, check_destinations=False)
        if not quote.strip():
            raise ValueError("invalid_operator_quotes")
        total += len(quote.encode())
    if total > 128 * 1024:
        raise ValueError("invalid_operator_quotes")
    return dict(quotes)


def fields_for_chat(quotes):
    from services.business_profile import _native_name

    return [
        [f"You said ({operand})", _native_name(quote)]
        for operand, quote in sorted(quotes.items())
    ]
