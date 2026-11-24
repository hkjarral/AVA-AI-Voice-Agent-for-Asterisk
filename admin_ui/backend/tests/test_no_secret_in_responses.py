"""Release gate for authenticated GET responses, including hidden routes and downloads."""
import asyncio
from collections import Counter
from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
import io
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import traceback
from types import SimpleNamespace
from urllib.parse import unquote, urlencode, urlsplit
from unittest.mock import patch
import zipfile


BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parents[1]
ASSET = "/assets/release-test1234.js"
PUBLIC = "release-scan-public-control"
PREFIX = b"CANARY-"

# Each route still has its response scanned. These are exact outcomes for the
# unconfigured/offline installation. Every other fixed GET must return 200.
OFFLINE_STATUS = {
    "/api/calendly/appointment-types": 422,
    "/api/config/export": 405,
    "/api/local-ai/backends": 503,
    "/api/mcp/status": 503,
    "/api/system/ari/endpoints": 409,
    "/api/system/containers": 500,
    "/api/system/docker/disk-usage": 500,
    "/api/system/updates/branches": 500,
    "/api/system/updates/plan": 500,
}


def test_no_secret_in_get_responses(tmp_path):
    # main and its routers cache settings and initialize stores on first import.
    # A fresh interpreter isolates them even when other tests have imported main.
    result = subprocess.run(
        [sys.executable, __file__, str(tmp_path)], cwd=tmp_path,
        env={
            "PYTHONPATH": os.pathsep.join(map(str, (BACKEND, REPO))),
            "PYTHONDONTWRITEBYTECODE": "1", "TMPDIR": str(tmp_path),
            "PROJECT_ROOT": str(tmp_path), "PATH": os.defpath,
            "ENABLE_API_DOCS": "true",
        },
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120,
    )
    receipt = tmp_path / "scan-result.json"
    assert receipt.is_file(), f"Scan worker exited with code {result.returncode}"
    report = json.loads(receipt.read_text())
    assert not report["errors"], "\n".join(report["errors"])
    assert result.returncode == 0
    print(report["summary"], report["offline"])


def _isolate(root):
    def require_fixture(path):
        if not isinstance(path, int) and not Path(os.fsdecode(path)).resolve().is_relative_to(root):
            raise PermissionError("release scan requires fixture storage")

    def guard(event, args):
        if event.startswith("socket.") and event not in {"socket.__new__", "socket.gethostname"}:
            raise PermissionError("external service unavailable in release scan")
        if event in {
            "subprocess.Popen", "os.system", "os.posix_spawn", "os.exec", "os.fork",
        }:
            raise PermissionError("external service unavailable in release scan")
        if event == "open":
            path, _, flags = args
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC):
                require_fixture(path)
            elif not isinstance(path, int):
                file = Path(os.fsdecode(path))
                if file.name == ".env" or file.parts[1:2] in (("app",), ("mnt",), ("host",)):
                    require_fixture(file)
        if event == "sqlite3.connect" and args[0] != ":memory:":
            database = os.fsdecode(args[0])
            require_fixture(unquote(urlsplit(database).path) if database.startswith("file:") else database)
        if event in {"os.remove", "os.mkdir", "os.rmdir", "os.chmod"}:
            require_fixture(args[0])
        if event == "os.rename":
            require_fixture(args[0])
            require_fixture(args[1])

    sys.addaudithook(guard)


def _fixture(root):
    import settings
    import yaml

    settings.PROJECT_ROOT = str(root)
    for name, relative in {
        "CONFIG_PATH": "config/ai-agent.yaml", "LOCAL_CONFIG_PATH": "config/ai-agent.local.yaml",
        "ENV_PATH": ".env", "ENV_EXAMPLE_PATH": ".env.example", "USERS_PATH": "config/users.json",
    }.items():
        setattr(settings, name, str(root / relative))
    for key, relative in {
        "AGENTS_DB_PATH": "agents.db", "CALL_HISTORY_DB_PATH": "calls.db",
        "CALENDLY_DB_PATH": "calendly.db", "VICIDIAL_DB_PATH": "vicidial.db",
        "AAVA_MEDIA_DIR": "media", "AST_MEDIA_DIR": "media", "AAVA_MODELS_DIR": "models",
    }.items():
        os.environ[key] = str(root / relative)
    for directory in ("config", "media", "models", "src", "static/assets"):
        (root / directory).mkdir(parents=True)
    (root / "static" / ASSET.lstrip("/")).write_text(PUBLIC)
    (root / "static/index.html").write_text(PUBLIC)
    (root / "media/scan.ulaw").write_bytes(b"\xff" * 160)
    example = (REPO / ".env.example").read_text()
    Path(settings.ENV_EXAMPLE_PATH).write_text(example)
    # Independent of the production redactor so a classifier regression is detectable.
    assignments = re.findall(r"^\s*(?:#\s*)?([A-Z][A-Z0-9_]*)\s*=", example, re.M)
    names = {name for name in assignments if re.search(
        r"(?:^|_)(?:KEY|PASSWORD|PASSWD|PASS|SECRET|TOKEN|CREDENTIALS?)(?:_|$)|_WEBHOOK_URL$", name
    )}
    assert {"JWT_SECRET", "OPENAI_API_KEY", "ASTERISK_ARI_PASSWORD", "VICIDIAL_API_PASS"} <= names
    env = {name: f"CANARY-ENV-{name}" for name in sorted(names)}
    env["SCAN_PUBLIC_CONTROL"] = PUBLIC
    Path(settings.ENV_PATH).write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    Path(settings.CONFIG_PATH).write_text(yaml.safe_dump({
        "default_provider": "openai_realtime",
        "providers": {"openai_realtime": {"api_key": "CANARY-INLINE"}},
        "scan_fields": {name: f"CANARY-YAML-{name}" for name in sorted(names)},
        "scan_public_control": PUBLIC,
    }))
    Path(settings.LOCAL_CONFIG_PATH).write_text(yaml.safe_dump({"scan_local": {"password": "CANARY-OVERRIDE"}}))
    return names


