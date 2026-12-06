# SPDX-License-Identifier: Elastic-2.0
"""Ed25519 request signing in both directions.

The agent signs its requests to Core with its own key and verifies Core's requests
against the public keys Core publishes in the read-only trust mount. Both directions
use the same wire: METHOD LF PATH LF SHA256(body) LF TIMESTAMP LF NONCE.
"""

from contextlib import ExitStack, contextmanager
import base64
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import threading
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

STATE = Path(os.environ.get("AVA_AGENT_STATE", "/var/lib/ava-bot/harness"))
PRIVATE_MOUNT = Path(os.environ.get("AVA_PRIVATE_MOUNT", "/var/lib/ava-bot"))
PUBLIC = Path("/run/ava-agent-public")
TRUST = Path("/run/ava-agent-trust")
AGENT_PATHS = frozenset(
    "/internal/agent/" + name
    for name in ("bootstrap", "health", "context", "complete", "intent", "tool", "action", "cancel_pending", "reply", "ack", "investigation")
)
SERVER_PATHS = frozenset({"/turn", "/resume", "/cancel", "/revoke", "/health"})
MAX_BODY = 131072
SKEW_S = 60
NONCE_TTL_S = 600
NONCE_CACHE_MAX = 100_000
_TS = re.compile(r"[0-9]{1,12}\.[0-9]{9}")
_HEX32 = re.compile(r"[a-f0-9]{32}")
_HEX16 = re.compile(r"[a-f0-9]{16}")
_SIG = re.compile(r"[a-f0-9]{128}")


class AgentKeyError(RuntimeError):
    def __init__(self):
        super().__init__("agent_key_unavailable")


class Rejected(Exception):
    """A Core-signed request failed verification; the reason is never echoed in detail."""

    def __init__(self, reason, status=401):
        super().__init__(reason)
        self.reason = reason
        self.status = status


def key_id(public_raw):
    return hashlib.sha256(public_raw).hexdigest()[:16]


def fingerprint(public_raw):
    return hashlib.sha256(public_raw).hexdigest()


def wire(method, path, raw, timestamp, nonce):
    digest = hashlib.sha256(raw).hexdigest()
    return f"{method}\n{path}\n{digest}\n{timestamp}\n{nonce}".encode("ascii")


def sign_bytes(seed, method, path, raw, timestamp, nonce, *, paths=AGENT_PATHS):
    if method != "POST" or path not in paths:
        raise ValueError("unsupported_agent_request")
    if (
        not isinstance(raw, bytes)
        or len(raw) > MAX_BODY
        or not _TS.fullmatch(timestamp)
        or not _HEX32.fullmatch(nonce)
    ):
        raise ValueError("invalid_agent_request")
    key = Ed25519PrivateKey.from_private_bytes(seed)
    public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return {
        "Content-Type": "application/json",
        "X-AVA-Signature": key.sign(wire(method, path, raw, timestamp, nonce)).hex(),
        "X-AVA-Key-Id": key_id(public),
        "X-AVA-Timestamp": timestamp,
        "X-AVA-Nonce": nonce,
    }


def now_timestamp(clock=time.time_ns):
    sec, ns = divmod(clock(), 1_000_000_000)
    return f"{sec}.{ns:09d}"


def encode(payload):
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")
    if len(raw) > MAX_BODY:
        raise ValueError("body_too_large")
    return raw


def _mounts():
    """Read mountpoints, per-mount options and filesystem types from Linux."""
    def unescape(value):
        return re.sub(r"\\([0-7]{3})", lambda match: chr(int(match[1], 8)), value)

    try:
        with Path("/proc/self/mountinfo").open(encoding="ascii") as stream:
            entries = []
            for line in stream:
                fields = line.split()
                if len(fields) < 10 or "-" not in fields:
                    continue
                separator = fields.index("-")
                if separator + 3 >= len(fields):
                    continue
                entries.append((Path(unescape(fields[4])), fields[5].split(","), fields[separator + 1]))
            return entries
    except OSError:
        return []


def _mounted_rw(directory):
    matches = [options for path, options, _ in _mounts() if path == directory]
    return bool(matches and "rw" in matches[-1])


def _validate_state_mount(state, public):
    private = PRIVATE_MOUNT
    if not state.is_absolute() or not private.is_absolute() or ".." in state.parts or ".." in private.parts:
        raise AgentKeyError()
    resolved = state.resolve()
    if not resolved.is_relative_to(private) or any(
        resolved.is_relative_to(path.resolve()) for path in (PUBLIC, TRUST, public)
    ):
        raise AgentKeyError()
    mounts = _mounts()
    covering = [(path, options, fs) for path, options, fs in mounts if resolved.is_relative_to(path)]
    if not covering:
        raise AgentKeyError()
    # Reject any intervening mount, even a writable bind mount on the same device.
    path, options, filesystem = max(covering, key=lambda entry: len(entry[0].parts))
    if path != private or "rw" not in options or filesystem in {"tmpfs", "ramfs"}:
        raise AgentKeyError()


