"""OpenAI-compatible LLM client that stands in for a llama-cpp-python ``Llama``.

With ``LOCAL_LLM_BACKEND=openai_compatible`` the Local AI Server sends its LLM
requests to an external server (for example llama.cpp ``llama-server``) instead
of loading a GGUF itself. The class mirrors the two ``Llama`` calls the server
uses, ``create_chat_completion`` and ``__call__``, and returns the same
OpenAI-shaped dicts, so every existing LLM path works unchanged.
"""

from __future__ import annotations

import json
import socket
import threading
import urllib.error
import urllib.request
from time import monotonic
from typing import Any, Callable, Dict, Iterator, List, Optional

# Llama keyword arguments that map onto the OpenAI request body.
# repeat_penalty is a llama.cpp extension; other servers ignore it.
_REQUEST_KEYS = ("max_tokens", "stop", "temperature", "top_p", "repeat_penalty")

# A faulty server must not grow memory without bound; both sit far above real payloads.
MAX_STREAM_LINE_BYTES = 1 << 20
MAX_JSON_BODY_BYTES = 16 << 20


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the Bearer token is never sent to another URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401 - urllib hook
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class RemoteLLMError(RuntimeError):
    """A remote LLM request failed; the message never carries raw exception text."""


def describe_error(exc: BaseException) -> str:
    """Bounded, secret-free description of a request failure."""
    if isinstance(exc, urllib.error.HTTPError):
        return f"HTTP {exc.code}"
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timed out"
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timed out"
        if isinstance(reason, ConnectionRefusedError):
            return "connection refused"
        if isinstance(reason, socket.gaierror):
            return "host not found"
        return f"unreachable ({type(reason).__name__})"
    if isinstance(exc, ConnectionError):
        return f"connection error ({type(exc).__name__})"
    if isinstance(exc, (json.JSONDecodeError, UnicodeDecodeError)):
        return "invalid response"
    return type(exc).__name__


def normalize_base_url(raw: str) -> str:
    base = (raw or "").strip().rstrip("/")
    return base[:-3] if base.endswith("/v1") else base


