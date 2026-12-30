from services.route_policy import AUTHENTICATED, PUBLIC, policy
import os
import asyncio
import logging
import sqlite3
from pathlib import Path
import json
import secrets
import hmac
from services.accounts import AccountStore, ROLE_CAPABILITIES
from services.principal import named_user, session
from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordBearer, OAuth2PasswordRequestForm
from pydantic import BaseModel, Field
from passlib.context import CryptContext
import jwt
from services.fs import atomic_write_text
from services.proxy_peer import raw_http_peer
from services.login_throttle import LoginThrottle, client_address, login_label, known_login_origin, remember_login_origin
from settings import USERS_PATH

# Paths exempt from the must_change_password 403 gate (router mounted at prefix="/api/auth" in main.py)
_EXEMPT_PATHS = {"/api/auth/change-password", "/api/auth/me"}

# Configuration
DEFAULT_DEV_SECRET = "dev-secret-key-change-in-prod"
PLACEHOLDER_SECRETS = {
    "",
    "change-me-please",
    "changeme",
    DEFAULT_DEV_SECRET,
}

_raw_secret = (os.getenv("JWT_SECRET", "") or "").strip()
SECRET_KEY = _raw_secret or DEFAULT_DEV_SECRET
USING_PLACEHOLDER_SECRET = SECRET_KEY in PLACEHOLDER_SECRETS
ALGORITHM = "HS256"
ACCESS_TOKEN_EXPIRE_MINUTES = 60 * 24  # 24 hours

# Password hashing
pwd_context = CryptContext(schemes=["pbkdf2_sha256"], deprecated="auto")
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/auth/login")

from services.private_inputs import PrivateInputRoute
router = APIRouter(route_class=PrivateInputRoute)
_pair_throttle = LoginThrottle()
_username_throttle = LoginThrottle(max_failures=20, capacity=None)
_unregistered_throttle = LoginThrottle(max_failures=20)
_known_pair_throttle = LoginThrottle(capacity=None)
_account_guards = tuple(asyncio.Lock() for _ in range(64))
_export_throttle = LoginThrottle()
# Serialize attempts from each origin across the asynchronous hash verification.
_login_guards = tuple(asyncio.Lock() for _ in range(64))
_export_guards = tuple(asyncio.Lock() for _ in range(64))
_delay_login = asyncio.sleep
_dummy_password_hash = pwd_context.hash(secrets.token_urlsafe())
_address_throttle = LoginThrottle(max_failures=30)

class Token(BaseModel):
    access_token: str
    token_type: str
    must_change_password: bool = False

class TokenData(BaseModel):
    username: Optional[str] = None

class User(BaseModel):
    username: str
    role: str = "admin"
    capabilities: list[str] = Field(default_factory=lambda: sorted(ROLE_CAPABILITIES["admin"]))
    is_recovery: bool = True
    disabled: Optional[bool] = None
    must_change_password: Optional[bool] = False


class SessionInfo(User):
    api_docs_enabled: bool


class UserInDB(User):
    previous_sessions_revoked: bool = False
    hashed_password: str
    account_id: str = "recovery"
    token_version: int = 0
    session_generation: str = ""
    must_change_password: Optional[bool] = False

class ChangePasswordRequest(BaseModel):
    old_password: str
    new_password: str = Field(min_length=10, max_length=1024)

# --- Helper Functions ---

def get_password_hash(password):
    return pwd_context.hash(password)

def verify_password(plain_password, hashed_password):
    return pwd_context.verify(plain_password, hashed_password)

# Durable, root-only copy of the one-time admin password (LOW-U2). Stdout/log
# output can be rotated or forwarded away, locking the operator out; this file is
# the recoverable copy. Lives next to users.json under config/ (a gitignored data dir).
FIRST_RUN_PASSWORD_PATH = os.path.join(os.path.dirname(USERS_PATH), ".first-run-password")

