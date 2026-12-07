"""Shared service utilities for the Admin UI backend."""

import sys

from settings import PROJECT_ROOT


# Standalone maintenance commands have no FastAPI bootstrap. Make the mounted
# project sources available there just as they are in the Admin application.
if PROJECT_ROOT not in sys.path:
    sys.path.append(PROJECT_ROOT)
