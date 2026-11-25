"""Best-effort payload-free engine hint after durable call approval.

The hint has no job identity or content and grants no originate right. The
engine's claim scanner remains authoritative and its idle poll survives a lost
hint, unavailable pairing, engine outage, or Admin crash after approval commit.
"""

import httpx

from services.engine_pairing import signed_json_request
from services.pairing_checks import model_loopback_targets


def hint() -> bool:
    try:
        targets = model_loopback_targets("/calling/wake")
        if not targets:
            return False
        target = targets[0]
        body, headers = signed_json_request("POST", target, None)
        with httpx.Client(
            trust_env=False,
            follow_redirects=False,
            timeout=httpx.Timeout(0.5, connect=0.25),
        ) as client:
            # No body is consumed or retained; HTTP acceptance is only a hint,
            # never evidence that a job was claimed, originated or completed.
            with client.stream(
                "POST", target, content=body, headers=headers
            ) as response:
                return response.status_code == 202
    except Exception:
        # Notification failure must never reclassify a committed approval as a
        # failed action or encourage a duplicate call. The idle poll owns retry.
        return False