def _open_components(path):
    """Open each directory relative to its pinned parent, refusing every symlink."""
    if not path.is_absolute() or ".." in path.parts:
        raise AgentKeyError()
    fd = os.open("/", os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
    try:
        for part in path.parts[1:]:
            child = os.open(part, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
        return fd
    except BaseException:
        os.close(fd)
        raise


def _read_exact(directory, name, mode, size):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != mode
            or st.st_size != size
        ):
            raise AgentKeyError()
        raw = stream.read(size + 1)
        if len(raw) != size:
            raise AgentKeyError()
        return raw


def _write(directory, name, data, mode):
    tmp = f".{name}.tmp"
    try:
        os.unlink(tmp, dir_fd=directory)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600, dir_fd=directory)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fchmod(stream.fileno(), mode)
        os.fsync(stream.fileno())
    os.replace(tmp, name, src_dir_fd=directory, dst_dir_fd=directory)
    os.fsync(directory)


def _public(seed):
    return (
        Ed25519PrivateKey.from_private_bytes(seed)
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )


PUBLIC_FILE = "agent.json"
TRUST_FILE = "keys.json"
KEY_DOC_MAX = 4096


def key_document(public_raw, created_at, not_after=None):
    entry = {"key_id": key_id(public_raw), "public_key": base64.b64encode(public_raw).decode("ascii"), "created_at": created_at}
    if not_after is not None:
        entry["not_after"] = not_after
    return {"keys": [entry]}


def parse_keys(raw, now=None):
    """Keys of a `{"keys":[{key_id, public_key, created_at, not_after?}]}` document.

    An entry is skipped when malformed, when its key id does not match its key, or when
    `not_after` is set and not in the future.
    """
    try:
        doc = json.loads(raw)
    except (ValueError, RecursionError, UnicodeError):
        return {}
    entries = doc.get("keys") if isinstance(doc, dict) else None
    if not isinstance(entries, list):
        return {}
    keys = {}
    for entry in entries[:4]:
        if not isinstance(entry, dict) or not isinstance(entry.get("public_key"), str):
            continue
        try:
            public = base64.b64decode(entry["public_key"], validate=True)
        except ValueError:
            continue
        not_after = entry.get("not_after")
        if (len(public) != 32 or entry.get("key_id") != key_id(public)
                or type(entry.get("created_at")) not in (int, float)
                or (not_after is not None and (type(not_after) not in (int, float) or (now is not None and not_after <= now)))):
            continue
        keys[entry["key_id"]] = public
    return keys


def _read_doc(directory, name, mode):
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(st.st_mode)
            or st.st_nlink != 1
            or st.st_uid != os.geteuid()
            or stat.S_IMODE(st.st_mode) != mode
            or st.st_size > KEY_DOC_MAX
        ):
            raise AgentKeyError()
        return stream.read(KEY_DOC_MAX + 1)


