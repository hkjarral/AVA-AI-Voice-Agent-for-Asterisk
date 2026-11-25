# SPDX-License-Identifier: Elastic-2.0
"""Facts that a native delivery adapter can establish without exposing message content."""

import re


class DeliveryHeld(ConnectionError):
    """The native message was definitively not submitted or accepted."""


def valid_template(name, language):
    return (
        isinstance(name, str)
        and re.fullmatch(r"[a-z0-9_]{1,128}", name) is not None
        and isinstance(language, str)
        and re.fullmatch(r"[a-z]{2,3}(?:_[A-Z]{2})?", language) is not None
    )
