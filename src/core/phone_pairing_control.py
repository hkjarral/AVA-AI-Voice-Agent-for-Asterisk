"""Own-session Admin control uses the existing Admin-to-engine verifier, never a phone grant."""

import asyncio
import hashlib
from aiohttp import web
from . import phone_pairing
from .admin_request_auth import Refused


def observe(*, rotate=False):
    status = (
        phone_pairing.repair_phone_pairing() if rotate else phone_pairing.phone_pairing_status()
    )
    fingerprint = None
    if status == "paired":
        try:
            with phone_pairing.directories(False) as pair:
                fingerprint = hashlib.sha256(
                    phone_pairing.public_bytes(phone_pairing.current(*pair))
                ).hexdigest()
        except (OSError, phone_pairing.PairingUnavailable):
            status = "not_paired"
    return {"status": status, "fingerprint": fingerprint}


def control_handler(engine, *, rotate):
    async def handle(request):
        try:
            raw = await engine._admin_request_verifier.read(request)
        except Refused as exc:
            return web.json_response({"error": exc.code}, status=exc.status)
        if raw != b"{}":
            return web.json_response({"error": "invalid_request"}, status=400)
        result = await asyncio.to_thread(observe, rotate=rotate)
        return web.json_response(result)

    return handle


def register(app, engine):
    app.router.add_post("/phone-pairing/status", control_handler(engine, rotate=False))
    app.router.add_post("/phone-pairing/repair", control_handler(engine, rotate=True))