async def _request(app, path, token="", form=None, query=None):
    disconnected = asyncio.Event()
    sent_request = False
    status, headers, body = None, {}, bytearray()

    async def receive():
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": form or b"", "more_body": False}
        await disconnected.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        nonlocal status, headers
        if message["type"] == "http.response.start":
            status, headers = message["status"], dict(message["headers"])
        elif message["type"] == "http.response.body":
            body.extend(message.get("body", b""))
            # Observe the initial real snapshot before disconnecting a live subscriber.
            if headers.get(b"content-type", b"").startswith(b"text/event-stream") and b"\n\n" in body:
                disconnected.set()

    request_headers = [(b"host", b"release.test"), (b"accept-encoding", b"identity")]
    if token:
        request_headers.append((b"authorization", f"Bearer {token}".encode()))
    if form is not None:
        request_headers.append((b"content-type", b"application/x-www-form-urlencoded"))
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": "POST" if form is not None else "GET",
        "scheme": "http", "path": path, "raw_path": path.encode(), "root_path": "",
        "query_string": urlencode(query or {}).encode(), "headers": request_headers,
        "client": ("127.0.0.1", 31000), "server": ("release.test", 80),
    }
    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=12)
    except Exception:
        # ServerErrorMiddleware sends the actual 500 response, then re-raises.
        if status != 500:
            raise
    assert status is not None, path
    return status, bytes(body)


class CredentialInResponse(AssertionError):
    pass


def _assert_clean(body):
    if PREFIX in body:
        raise CredentialInResponse
    if zipfile.is_zipfile(io.BytesIO(body)):
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            for name in archive.namelist():
                if PREFIX in name.encode() or PREFIX in archive.read(name):
                    raise CredentialInResponse


async def _scan_docker_success(app, token, client, report):
    # Stub only external SDK/CLI results. Keep the real routes, parsing,
    # serialization and response scanning in both offline and configured cases.
    def docker_df(command, **kwargs):
        assert command == ["docker", "system", "df", "-v", "--format", "json"]
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"Images": [{"Size": "4KB"}]}))

    samples = {
        "/api/system/containers": lambda data: data[0]["id"] == PUBLIC,
        "/api/system/docker/disk-usage": lambda data: data["images"]["size"] == "4.0KB",
        "/api/system/updates/branches": lambda data: data["branches"] == [PUBLIC],
        "/api/system/updates/plan": lambda data: data["plan"]["target"] == PUBLIC,
    }
    for path, verify in samples.items():
        status = None
        try:
            with ExitStack() as boundaries:
                boundaries.enter_context(patch("docker.from_env", return_value=client))
                if path.endswith("/disk-usage"):
                    boundaries.enter_context(patch("subprocess.run", side_effect=docker_df))
                if path.endswith("/branches") or path.endswith("/plan"):
                    output = f"abc\trefs/heads/{PUBLIC}" if path.endswith("/branches") else json.dumps({"target": PUBLIC})
                    boundaries.enter_context(patch("api.system._run_updater_ephemeral", return_value=(0, output)))
                status, body = await _request(app, path, token)
            _assert_clean(body)
            assert status == 200 and verify(json.loads(body))
        except Exception as exc:
            report["errors"].append(f"GET {path} (configured): HTTP {status}, {type(exc).__name__}")
    return len(samples)


