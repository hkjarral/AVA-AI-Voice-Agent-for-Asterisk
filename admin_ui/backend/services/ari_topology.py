"""Advisory ARI topology for status and wizard defaults, never helper authorization."""

import asyncio
import ipaddress
import socket
from pathlib import Path

_HOSTS = Path("/etc/hosts")


def _pinned_loopback(host: str) -> bool:
    # Do not turn a DNS answer alone into a same-host media default. Check all
    # matching aliases, then confirm the resolver agrees in this namespace.
    matched = False
    with _HOSTS.open(encoding="utf-8", errors="replace") as entries:
        for line in entries:
            fields = line.partition("#")[0].lower().split()
            if host.removesuffix(".") in (name.removesuffix(".") for name in fields[1:]):
                if not ipaddress.ip_address(fields[0]).is_loopback:
                    return False
                matched = True
    if not matched:
        return False
    answers = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    return bool(answers) and all(ipaddress.ip_address(row[4][0]).is_loopback for row in answers)


async def is_local_ari(host: str) -> bool:
    host = host.strip().lower()
    if host in ("", "localhost", "localhost.", "[::1]"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    try:
        return await asyncio.wait_for(asyncio.to_thread(_pinned_loopback, host), timeout=1.0)
    except (OSError, ValueError, TimeoutError):
        return False