def _write_first_run_password_file(password: str) -> None:
    """Write the one-time admin password to a 0600 file. Best-effort; never raises.

    Only called on the first-run/rotation path, so the file exists only while a
    one-time password is outstanding (the operator deletes it after changing it).
    """
    try:
        # O_CREAT|O_TRUNC with mode 0o600 so the file is owner-only from creation.
        # The mode arg is ignored for an existing file, so fchmod the fd to 0o600
        # BEFORE writing — closing the window where an existing wider-perm file is
        # truncated/written before perms are tightened. O_NOFOLLOW refuses to
        # follow a symlink planted at the path.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
        flags |= getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(
            FIRST_RUN_PASSWORD_PATH,
            flags,
            0o600,
        )
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(
                f"{password}\n"
                "One-time admin password — change it at first login, then delete this file.\n"
            )
    except Exception:
        # Stdout/log message remains the primary channel; the file is a bonus.
        pass

def ensure_default_user() -> "str | None":
    """Create or rotate the initial admin user with a random one-time password.

    Returns the plaintext password whenever it (re)generated one, else None.

    Fresh install (no users.json):
        Creates config/users.json atomically at mode 0o600 with a random
        secrets.token_urlsafe(16) password and must_change_password=True.

    Upgraded install (users.json exists but admin/admin still works):
        Rotates the password to a new random value and sets must_change_password=True,
        so legacy defaults cannot be exploited on upgraded installs.

    Already secured (users.json exists and admin/admin does not verify):
        Returns None — no action.
    """
    os.makedirs(os.path.dirname(USERS_PATH), exist_ok=True)

    # --- Fresh install path: create atomically so concurrent first-run processes
    # cannot race and the file lands at mode 0o600 in one syscall.
    try:
        fd = os.open(USERS_PATH, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        # File exists — fall through to the upgrade-rotation check below.
        pass
    else:
        password = secrets.token_urlsafe(16)
        users = {
            "admin": {
                "username": "admin",
                "hashed_password": get_password_hash(password),
                "disabled": False,
                "must_change_password": True,
            }
        }
        with os.fdopen(fd, "w") as f:
            json.dump(users, f, indent=2)
        _write_first_run_password_file(password)
        return password

    # --- Existing-file path: rotate if the legacy admin/admin default is still in place.
    users, available = read_login_directory()
    if not available:
        logging.getLogger(__name__).error("Host recovery credentials are unreadable; repair users.json to restore recovery login.")
        return None

    admin = users.get("admin", {})
    if isinstance(admin, dict) and admin.get("hashed_password") and _recovery_password_matches("admin", admin["hashed_password"]):
        # Legacy default still active — regenerate and save.
        password = secrets.token_urlsafe(16)
        admin["hashed_password"] = get_password_hash(password)
        admin["must_change_password"] = True
        admin["previous_sessions_revoked"] = True
        users["admin"] = admin
        with open(USERS_PATH, "w") as f:
            json.dump(users, f, indent=2)
        _write_first_run_password_file(password)
        return password

    return None


def load_users():
    """Load users from the users file.

    If the file does not yet exist, ensure_default_user() must be called first
    (main.py does this at startup). Callers that reach here before startup
    completes get an empty dict, which causes a 401 rather than a crash.
    """
    if not os.path.exists(USERS_PATH):
        return {}

    with open(USERS_PATH, "r") as f:
        users = json.load(f)
    if not isinstance(users, dict):
        raise ValueError('Invalid recovery directory')
    return users


def read_login_directory():
    try:
        return load_users(), True
    except (OSError, ValueError):
        return {}, False


def _recovery_password_matches(password, digest):
    try:
        return verify_password(password, digest)
    except (TypeError, ValueError):
        return False


def recovery_password_version(name, digest):
    return hmac.new(SECRET_KEY.encode(), ('recovery-password\0' + name + '\0' + digest).encode(), 'sha256').hexdigest()


def remember_recovery_versions():
    users, available = read_login_directory()
    if available:
        for name, entry in users.items():
            if isinstance(entry,dict) and isinstance(entry.get('hashed_password'),str):
                AccountStore().accept_legacy_version(name, recovery_password_version(name,entry['hashed_password']))


def save_users(users):
    os.makedirs(os.path.dirname(USERS_PATH), exist_ok=True)
    atomic_write_text(os.path.realpath(USERS_PATH), json.dumps(users, indent=2), preserve_owner=True)

_RECOVERY_DIRECTORY_ERROR = "Host recovery credentials are unreadable. Repair users.json."


def _recovery_user(users: dict, username: str):
    if username in users:
        try:
            return UserInDB(**users[username])
        except (ValueError,TypeError):
            raise HTTPException(503, _RECOVERY_DIRECTORY_ERROR) from None
    return None


def get_user(username: str):
    users, available = read_login_directory()
    if not available:
        raise HTTPException(503, _RECOVERY_DIRECTORY_ERROR)
    return _recovery_user(users, username)

def create_access_token(data: dict, expires_delta: Optional[timedelta] = None):
    to_encode = data.copy()
    if expires_delta:
        expire = datetime.utcnow() + expires_delta
    else:
        expire = datetime.utcnow() + timedelta(minutes=15)
    to_encode.update({"exp": expire, "jti": secrets.token_hex(16)})
    encoded_jwt = jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)
    return encoded_jwt

