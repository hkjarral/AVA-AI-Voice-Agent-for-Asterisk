"""Authenticated, same-origin browser-to-engine audio proxy."""

import asyncio
from contextlib import asynccontextmanager
import json
from urllib.parse import urlsplit, urlunsplit

import httpx
from starlette.routing import WebSocketRoute
from starlette.websockets import WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from services.principal import _resolve_session
from services.route_policy import SESSION_APPROVAL, permits, policy
from src.core.browser_test_session import AudioSubject


START_BYTES = 96 * 1024


class AudioUnavailable(Exception):
    pass


class DirectWebSocket(connect):
    def process_redirect(self, exc):
        # The single-use grant belongs only to the loopback endpoint that issued it.
        return exc


async def _resolve(token):
    try:
        principal, user, _ = await asyncio.to_thread(_resolve_session, token)
        if not user.must_change_password and permits(SESSION_APPROVAL, principal, ""):
            return principal
    except Exception:
        pass
    return None


@asynccontextmanager
async def _upstream(subject):
    from services.engine_pairing import signed_json_request
    from services.pairing_checks import model_loopback_targets

    targets = await asyncio.to_thread(model_loopback_targets, "/test/audio/grant")
    if not targets:
        raise AudioUnavailable(
            "Audio tests require Admin and engine on the same host with a loopback engine URL."
        )
    async with httpx.AsyncClient(
        trust_env=False, follow_redirects=False, timeout=httpx.Timeout(5, connect=1)
    ) as client:
        for target in targets:
            raw, headers = await asyncio.to_thread(signed_json_request, "POST", target, subject)
            try:
                async with client.stream("POST", target, content=raw, headers=headers) as response:
                    if response.status_code == 429:
                        raise AudioUnavailable("Two audio tests are already in use. Try again shortly.")
                    if response.status_code != 200:
                        raise AudioUnavailable("The engine could not authorize the audio test.")
                    data = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(data) + len(chunk) > 256:
                            raise AudioUnavailable("Invalid engine grant.")
                        data.extend(chunk)
                    grant = json.loads(data).get("grant")
                    if (
                        not isinstance(grant, str)
                        or not 32 <= len(grant) <= 64
                        or not grant.isascii()
                        or not all(c.isalnum() or c in "-_" for c in grant)
                    ):
                        raise AudioUnavailable("Invalid engine grant.")
            except httpx.ConnectError:
                continue
            parts = urlsplit(target)
            destination = urlunsplit(
                ("wss" if parts.scheme == "https" else "ws", parts.netloc, "/test/audio", "", "")
            )
            async with DirectWebSocket(
                destination,
                proxy=None,
                compression=None,
                max_queue=4,
                max_size=8192,
                open_timeout=3,
                close_timeout=1,
                additional_headers={"Authorization": "Bearer " + grant},
            ) as ws:
                yield ws
            return
    raise AudioUnavailable("The audio test could not connect to the engine.")


async def _proxy(browser, upstream, principal, token):
    async def to_engine():
        await upstream.send('{"type":"start"}')
        while True:
            msg = await browser.receive()
            if msg["type"] == "websocket.disconnect":
                return
            data = msg.get("bytes")
            if isinstance(data, bytes) and 0 < len(data) <= 6400 and len(data) % 2 == 0:
                await upstream.send(data)
            elif msg.get("text") and len(msg["text"]) <= 64 and json.loads(msg["text"]) == {"type": "stop"}:
                await upstream.send('{"type":"stop"}')
                return
            else:
                raise AudioUnavailable("Invalid microphone data.")

    async def to_browser():
        while True:
            frame = await upstream.recv()
            if isinstance(frame, bytes):
                await browser.send_bytes(frame)
            else:
                await browser.send_text(frame)

    async def recheck():
        while True:
            await asyncio.sleep(20)
            current = await _resolve(token)
            if current is None or current.id != principal.id:
                raise AudioUnavailable("The administrator session has ended.")

    tasks = [asyncio.create_task(coro) for coro in (to_engine(), to_browser(), recheck())]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@policy(SESSION_APPROVAL)
async def browser_audio(ws):
    origin = ws.headers.get("origin")
    expected = str(ws.url.replace(scheme="https" if ws.url.scheme == "wss" else "http", path="", query=""))
    if not origin or origin != expected or ws.url.query:
        await ws.close(code=1008)
        return
    await ws.accept()
    try:
        async with asyncio.timeout(5):
            message = await ws.receive_text()
            if len(message.encode("utf-8")) > START_BYTES:
                raise ValueError
            first = json.loads(message)
            if not isinstance(first, dict) or first.pop("type", None) != "start":
                raise ValueError
            token = first.pop("token", None)
            if (
                not isinstance(token, str)
                or not 0 < len(token) <= 8192
                or token.startswith(("avs_", "ava_"))
            ):
                raise ValueError
            principal = await _resolve(token)
            if principal is None:
                raise ValueError
            slug = ws.path_params.get("slug")
            if slug:
                if "agent" in first:
                    raise ValueError
                first["agent"] = {"slug": slug}
            subject = AudioSubject.model_validate(first)
            if not slug and not hasattr(subject.agent, "draft"):
                raise ValueError
        async with asyncio.timeout(310), _upstream(subject.model_dump(exclude_none=True)) as upstream:
            await _proxy(ws, upstream, principal, token)
    except (WebSocketDisconnect, ConnectionClosed):
        pass
    except Exception as exc:
        reason = (
            str(exc)
            if isinstance(exc, AudioUnavailable)
            else "The audio test could not start or the administrator session has ended."
        )
        try:
            await ws.send_json({"type": "error", "reason": reason})
        except (WebSocketDisconnect, RuntimeError):
            pass
    finally:
        try:
            await ws.close()
        except (RuntimeError, WebSocketDisconnect):
            pass


def register(app):
    # The HTTP dependencies take a Request. A WS authenticates the first frame
    # and refreshes its current account grant for the life of the connection.
    for path in ("/api/agents/test/audio", "/api/agents/{slug}/test/audio"):
        app.router.routes.append(WebSocketRoute(path, browser_audio))
