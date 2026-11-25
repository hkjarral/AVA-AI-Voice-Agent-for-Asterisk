# SPDX-License-Identifier: Elastic-2.0
"""An import per adapter registers its class without starting a connection."""

from .base import CHANNELS
from . import evolution, fake, slack, telegram  # noqa: F401

__all__ = ["CHANNELS"]