class OpenAICompatibleLLM:
    health_ttl_sec = 10.0

    def __init__(self, base_url: str, model: str = "", api_key: str = "", timeout_sec: float = 20.0):
        self.base_url = normalize_base_url(base_url)
        self.model = (model or "").strip()
        self.api_key = (api_key or "").strip()
        self.timeout_sec = float(timeout_sec)
        self._health: Dict[str, Any] = {"ok": False, "error": "not checked yet"}
        self._health_at = 0.0
        self._health_refreshing = False
        self._health_lock = threading.Lock()
        # One-shot hook run (in the health thread) when the server first answers after a failure.
        self.on_recover: Optional[Callable[[], None]] = None

    def _request(self, path: str, body: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        try:
            # Inside the try: a malformed URL raises ValueError with the URL in its text.
            req = urllib.request.Request(f"{self.base_url}/v1{path}", data=data, headers=headers)
            return _OPENER.open(req, timeout=timeout or self.timeout_sec)  # noqa: S310 - operator-configured URL
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()  # release the error response's connection
            # from None: the original message can contain header values (the API key).
            raise RemoteLLMError(f"remote LLM {path} failed: {describe_error(exc)}") from None

    def _body(self, kwargs: Dict[str, Any], **extra: Any) -> Dict[str, Any]:
        if not self.model:
            # No LOCAL_LLM_MODEL and startup could not list one: discover it now
            # (bounded /models call) rather than send model="".
            self.check_health()
        body: Dict[str, Any] = {"model": self.model}
        body.update({k: kwargs[k] for k in _REQUEST_KEYS if kwargs.get(k) is not None})
        body.update(extra)
        return body

    def __call__(self, prompt: str, **kwargs: Any) -> Dict[str, Any]:
        """Raw-prompt completion (``Llama.__call__``) via ``/v1/completions``."""
        body = self._body(kwargs, prompt=prompt)
        deadline = monotonic() + self.timeout_sec
        with self._request("/completions", body) as resp:
            return self._read_json(resp, "/completions", deadline)

    @staticmethod
    def _read_json(resp: Any, path: str, deadline: float) -> Any:
        # The socket timeout only bounds each read, so a server trickling bytes
        # would hold the caller (and _llm_lock) forever without a total deadline.
        # shortcut: one read may still block up to the socket timeout past the deadline.
        try:
            data = b""
            while True:
                if monotonic() > deadline:
                    raise RemoteLLMError(f"remote LLM {path} failed: timed out")
                piece = resp.read1(65536)
                if not piece:
                    break
                data += piece
                if len(data) > MAX_JSON_BODY_BYTES:
                    raise RemoteLLMError(f"remote LLM {path} failed: response too large")
            return json.loads(data)
        except RemoteLLMError:
            raise
        except Exception as exc:
            raise RemoteLLMError(f"remote LLM {path} failed: {describe_error(exc)}") from None

    def create_chat_completion(
        self,
        messages: List[Dict[str, Any]],
        stream: bool = False,
        cancel_event: Optional[threading.Event] = None,
        **kwargs: Any,
    ):
        body = self._body(kwargs, messages=messages, stream=bool(stream))
        if stream:
            return self._stream_chat(body, cancel_event)
        deadline = monotonic() + self.timeout_sec
        with self._request("/chat/completions", body) as resp:
            return self._read_json(resp, "/chat/completions", deadline)

    def _stream_chat(
        self, body: Dict[str, Any], cancel_event: Optional[threading.Event] = None
    ) -> Iterator[Dict[str, Any]]:
        # Closing this generator early (barge-in) closes the connection, which
        # makes llama-server stop generating. cancel_event is checked on every
        # received line, keep-alive comments included, so a cancel is seen even
        # while the server sends no data; a silent server hits the socket timeout.
        # Without a cancel, keep-alive comments alone end the stream after timeout_sec.
        with self._request("/chat/completions", body) as resp:
            try:
                last_data = monotonic()
                while True:
                    raw = resp.readline(MAX_STREAM_LINE_BYTES + 1)
                    if not raw:
                        return
                    if len(raw) > MAX_STREAM_LINE_BYTES:
                        raise RemoteLLMError("remote LLM stream failed: line too long")
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        if monotonic() - last_data > self.timeout_sec:
                            raise RemoteLLMError("remote LLM stream failed: timed out")
                        continue
                    last_data = monotonic()
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return
                    chunk = json.loads(payload)
                    if not isinstance(chunk, dict):
                        raise RemoteLLMError("remote LLM stream failed: invalid response")
                    if "error" in chunk:
                        raise RemoteLLMError("remote LLM stream failed: server error")
                    yield chunk
            except RemoteLLMError:
                raise
            except Exception as exc:
                raise RemoteLLMError(f"remote LLM stream failed: {describe_error(exc)}") from None

    def check_health(self) -> Dict[str, Any]:
        """Blocking: ask ``/v1/models`` whether the server is up and serves the model."""
        try:
            timeout = min(self.timeout_sec, 3.0)
            deadline = monotonic() + timeout
            with self._request("/models", timeout=timeout) as resp:
                listed = self._read_json(resp, "/models", deadline)
            ids = [str(m.get("id")) for m in (listed.get("data") or []) if isinstance(m, dict) and m.get("id")]
            if not self.model and ids:
                self.model = ids[0]
            if self.model in ids:
                health = {"ok": True, "error": None}
            else:
                health = {"ok": False, "error": f"model '{self.model}' not served (available: {', '.join(ids) or 'none'})"}
        except RemoteLLMError as exc:
            health = {"ok": False, "error": str(exc)}
        except Exception as exc:
            health = {"ok": False, "error": describe_error(exc)}
        with self._health_lock:
            self._health = health
            self._health_at = monotonic()
            self._health_refreshing = False
            on_recover = self.on_recover if health["ok"] else None
            if on_recover:
                self.on_recover = None
        if on_recover:
            # In the background: it may run a full probe request, which must not delay the caller's turn.
            threading.Thread(target=self._run_recover_hook, args=(on_recover,), daemon=True).start()
        return dict(health)

    @staticmethod
    def _run_recover_hook(hook: Callable[[], None]) -> None:
        try:
            hook()
        except Exception:  # pragma: no cover - the hook only refreshes metadata
            pass

    def health(self) -> Dict[str, Any]:
        """Non-blocking: last result, refreshed in the background once it is stale."""
        with self._health_lock:
            stale = monotonic() - self._health_at >= self.health_ttl_sec
            if stale and not self._health_refreshing:
                self._health_refreshing = True
                threading.Thread(target=self.check_health, name="remote-llm-health", daemon=True).start()
            return dict(self._health)
