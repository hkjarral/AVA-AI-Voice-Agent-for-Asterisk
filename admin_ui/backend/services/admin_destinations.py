"""Outbound checks for Admin-selected service endpoints and model downloads.

Keep the logical host for HTTP and TLS, but connect only to numeric addresses
from the validated lookup. Never send credentials through a redirect or proxy.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from urllib.parse import urljoin, urlsplit

import httpx
import urllib3

from services.provider_validation import ProviderValidationError, _check_address, validate_url_shape


def service_id(value: str) -> str:
    if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,254}", value):
        raise ProviderValidationError("Invalid service identifier")
    return value


def ari_base(host: str, port: int, scheme: str) -> str:
    if scheme not in ("http", "https") or not 1 <= port <= 65535:
        raise ProviderValidationError("Invalid ARI scheme or port")
    if ":" in host:
        raw = host[1:-1] if host.startswith("[") and host.endswith("]") else host
        try:
            if "%" in raw:
                raise ValueError
            host = f"[{ipaddress.IPv6Address(raw)}]"
        except ValueError:
            raise ProviderValidationError("Invalid ARI IPv6 address") from None
    elif not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]*", host):
        raise ProviderValidationError("Enter only the ARI hostname or IP address")
    return f"{scheme}://{host}:{port}"


def _addresses(host: str, port: int, *, secure: bool, public_only: bool = False) -> list[str]:
    if host.lower().rstrip(".") in {"metadata.google.internal", "instance-data.ec2.internal"}:
        raise ProviderValidationError("Blocked service address")
    try:
        addresses = [str(ipaddress.ip_address(host))]
    except ValueError:
        try:
            results = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = list(dict.fromkeys(str(ipaddress.ip_address(r[4][0])) for r in results))
        except (OSError, ValueError, UnicodeError):
            raise ProviderValidationError("Cannot resolve service address") from None
    if not addresses:
        raise ProviderValidationError("Cannot resolve service address")
    for addr in addresses:
        local = _check_address(addr)
        if public_only and local:
            raise ProviderValidationError("Redirect to a private model host is not permitted")
        if not local and not secure:
            raise ProviderValidationError("Public services require verified HTTPS")
    return addresses


async def service_get(base: str, path: str, *, auth=None, verify=True, timeout=10.0):
    validate_url_shape(base)
    url = httpx.URL(base.rstrip("/") + path)
    async with asyncio.timeout(timeout) as deadline:
        addresses = await asyncio.wait_for(asyncio.to_thread(
            _addresses, url.host, url.port or (443 if url.scheme == "https" else 80),
            secure=url.scheme == "https" and verify,
        ), 3.0)
        async with httpx.AsyncClient(verify=verify, timeout=timeout, follow_redirects=False, trust_env=False) as client:
            for index, addr in enumerate(addresses):
                remaining = deadline.when() - asyncio.get_running_loop().time()
                connect = max(0.001, remaining / (len(addresses) - index))
                try:
                    return await client.get(
                        url.copy_with(host=addr), headers={"Host": url.netloc.decode("ascii")},
                        extensions={"sni_hostname": url.raw_host.decode("ascii")}, auth=auth,
                        timeout=httpx.Timeout(timeout, connect=connect),
                    )
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    if index == len(addresses) - 1:
                        raise


async def ollama_tags(base: str):
    response = await service_get(base, "/api/tags")
    return response.status_code, response.json().get("models", []) if response.status_code == 200 else []


def model_transfer(url: str, output=None, progress=None) -> int:
    try:
        return _transfer(url, output, progress)
    except ProviderValidationError:
        raise
    except Exception:
        # Transport exceptions may include a signed URL.
        raise ProviderValidationError("Unable to download model from the configured host") from None


def _transfer(url, output, progress) -> int:
    """Stream a model or check its size. Validate every hop, including CDN redirects."""
    for hop in range(6):
        parts = urlsplit(url)
        if (parts.scheme != "https" or parts.fragment or "#" in url
                or any(ord(c) <= 32 or ord(c) == 127 for c in url)):
            raise ProviderValidationError("Model downloads require HTTPS")
        validate_url_shape(url.split("?", 1)[0])
        target = httpx.URL(url)
        host = target.raw_host.decode("ascii")
        port = target.port or 443
        addresses = _addresses(host, port, secure=True, public_only=hop > 0)
        deadline = time.monotonic() + 10
        for index, addr in enumerate(addresses):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ProviderValidationError("Model connection timed out")
            connect = remaining / (len(addresses) - index)
            pool = urllib3.HTTPSConnectionPool(
                addr, port, server_hostname=host, assert_hostname=host,
                cert_reqs="CERT_REQUIRED", timeout=urllib3.Timeout(connect=connect, read=60),
            )
            try:
                try:
                    response = pool.urlopen(
                        "HEAD" if output is None else "GET", target.raw_path.decode("ascii"),
                        headers={"Host": target.netloc.decode("ascii"), "Accept-Encoding": "identity"},
                        redirect=False, retries=False, preload_content=False,
                    )
                except urllib3.exceptions.ConnectTimeoutError:
                    if index + 1 == len(addresses):
                        raise
                    continue
                try:
                    location = response.get_redirect_location()
                    if location:
                        url = urljoin(url, location)
                        break
                    if response.status != 200:
                        raise ProviderValidationError(f"Model host returned HTTP {response.status}")
                    length = int(response.headers.get("Content-Length", "0"))
                    if output is None:
                        return length
                    total = 0
                    for block in response.stream(256 * 1024):
                        output.write(block)
                        total += len(block)
                        if progress:
                            progress(1, total, length)
                    if not total or (length and total != length):
                        raise ProviderValidationError("Incomplete model download")
                    return total
                finally:
                    response.close()
            finally:
                pool.close()
    raise ProviderValidationError("Too many model redirects")