async def get_current_user(request: Request, token: str = Depends(oauth2_scheme)):
    principal, user = await session(request, token)
    if (not principal.is_admin and request.url.path not in _EXEMPT_PATHS
            and not getattr(request.state, "ava_policy_admitted", False)):
        raise HTTPException(403, "Administrator access required")
    return user


async def config_actor_dependency(user=Depends(get_current_user)):
    from services.config_actor import actor_from_user, actor_scope

    with actor_scope(actor_from_user(user)):
        yield user


# --- Routes ---

def check_password_budget(retry_after: int) -> None:
    if retry_after:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed attempts",
            headers={"Retry-After": str(retry_after)},
        )


def _verify_login(username: str, password: str) -> tuple[Optional[UserInDB], bool, bool]:
    entries, available = read_login_directory()
    if username in entries:
        user = _recovery_user(entries, username)
    else:
        user = None
        snapshot = AccountStore().credential_snapshot(username=username)
        if snapshot and not any(name.casefold() == username.casefold() for name in entries):
            account, password_hash = snapshot
            user = named_user(account, password_hash)
            user.disabled = account.disabled
    matched = _recovery_password_matches(password, user.hashed_password if user else _dummy_password_hash)
    matched = matched and bool(user) and not user.disabled
    return user, matched, available


async def verify_session_password(request: Request, user: UserInDB, password: str, *, changing=False) -> None:
    # The bearer dependency has verified this session. Keep a separate budget
    # for password re-entry, including when the same account has two sessions.
    session_id = request.state.password_budget_id
    async with _export_guards[hash(session_id) % len(_export_guards)]:
        check_password_budget(_export_throttle.retry_after(session_id))
        if not await asyncio.to_thread(verify_password, password, user.hashed_password):
            _export_throttle.record_failure(session_id)
            if changing:
                raise HTTPException(400, "Incorrect old password")
            raise HTTPException(401, "Incorrect current password.", headers={"X-AVA-Reauthentication": "required"})
        _export_throttle.record_success(session_id)


async def verify_export_password(request: Request, user: UserInDB, password: str) -> None:
    await verify_session_password(request, user, password)


