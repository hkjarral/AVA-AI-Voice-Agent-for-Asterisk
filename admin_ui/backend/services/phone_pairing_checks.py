"""Own-session phone pairing checks using the existing Admin-to-engine identity."""

import asyncio
from contextlib import closing
import hmac
import json
from pathlib import Path, PurePosixPath

import docker
import httpx
from services.engine_pairing import PairingUnavailable, signed_json_request
from services.pairing_checks import model_loopback_targets
from src.core.admin_request_auth import AdminRequestVerifier, PHONE_PUBLIC_KEY, Refused

PRIVATE = "/var/lib/ava-engine-private"
TRUST = str(PHONE_PUBLIC_KEY.parent)


def _overlaps(source, protected):
    source, protected = PurePosixPath(source), PurePosixPath(protected)
    return source == protected or source in protected.parents or protected in source.parents


def mount_status(rows):
    by_name = {name.lstrip("/"): row for row in rows for name in row.get("Names", ())}
    expected = []
    for service, path, rw in (
        ("ai_engine", PRIVATE, True),
        ("ai_engine", TRUST, True),
        ("admin_ui", TRUST, False),
    ):
        found = [
            m for m in by_name.get(service, {}).get("Mounts", ()) if m.get("Destination") == path
        ]
        if len(found) != 1:
            return "unsafe"
        mount = found[0]
        if (
            mount.get("Type") != "volume"
            or mount.get("RW") is not rw
            or not mount.get("Name")
            or not mount.get("Source")
        ):
            return "unsafe"
        expected.append(mount)
    private, trust, reader = expected
    if (
        private["Name"] == trust["Name"]
        or _overlaps(private["Source"], trust["Source"])
        or (reader["Name"], reader["Source"]) != (trust["Name"], trust["Source"])
    ):
        return "unsafe"
    for row in rows:
        for mount in row.get("Mounts", ()):
            if any(mount is m for m in expected):
                continue
            source = mount.get("Source")
            if mount.get("Name") in {private["Name"], trust["Name"]} or (
                source
                and (
                    _overlaps(source, private["Source"])
                    or (mount.get("RW") is not False and _overlaps(source, trust["Source"]))
                )
            ):
                return "unsafe"
    return "verified"


def observe_mounts():
    if not Path("/.dockerenv").exists():
        return "unverified"
    try:
        with closing(docker.from_env(timeout=2)) as client:
            return mount_status(client.api.containers(all=True))
    except (docker.errors.DockerException, OSError):
        return "unverified"


def public_digest():
    try:
        return AdminRequestVerifier(PHONE_PUBLIC_KEY).public_fingerprint()
    except Refused:
        return None


async def control(url):
    raw, headers = await asyncio.to_thread(signed_json_request, "POST", url, {})
    async with httpx.AsyncClient(timeout=2, trust_env=False, follow_redirects=False) as client:
        async with client.stream("POST", url, content=raw, headers=headers) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes(1024):
                if len(data) + len(chunk) > 1024:
                    raise ValueError
                data.extend(chunk)
            return json.loads(data)


async def check(*, rotate=False):
    path = "/phone-pairing/repair" if rotate else "/phone-pairing/status"
    urls = await asyncio.to_thread(model_loopback_targets, path)
    mounts = await asyncio.to_thread(observe_mounts)
    result = {
        "status": "unavailable",
        "mounts": mounts,
        "topology": "same_host" if urls else "loopback_required",
    }
    if not urls or mounts == "unsafe" or (rotate and mounts != "verified"):
        return result
    try:
        async with asyncio.timeout(5):
            reply = await control(urls[0])
            if not isinstance(reply, dict):
                return result
            if reply.get("status") == "not_paired":
                result["status"] = "not_paired"
            elif reply.get("status") == "paired":
                observed = await asyncio.to_thread(public_digest)
                reported = reply.get("fingerprint")
                result["status"] = (
                    "paired"
                    if (
                        observed
                        and isinstance(reported, str)
                        and len(reported) == 64
                        and reported.isascii()
                        and hmac.compare_digest(observed, reported)
                    )
                    else "not_paired"
                )
    except (PairingUnavailable, OSError, httpx.HTTPError, ValueError, TimeoutError):
        pass
    return result
