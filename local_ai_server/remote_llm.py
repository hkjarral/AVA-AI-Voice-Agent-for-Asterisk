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


class _Deadline:
    """Shuts a request's socket down once its deadline passes or its cancel is set.

    A socket timeout bounds each recv only, so a server trickling bytes (status
    line, headers, a chunk header, body) can hold any blocking read for ever; a
    shut-down socket makes that read return at once. The socket is attached once
    connect() returns, so DNS, the TLS handshake and a proxy CONNECT stay bounded
    per recv by the socket timeout only.
    """

    def __init__(self, seconds: float, cancel: Optional[threading.Event] = None):
        self.seconds = seconds
        self.cancel = cancel
        self.deadline = monotonic() + seconds
        self.fired = False
        self._sock: Optional[socket.socket] = None
        self._lock = threading.Lock()
        self._done = threading.Event()
        threading.Thread(target=self._watch, name="remote-llm-deadline", daemon=True).start()

    def extend(self) -> None:
        """Restart the limit (streams: an idle limit, reset on each data line)."""
        self.deadline = monotonic() + self.seconds

    def attach(self, sock: socket.socket) -> None:
        with self._lock:
            self._sock = sock
        if self.fired:
            self._shutdown()

    def _shutdown(self) -> None:
        with self._lock:
            sock = self._sock
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    def _watch(self) -> None:
        while not self._done.wait(0.05):
            if monotonic() > self.deadline or (self.cancel is not None and self.cancel.is_set()):
                self.fired = True
                self._shutdown()
                return

    def close(self) -> None:
        self._done.set()


class _DeadlineHandlerMixin:
    """Hands each new connection's socket to the request's _Deadline."""

    def do_open(self, http_class, req, **http_conn_args):
        deadline = getattr(req, "remote_llm_deadline", None)
        if deadline is not None:
            base = http_class

            class _Connection(base):  # type: ignore[valid-type, misc]
                def connect(self):
                    super().connect()
                    deadline.attach(self.sock)

            http_class = _Connection
        return super().do_open(http_class, req, **http_conn_args)


class _DeadlineHTTPHandler(_DeadlineHandlerMixin, urllib.request.HTTPHandler):
    pass


class _DeadlineHTTPSHandler(_DeadlineHandlerMixin, urllib.request.HTTPSHandler):
    pass


_OPENER = urllib.request.build_opener(_NoRedirect, _DeadlineHTTPHandler, _DeadlineHTTPSHandler)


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

    def _request(
        self,
        path: str,
        body: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
        deadline: Optional[_Deadline] = None,
    ):
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        data = json.dumps(body).encode("utf-8") if body is not None else None
        try:
            # Inside the try: a malformed URL raises ValueError with the URL in its text.
            req = urllib.request.Request(f"{self.base_url}/v1{path}", data=data, headers=headers)
            req.remote_llm_deadline = deadline
            return _OPENER.open(req, timeout=timeout or self.timeout_sec)  # noqa: S310 - operator-configured URL
        except Exception as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()  # release the error response's connection
            if deadline is not None and deadline.fired:
                raise RemoteLLMError(f"remote LLM {path} failed: timed out") from None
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
        return self._fetch_json("/completions", self._body(kwargs, prompt=prompt))

    def _fetch_json(self, path: str, body: Optional[Dict[str, Any]] = None, timeout: Optional[float] = None) -> Any:
        """One request under a total deadline that also covers connect, headers and body."""
        limit = timeout or self.timeout_sec
        deadline = _Deadline(limit)
        try:
            with self._request(path, body, timeout=limit, deadline=deadline) as resp:
                data = b""
                while True:
                    piece = resp.read1(65536)
                    if not piece:
                        break
                    data += piece
                    if len(data) > MAX_JSON_BODY_BYTES:
                        raise RemoteLLMError(f"remote LLM {path} failed: response too large")
                if deadline.fired:
                    raise RemoteLLMError(f"remote LLM {path} failed: timed out")
                return json.loads(data)
        except RemoteLLMError:
            raise
        except Exception as exc:
            reason = "timed out" if deadline.fired else describe_error(exc)
            raise RemoteLLMError(f"remote LLM {path} failed: {reason}") from None
        finally:
            deadline.close()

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
        return self._fetch_json("/chat/completions", body)

    def _stream_chat(
        self, body: Dict[str, Any], cancel_event: Optional[threading.Event] = None
    ) -> Iterator[Dict[str, Any]]:
        # Closing this generator early (barge-in) closes the connection, which
        # makes llama-server stop generating. cancel_event is checked on every
        # received line, and a _Deadline shuts the socket down on a cancel or when
        # no data line has arrived for timeout_sec (keep-alive comments do not
        # count), so neither a silent nor a trickling server holds the read.
        deadline = _Deadline(self.timeout_sec, cancel_event)
        try:
            with self._request("/chat/completions", body, deadline=deadline) as resp:
                while True:
                    try:
                        raw = resp.readline(MAX_STREAM_LINE_BYTES + 1)
                    except Exception:
                        if not deadline.fired:
                            raise
                        raw = b""
                    if cancel_event is not None and cancel_event.is_set():
                        return
                    if not raw:
                        if deadline.fired:
                            raise RemoteLLMError("remote LLM stream failed: timed out")
                        return
                    if len(raw) > MAX_STREAM_LINE_BYTES:
                        raise RemoteLLMError("remote LLM stream failed: line too long")
                    line = raw.decode("utf-8", errors="replace").strip()
                    if not line.startswith("data:"):
                        continue
                    deadline.extend()
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        return
                    chunk = json.loads(payload)
                    if not isinstance(chunk, dict):
                        raise RemoteLLMError("remote LLM stream failed: invalid response")
                    if chunk.get("error") is not None:
                        raise RemoteLLMError("remote LLM stream failed: server error")
                    yield chunk
        except Exception as exc:
            if cancel_event is not None and cancel_event.is_set():
                return  # a barge-in, even before the response headers arrived, ends quietly
            if isinstance(exc, RemoteLLMError):
                raise
            reason = "timed out" if deadline.fired else describe_error(exc)
            raise RemoteLLMError(f"remote LLM stream failed: {reason}") from None
        finally:
            deadline.close()

    def check_health(self) -> Dict[str, Any]:
        """Blocking: ask ``/v1/models`` whether the server is up and serves the model."""
        try:
            listed = self._fetch_json("/models", timeout=min(self.timeout_sec, 3.0))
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