class AgentKey:
    """The agent's own identity: `agent.key` (0600) private, `agent.json` (0644) public."""

    def __init__(self, *, state=STATE, public=PUBLIC, clock=time.time):
        self.state = Path(state)
        self.public = Path(public)
        self._clock = clock

    @contextmanager
    def _open(self, exclusive):
        try:
            _validate_state_mount(self.state, self.public)
            if self.public == PUBLIC and not _mounted_rw(self.public):
                raise AgentKeyError()
            with ExitStack() as stack:

                def directory(path):
                    fd = _open_components(path)
                    stack.callback(os.close, fd)
                    return fd, os.fstat(fd)

                state, private_info = directory(self.state)
                public, public_info = directory(self.public)
                if (
                    os.path.samestat(private_info, public_info)
                    or private_info.st_uid != os.geteuid()
                    or public_info.st_uid != os.geteuid()
                    or stat.S_IMODE(private_info.st_mode) != 0o700
                    or public_info.st_mode & 0o022
                ):
                    raise AgentKeyError()
                fcntl.flock(state, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                yield state, public
        except OSError:
            raise AgentKeyError() from None

    @staticmethod
    def _published(public):
        raw = _read_doc(public, PUBLIC_FILE, 0o644)
        if raw is None:
            return None
        keys = parse_keys(raw)
        if len(keys) != 1:
            raise AgentKeyError()
        return next(iter(keys.values()))

    def ensure(self):
        """Create the key on first start; reopen it afterwards. A mismatched pair is refused."""
        with self._open(True) as (state, public):
            live = _read_exact(state, "agent.key", 0o600, 32)
            exposed = self._published(public)
            if live is not None and exposed == _public(live):
                return fingerprint(exposed)
            if live is None and exposed is None:
                live = Ed25519PrivateKey.generate().private_bytes(
                    serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption()
                )
                _write(state, "agent.key", live, 0o600)
            elif live is None:
                # A public key without its private half cannot be trusted or reused.
                raise AgentKeyError()
            doc = key_document(_public(live), int(self._clock()))
            _write(public, PUBLIC_FILE, json.dumps(doc, separators=(",", ":")).encode("ascii"), 0o644)
            return fingerprint(_public(live))

    def _seed(self, state, public):
        seed = _read_exact(state, "agent.key", 0o600, 32)
        if seed is None or _public(seed) != self._published(public):
            raise AgentKeyError()
        return seed

    def fingerprint(self):
        with self._open(False) as (state, public):
            return fingerprint(_public(self._seed(state, public)))

    def signed_json(self, method, path, payload, *, nonce=None, timestamp=None):
        raw = encode(payload)
        with self._open(False) as (state, public):
            seed = self._seed(state, public)
            headers = sign_bytes(
                seed, method, path, raw, timestamp or now_timestamp(), nonce or secrets.token_hex(16)
            )
        return raw, headers


class TrustStore:
    """Core's agent-command public keys from `keys.json` in the read-only trust mount.

    Core writes one key, or two during rotation, and rewrites the file atomically. A key
    is accepted only while its `not_after` is absent or in the future.
    """

    def __init__(self, directory=TRUST, *, clock=time.time):
        self.directory = Path(directory)
        self._clock = clock

    def keys(self):
        try:
            fd = os.open(self.directory, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        except OSError:
            return {}
        try:
            if os.fstat(fd).st_mode & 0o002:
                return {}
            try:
                kfd = os.open(TRUST_FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
            except OSError:
                return {}
            with os.fdopen(kfd, "rb") as stream:
                st = os.fstat(stream.fileno())
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_mode & 0o022 or st.st_size > KEY_DOC_MAX:
                    return {}
                raw = stream.read(KEY_DOC_MAX + 1)
        finally:
            os.close(fd)
        return {kid: Ed25519PublicKey.from_public_bytes(pub) for kid, pub in parse_keys(raw, self._clock()).items()}


class RequestVerifier:
    """Verify one Core-signed POST: path set, no query, size, skew, key, signature, nonce."""

    def __init__(self, trust, *, paths=SERVER_PATHS, clock=time.time):
        self._trust = trust
        self._paths = paths
        self._clock = clock
        self._nonces = {}
        self._lock = threading.Lock()

    def verify(self, method, path, query, headers, raw):
        if method != "POST":
            raise Rejected("method", 405)
        if path not in self._paths:
            raise Rejected("path", 404)
        if query:
            raise Rejected("query", 400)
        if (headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
            raise Rejected("content_type", 415)
        if not isinstance(raw, bytes) or len(raw) > MAX_BODY:
            raise Rejected("too_large", 413)
        signature = headers.get("X-AVA-Signature") or ""
        kid = headers.get("X-AVA-Key-Id") or ""
        timestamp = headers.get("X-AVA-Timestamp") or ""
        nonce = headers.get("X-AVA-Nonce") or ""
        if not (_SIG.fullmatch(signature) and _HEX16.fullmatch(kid) and _TS.fullmatch(timestamp) and _HEX32.fullmatch(nonce)):
            raise Rejected("headers")
        now = self._clock()
        if abs(now - float(timestamp)) > SKEW_S:
            raise Rejected("skew")
        key = self._trust.keys().get(kid)
        if key is None:
            raise Rejected("key")
        try:
            key.verify(bytes.fromhex(signature), wire(method, path, raw, timestamp, nonce))
        except InvalidSignature:
            raise Rejected("signature") from None
        with self._lock:
            if len(self._nonces) > NONCE_CACHE_MAX // 2:
                for item, expiry in list(self._nonces.items()):
                    if expiry <= now:
                        del self._nonces[item]
            if len(self._nonces) >= NONCE_CACHE_MAX:
                raise Rejected("busy", 503)
            entry = (kid, nonce)
            if self._nonces.get(entry, 0) > now:
                raise Rejected("replay")
            self._nonces[entry] = now + NONCE_TTL_S
        return kid
