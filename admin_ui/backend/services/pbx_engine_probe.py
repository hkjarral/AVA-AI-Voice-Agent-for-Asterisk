"""Saved ARI authentication state. The engine probe is the authority on a completed login."""

import asyncio
from typing import Literal

ConnectionStatus = Literal["connected", "rejected", "absent", "unavailable"]


async def probe_saved_ari() -> ConnectionStatus:
    from api.system import _ari_env_settings

    saved = await asyncio.to_thread(_ari_env_settings)
    if not saved.get("username") and not saved.get("password"):
        return "absent"
    # A complete credential pair is not proof of authentication. C2 supplies the
    # engine-side check; unavailable evidence must preserve existing settings.
    return "unavailable"