async def _scan(root, report):
    from fastapi.routing import iter_route_contexts
    from services import frontend_static

    names = _fixture(root)
    _isolate(root)
    from dotenv import load_dotenv
    load_dotenv(root / ".env")
    import auth

    password = secrets.token_urlsafe(32)
    auth.save_users({"scanner": {"username": "scanner", "hashed_password": auth.get_password_hash(password)}})
    mount = frontend_static.mount_frontend
    with patch.object(frontend_static, "mount_frontend", lambda app, _: mount(app, root / "static")):
        from main import app

    from api import outbound
    from src.core.call_history import CallRecord, get_call_history_store
    outbound._media_dir = lambda: str(root / "media")
    now = datetime.now(timezone.utc)
    assert await get_call_history_store().save(CallRecord(call_id="release-scan", start_time=now, end_time=now))

    form = urlencode({"username": "scanner", "password": password}).encode()
    status, result = await _request(app, "/api/auth/login", form=form)
    assert status == 200, "synthetic user login failed"
    token = json.loads(result)["access_token"]

    paths = {route.path for route in iter_route_contexts(app.routes)
             if "GET" in (route.methods or ()) and "{" not in route.path}
    schema = app.openapi()["paths"]
    documented = {path for path, methods in schema.items() if "get" in methods and "{" not in path}
    assert documented <= paths
    assert OFFLINE_STATUS.keys() <= paths
    assert {"/docs", "/redoc", "/openapi.json", "/api/config/env", "/api/config/export", "/api/system/live-status/stream"} <= paths
    stats = Counter()
    query_samples = {"media_uri": "sound:ai-generated/scan", "q": "setup", "call_id": "release-scan"}
    # Exercise container drift using a synthetic running container with divergent secrets.
    container = SimpleNamespace(
        id=PUBLIC, name="ai_engine", status="running", image=SimpleNamespace(tags=["fixture:1"]),
        attrs={
            "Config": {"Env": [f"{k}=CANARY-RUNTIME-{k}" for k in names]},
            "Mounts": [{"Type": "bind", "Source": str(root), "Destination": str(root)}],
        },
    )
    docker_client = SimpleNamespace(containers=SimpleNamespace(list=lambda **_: [container], get=lambda _: container))
    for path in sorted(paths | {"/", "/index.html", ASSET}):
        status = None
        required = [p["name"] for p in schema.get(path, {}).get("get", {}).get("parameters", ())
                    if p["in"] == "query" and p.get("required")]
        try:
            credential = os.environ["AAVA_SPEECH_API_KEY"] if path == "/v1/models" else token
            query = {key: query_samples[key] for key in required}
            boundary = patch("docker.from_env", return_value=docker_client) if path == "/api/config/env/status" else nullcontext()
            with boundary:
                status, body = await _request(app, path, credential, query=query)
            _assert_clean(body)
            assert status == OFFLINE_STATUS.get(path, 200)
            if status == 422:
                assert not isinstance(json.loads(body).get("detail"), list), "required query input failed validation"
            if path in {"/api/config", "/api/config/", "/api/config/yaml", "/api/config/env", "/", "/index.html", ASSET}:
                assert status == 200 and PUBLIC.encode() in body, "missing public fixture control"
            if path == "/api/config/env":
                env = json.loads(body)
                assert all(env[name] == {"set": True} for name in names)
            if path == "/api/wizard/load-config":
                assert status == 200 and json.loads(body)["asterisk_password"] == {"set": True}
            if path == "/api/system/live-status/stream":
                assert status == 200 and b"data:" in body and b"event: snapshot" in body
            if path in {"/api/config/export-logs", "/api/support-bundle"}:
                assert status == 200 and zipfile.is_zipfile(io.BytesIO(body))
            if path == "/api/auth/me":
                assert status == 200 and json.loads(body)["username"] == "scanner"
            stats[status] += 1
            if status >= 400:
                report["offline"][path] = status
        except Exception as exc:
            # Responses, request headers and exception text can all contain credentials.
            line = traceback.extract_tb(exc.__traceback__)[-1].lineno
            report["errors"].append(f"GET {path}: HTTP {status}, {type(exc).__name__} (line {line})")
    configured = await _scan_docker_success(app, token, docker_client, report)
    report["summary"] = (
        f"{len(paths)} fixed GET routes + 3 frontend probes, "
        f"{len(names)} sample credential names, HTTP {dict(stats)}, {configured} additional configured HTTP 200 probes"
    )


if __name__ == "__main__":
    fixture_root = Path(sys.argv[1]).resolve()
    report = {"errors": [], "offline": {}, "summary": ""}
    try:
        asyncio.run(_scan(fixture_root, report))
    except Exception as exc:
        where = traceback.extract_tb(exc.__traceback__)[-1]
        report["errors"].append(f"Scan setup: {type(exc).__name__} ({Path(where.filename).name}:{where.lineno})")
    (fixture_root / "scan-result.json").write_text(json.dumps(report))