@router.post("/login", response_model=Token)
@policy(PUBLIC)
async def login_for_access_token(request: Request, form_data: OAuth2PasswordRequestForm = Depends()):
    username = form_data.username.casefold()
    address = client_address(raw_http_peer(request), ", ".join(request.headers.getlist("x-forwarded-for")),
                             os.getenv("AAVA_TRUSTED_PROXIES", ""))
    account_key = login_label(username)
    address_key = login_label(address)
    pair = (account_key, address_key)
    from services.admin_state import state_path
    origins = state_path("login_origins.db", legacy=Path(USERS_PATH).with_name("login_origins.db"))

    try:
        known = await asyncio.to_thread(known_login_origin, origins, username, address)
    except (OSError, sqlite3.Error):
        known = False

    def check_origin_budget():
        check_password_budget(max(
            _pair_throttle.retry_after(pair, include_saturation=not known),
            _address_throttle.retry_after(address_key, include_saturation=not known),
            _known_pair_throttle.retry_after(pair) if known else 0,
        ))
        if not known:
            check_password_budget(max(_username_throttle.retry_after(account_key),
                                      _unregistered_throttle.retry_after(account_key, include_saturation=False)))

    check_origin_budget()
    count = max(_username_throttle.failure_count(account_key), _unregistered_throttle.failure_count(account_key))
    if count >= 5 and not known:
        await _delay_login(min(2.0, 0.125 * 2 ** (count - 5)))

    async with _account_guards[hash(username) % len(_account_guards)], _login_guards[hash(address) % len(_login_guards)]:
        check_origin_budget()
        user, matched, recovery_available = await asyncio.to_thread(_verify_login, form_data.username, form_data.password)
        if not user or not matched:
            # Keep real account budgets outside the capped pool of arbitrary names.
            (_username_throttle if user else _unregistered_throttle).record_failure(account_key)
            (_known_pair_throttle if known else _pair_throttle).record_failure(pair)
            _address_throttle.record_failure(address_key)
            if not recovery_available:
                raise HTTPException(503, _RECOVERY_DIRECTORY_ERROR)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )
        _pair_throttle.record_success(pair)
        _known_pair_throttle.record_success(pair)
    try:
        await asyncio.to_thread(remember_login_origin, origins, username, address)
    except (OSError, sqlite3.Error):
        logging.getLogger(__name__).warning("Could not remember a successful login origin")

    must_change = user.must_change_password
    claims = {"sub": user.username, "pv": recovery_password_version(user.username,user.hashed_password)} if user.is_recovery else {"sub": "u:" + user.account_id, "tv": user.token_version}
    if not user.is_recovery and user.session_generation:
        claims["ag"] = user.session_generation
    access_token = create_access_token(data=claims, expires_delta=timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES))
    return {"access_token": access_token, "token_type": "bearer", "must_change_password": must_change}

@router.post("/change-password")
@policy(AUTHENTICATED)
async def change_password(
    request: ChangePasswordRequest,
    http_request: Request,
    current_user: UserInDB = Depends(get_current_user)
):
    await verify_session_password(http_request, current_user, request.old_password, changing=True)
    if not current_user.is_recovery:
        from services.config_actor import actor_from_user
        try:
            await asyncio.to_thread(lambda: AccountStore().set_password(current_user.account_id, request.new_password,
                                                                        expected_hash=current_user.hashed_password,
                                                                        actor=actor_from_user(current_user)))
        except KeyError:
            raise HTTPException(404, "User not found") from None
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"status": "success", "message": "Password updated successfully"}
    new_hash = await asyncio.to_thread(get_password_hash, request.new_password)
    users = load_users()
    user_dict = users.get(current_user.username)
    if not user_dict:
        raise HTTPException(status_code=404, detail="User not found")
    if user_dict["hashed_password"] != current_user.hashed_password:
        raise HTTPException(status_code=409, detail="Password changed during this request")

    # Update password and clear must_change_password flag
    users[current_user.username]["hashed_password"] = new_hash
    users[current_user.username]["must_change_password"] = False
    users[current_user.username]["previous_sessions_revoked"] = True
    save_users(users)
    
    return {"status": "success", "message": "Password updated successfully"}


@router.get("/me", response_model=SessionInfo)
@policy(AUTHENTICATED)
async def read_users_me(request: Request, current_user: User = Depends(get_current_user)):
    return SessionInfo(
        **current_user.model_dump(include=set(User.model_fields)),
        api_docs_enabled=current_user.role == "admin" and getattr(request.app.state, "api_docs_enabled", False),
    )
