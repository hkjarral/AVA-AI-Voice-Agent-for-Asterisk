"""Release gate for authenticated GET responses, including hidden routes and downloads."""
import asyncio
from collections import Counter
from contextlib import ExitStack, nullcontext
from datetime import datetime, timezone
import io
import hashlib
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
PRIVATE_CALLER = "+12025550143"
PRIVATE_TRANSCRIPT = "viewer-only fixture transcript control"
PREFIX = b"CANARY-"

# Each route still has its response scanned. These are exact outcomes for the
# unconfigured/offline installation. Every other fixed GET must return 200.
OFFLINE_STATUS = {
    "/api/calendly/appointment-types": 422,
    "/api/chat/bot/channels/whatsapp/groups": 503,
    "/api/config/export": 405,
    "/api/local-ai/backends": 503,
    "/api/system/export/status": 503,
    "/api/mcp/status": 503,
    "/api/system/ari/endpoints": 502,
    "/api/system/containers": 500,
    "/api/system/docker/disk-usage": 500,
    "/api/system/docker/overview": 503,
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
    assert set(report.get("proposal_checks", [])) == {
        "admin detail", "safe revision refusal", "safe proof refusal", "viewer detail", "viewer list",
    }
    assert set(report.get("agent_file_checks", [])) == {
        "administrator export", "viewer export", "refused inspect", "refused import",
        "safe preview", "inactive import", "read-only model gate", "viewer model gate refusal",
        "safe saved-test refusal", "safe draft-test refusal", "viewer inspect refusal", "viewer import refusal",
    }
    assert result.returncode == 0
    print(report["summary"], report["offline"], f"{len(report['agent_file_checks'])} Agent file, typed-test and model-gate checks")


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


# Counters and assertions report only these labels, never a fixture value or body.
SHAPES = {
    label: hashlib.sha256(("synthetic release fixture " + label).encode()).hexdigest()[:40]
    for label in (
        "webhook-path", "url-query", "header-apikey", "header-x-auth", "query-code",
        "query-sig", "body-bearer", "template-provider-key", "mcp-env", "mcp-arg",
        "url-userinfo", "service-account-json", "ws-extra-header", "frogman-token",
    )
}


PUBLIC_PROMPT = "Collect basic information from the caller."
PUBLIC_MODEL_URL = "https://public.example.invalid/models?model=nova-3"
TOOL_ORIGIN = "https://hooks.example.invalid:8443"


def _structural_fixture():
    """Synthetic editor data. No transport, provider or receiver consumes these values."""
    import base64

    def b64(value):
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    canaries = {label: hashlib.sha256(("editor-control/" + label).encode()).hexdigest()[:36]
                for label in ("json-pair", "assignment", "flag-next", "flag-inline", "Token", "ApiKey", "Bearer",
                              "sk_", "jwt", "database-userinfo", "header", "query", "environment", "extra-header", "account-json")}
    canaries["jwt"] = ".".join((b64({"alg": "HS256", "typ": "JWT"}), b64({"sub": "fixture"}), canaries["jwt"]))
    canaries["short-path"] = "q4R7"
    template = json.dumps({"api_key": canaries["json-pair"], "message": " ".join(
        ["token=" + canaries["assignment"], "sk_" + canaries["sk_"], canaries["jwt"]]
        + [scheme + " " + canaries[scheme] for scheme in ("Bearer", "Token", "ApiKey")])})
    desired = {
        "greeting": PUBLIC_PROMPT, "instructions": PUBLIC_PROMPT,
        "in_call_tools": {"fixture": {"kind": "in_call_http_lookup", "description": PUBLIC_PROMPT,
            "url": TOOL_ORIGIN + "/editor-path/" + canaries["short-path"], "body_template": template,
            "query_params": {"label": canaries["query"]},
            "headers": {"X-Version": canaries["header"], "Content-Type": "application/json"}}},
        "mcp": {"servers": {"fixture": {"env": {"LABEL": canaries["environment"]},
            "args": ["--api-key", canaries["flag-next"], "--token=" + canaries["flag-inline"],
                     "postgres://fixture:" + canaries["database-userinfo"] + "@db.example.invalid/report"]}}},
        "providers": {"fixture": {"instructions": PUBLIC_PROMPT, "ws_extra_headers": {"X-Version": canaries["extra-header"]},
                                  "service_account_json": json.dumps({"field": canaries["account-json"]})}},
    }
    return desired, canaries


def test_editor_structural_canaries_and_public_roundtrip():
    # Exercise the redaction boundary directly before any API integration. The
    # archived baseline can run this check without an application, socket or DB.
    import yaml
    from services.secret_keys import redact_mapping
    from services.yaml_secrets import has_markers, mask_config, mask_yaml_secrets, restore_config, restore_yaml_secrets

    desired, canaries = _structural_fixture()
    raw = yaml.safe_dump(desired)
    structured = mask_config(desired)
    masked_raw = mask_yaml_secrets(raw)
    failures = []
    for editor, output in (("structured", json.dumps(structured)), ("raw", masked_raw)):
        failures.extend(f"{editor}/{label}" for label, value in canaries.items() if value in output)
        if PUBLIC_PROMPT not in output:
            failures.append(editor + "/public-prose")
    if structured["in_call_tools"]["fixture"]["url"] != {"origin": TOOL_ORIGIN, "set": True}:
        failures.append("structured/tool-origin")
    raw_url = yaml.safe_load(masked_raw)["in_call_tools"]["fixture"]["url"]
    if not (isinstance(raw_url, str) and TOOL_ORIGIN in raw_url and has_markers(raw_url) and "/editor-path/" not in raw_url):
        failures.append("raw/tool-origin")
    for editor, document in (("structured", structured), ("raw", yaml.safe_load(masked_raw))):
        tool = document["in_call_tools"]["fixture"]
        if any(value != PUBLIC_PROMPT for value in (document["greeting"], document["instructions"], tool["description"],
                                                    document["providers"]["fixture"]["instructions"])):
            failures.append(editor + "/public-fields")
        if tool["headers"]["Content-Type"] != "application/json":
            failures.append(editor + "/public-header")
    if redact_mapping({"MODEL_CATALOG_URL": PUBLIC_MODEL_URL}) != {"MODEL_CATALOG_URL": PUBLIC_MODEL_URL}:
        failures.append("dotenv/public-url")
    if restore_config(structured, desired) != desired or yaml.safe_load(restore_yaml_secrets(masked_raw, raw)) != desired:
        failures.append("editor/restore")
    assert not failures, ", ".join(failures)


def _seed_tool():
    return {
        "kind": "in_call_http_lookup", "phase": "in_call", "enabled": False, "method": "POST",
        "url": f"https://hooks.example.invalid/notify/{SHAPES['webhook-path']}?notice={SHAPES['url-query']}",
        "headers": {"Content-Type": "application/json", "apikey": SHAPES["header-apikey"], "X-Auth": SHAPES["header-x-auth"]},
        "query_params": {"code": SHAPES["query-code"], "sig": SHAPES["query-sig"]},
        "body_template": json.dumps({"message": "Bearer " + SHAPES["body-bearer"], "notes": "sk-proj-" + SHAPES["template-provider-key"]}),
    }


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
    from services import knowledge_writes
    from src.knowledge import mount, vault
    data = root / "data"
    data.mkdir(exist_ok=True)
    knowledge_writes._layout = lambda: vault.layout(data_dir=data)
    mount.MOUNTINFO = root / "fixture-mountinfo"
    mount.MOUNTINFO.write_text(f"21 1 8:1 /fixture {data} rw,relatime - ext4 /fixture rw\n")
    knowledge_writes.ensure_layout()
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
    # Credential *paths* identify files, not their contents.
    names -= {"CALENDLY_TOKEN_PATH", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CALENDAR_CREDENTIALS"}
    env = {name: f"CANARY-ENV-{name}" for name in sorted(names)}
    assert "AAVA_EXPORT_DB_URL" in assignments
    names.add("AAVA_EXPORT_DB_URL")
    env["AAVA_EXPORT_DB_URL"] = "postgresql://fixture:CANARY-DB-CREDENTIAL@database.example.invalid/reporting"
    env["ASTERISK_HOST"] = "127.0.0.1"
    env["ASTERISK_ARI_USERNAME"] = "scan-operator"
    for name in ("CALENDLY_TOKEN_PATH", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CALENDAR_CREDENTIALS"):
        env[name] = str(root / "credential-files" / (name.lower() + ".json"))
    env["SCAN_PUBLIC_CONTROL"] = PUBLIC
    Path(settings.ENV_PATH).write_text("".join(f"{k}={v}\n" for k, v in env.items()))
    Path(settings.CONFIG_PATH).write_text(yaml.safe_dump({
        "default_provider": "openai_realtime",
        "asterisk": {"host": "127.0.0.1", "username": "scan-operator", "password": "${ASTERISK_ARI_PASSWORD}"},
        "llm": {},
        "providers": {"openai_realtime": {
            "api_key": "CANARY-INLINE",
            "service_account_json": json.dumps({"private_key": SHAPES["service-account-json"]}),
            "ws_extra_headers": {"Version": SHAPES["ws-extra-header"]},
        }},
        "in_call_tools": {"release_lookup": _seed_tool()},
        "tools": {"leave_voicemail": {"enabled": False}},
        "mcp": {"servers": {"release_adapter": {
            "command": ["synthetic"], "env": {"PROJECT_LABEL": SHAPES["mcp-env"]},
            "args": ["Bearer " + SHAPES["mcp-arg"], f"https://fixture:{SHAPES['url-userinfo']}@example.invalid/public"],
        }}},
        "scan_fields": {name: f"CANARY-YAML-{name}" for name in sorted(names)},
        "scan_public_control": PUBLIC,
    }))
    Path(settings.LOCAL_CONFIG_PATH).write_text(yaml.safe_dump({"scan_local": {"password": "CANARY-OVERRIDE"}}))
    return names


async def _request(app, path, token="", form=None, query=None, method=None, payload=None, extra_headers=None, response_headers=None):
    disconnected = asyncio.Event()
    encoded = json.dumps(payload).encode() if payload is not None else form or b""
    sent_request = False
    status, headers, body = None, {}, bytearray()

    async def receive():
        nonlocal sent_request
        if not sent_request:
            sent_request = True
            return {"type": "http.request", "body": encoded, "more_body": False}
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
    request_headers.extend((key.lower().encode(), value.encode()) for key, value in (extra_headers or {}).items())
    if token:
        request_headers.append((b"authorization", f"Bearer {token}".encode()))
    if form is not None:
        request_headers.append((b"content-type", b"application/x-www-form-urlencoded"))
    if payload is not None:
        request_headers.append((b"content-type", b"application/json"))
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1", "method": method or ("POST" if form is not None or payload is not None else "GET"),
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
    if response_headers is not None:
        response_headers.update(headers)
    return status, bytes(body)


class CredentialInResponse(AssertionError):
    pass


def _assert_clean(body):
    chunks = [body]
    if zipfile.is_zipfile(io.BytesIO(body)):
        with zipfile.ZipFile(io.BytesIO(body)) as archive:
            for name in archive.namelist():
                chunks.extend((name.encode(), archive.read(name)))
    labels = [label for label, value in SHAPES.items() if any(value.encode() in chunk for chunk in chunks)]
    if any(PREFIX in chunk for chunk in chunks):
        labels.append("named-credential")
    if labels:
        raise CredentialInResponse(", ".join(labels))


def _case_failure(exc):
    return str(exc) if isinstance(exc, CredentialInResponse) else type(exc).__name__


async def _scan_docker_success(app, token, client, report):
    # Stub only external SDK/CLI results. Keep the real routes, parsing,
    # serialization and response scanning in both offline and configured cases.
    def docker_df(command, **kwargs):
        assert command == ["docker", "system", "df", "-v", "--format", "json"]
        return subprocess.CompletedProcess(command, 0, stdout=json.dumps({"Images": [{"Size": "4KB"}]}))

    samples = {
        "/api/system/containers": lambda data: data[0]["id"] == PUBLIC,
        "/api/system/docker/disk-usage": lambda data: data["images"]["size"] == "4.0KB",
        "/api/system/docker/overview": lambda data: data["containers"][0]["id"] == PUBLIC,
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
                if path.endswith("/plan"):
                    # Isolate the external resource observation; retain the real
                    # preview policy, route, serialization and secret scan.
                    boundaries.enter_context(patch("api.system._resolve_update_ref_sha", return_value='a'*40))
                    boundaries.enter_context(patch("services.upgrade_prep_gate.read_tree_file", return_value=b'app=FastAPI(version="7.7.7")'))
                    boundaries.enter_context(patch("services.update_preflight._measurement_key", return_value=None))
                    boundaries.enter_context(patch("services.update_preflight._probe", return_value={}))
                if path.endswith("/branches") or path.endswith("/plan"):
                    output = f"abc\trefs/heads/{PUBLIC}" if path.endswith("/branches") else json.dumps({"target": PUBLIC})
                    boundaries.enter_context(patch("api.system._run_updater_ephemeral", return_value=(0, output)))
                if path.endswith("/plan"):
                    # Keep the real preflight adapter and response scanning;
                    # only its isolated host probe returns a supported fixture.
                    boundaries.enter_context(patch("services.update_preflight.subprocess.run", return_value=
                        subprocess.CompletedProcess([PUBLIC], 0, stdout=json.dumps({
                            "ok": True, "measured": {"fixture": PUBLIC}}))))
                status, body = await _request(app, path, token)
            _assert_clean(body)
            assert status == 200 and verify(json.loads(body))
        except Exception as exc:
            report["errors"].append(f"GET {path} (configured): HTTP {status}, {type(exc).__name__}")
    try:
        # Raw host exceptions can contain credentials. The actual adapter must
        # return its fixed refusal while this same authenticated response scan
        # remains active; do not exempt the failure response from redaction.
        with patch("docker.from_env", return_value=client), patch(
            "services.update_preflight.subprocess.run", side_effect=OSError("CANARY-preflight-private-control")
        ):
            status, body = await _request(app, "/api/system/updates/plan", token)
        _assert_clean(body)
        assert status == 409 and "would be refused" in json.loads(body)["detail"]
        assert "No update has been attempted" in json.loads(body)["detail"]
    except Exception as exc:
        report["errors"].append(f"GET /api/system/updates/plan (preflight refusal): HTTP {status}, {type(exc).__name__}")
    return len(samples) + 1


async def _scan_configuration_actions(app, token, root, report):
    """Read seeded IDs, then exercise ordinary editor, preview and setup responses."""
    import httpx
    import yaml

    fixture = yaml.safe_load((root / "config/ai-agent.yaml").read_text())
    ari = {"host": "127.0.0.1", "username": "scan-operator"}
    setup = {"asterisk_host": ari["host"], "asterisk_username": ari["username"],
             "greeting": "Hello", "ai_role": "Assistant", "ai_name": "Fixture"}
    push = {"phase": "in_call", "title": PUBLIC, "body": "Message"}
    samples = [("GET", "/api/calls/release-scan/stages", None, 200)]
    for name, document in fixture["in_call_tools"].items():
        samples.extend([
            ("GET", f"/api/tools/managed/{name}", None, 200),
            ("POST", "/api/tools/http-templates/validate", {"phase": "in_call", "config": document}, 200),
            ("POST", "/api/tools/test-http", {"tool_name": name, **document}, 200),
        ])
    for name in fixture["tools"]:
        samples.append(("GET", f"/api/tools/builtin/{name}", None, 200))
    for name, config in fixture["providers"].items():
        samples.extend([
            ("GET", f"/api/config/providers/{name}/credentials", None, 200),
            ("GET", f"/api/config/options/{name}", None, 200),
            ("POST", "/api/config/providers/test", {"name": name, "config": config}, 200),
        ])
    for server in fixture["mcp"]["servers"]:
        samples.append(("POST", f"/api/mcp/servers/{server}/test", {}, 200))
    samples.extend([
        ("POST", "/api/tools/a2a/validate",
         {"name": "release_delegate", "config": {"kind": "a2a_agent", "agent_url": "https://agent.example.invalid"}}, 200),
        ("POST", "/api/tools/transfer-destinations/validate", {"additions": [
            {"key": "fixture_desk", "target": "101", "description": PUBLIC, "dialplan_context": "from-internal"}
        ]}, 200),
        ("POST", "/api/tools/email-templates/preview", {"tool": "send_email_summary", "html_template": PUBLIC}, 200),
        ("POST", "/api/pushover/templates/validate", {"config": push, "phase": "in_call"}, 200),
        ("POST", "/api/pushover/preview", {"config": push}, 200),
        ("POST", "/api/ollama/test", {"base_url": "http://mock.example.invalid"}, 200),
        ("POST", "/api/system/test-ari", ari, 200),
        ("POST", "/api/wizard/validate-key", {"provider": "openai"}, 200),
        ("POST", "/api/wizard/validate-connection", ari, 200),
        ("POST", "/api/support/system-bundle", {"include_config": True, "include_ai_engine": False,
                                                "include_local_ai_server": False, "include_admin_ui": False}, 200),
        ("POST", "/api/tools/managed", {"name": "release_created", **_seed_tool()}, 201),
        ("POST", "/api/wizard/init-env", {}, 200),
        ("POST", "/api/wizard/save", setup, 200),
        # Explicitly retain the offline readiness error without acknowledging a live test call.
        ("POST", "/api/wizard/complete", {"greeting_heard": False, "two_way_audio": False,
                                          "clean_hangup": False, "history_checked": False}, 400),
    ])

    # Force every HTTP client in these handlers to use an in-memory adapter.
    # Public addresses and stored .env credentials never leave the interpreter.
    client = httpx.AsyncClient
    def offline_client(*args, **kwargs):
        def respond(request):
            return httpx.Response(200, json={"system": {"version": "fixture"}, "models": [], "success": True})
        return client(*args, **kwargs, transport=httpx.MockTransport(respond))

    for method, path, payload, expected in samples:
        status = None
        try:
            with ExitStack() as boundaries:
                boundaries.enter_context(patch.object(httpx, "AsyncClient", offline_client))
                if path == "/api/tools/test-http":
                    import socket
                    boundaries.enter_context(patch.dict(os.environ, {"AAVA_HTTP_TOOL_TEST_ALLOW_HOSTS": "hooks.example.invalid"}))
                    boundaries.enter_context(patch("socket.getaddrinfo", return_value=[
                        (socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", ("192.0.2.1", 443)),
                    ]))
                status, body = await _request(app, path, token, method=method, payload=payload)
            _assert_clean(body)
            assert status == expected
            if path == "/api/support/system-bundle":
                with zipfile.ZipFile(io.BytesIO(body)) as archive:
                    assert PUBLIC.encode() in archive.read("config/current_config.sanitized.json")
            if path == "/api/tools/email-templates/preview":
                assert PUBLIC.encode() in body
            if path in {"/api/wizard/validate-key", "/api/wizard/validate-connection"}:
                assert json.loads(body)["valid"] is True
            if path == "/api/tools/test-http":
                assert json.loads(body)["success"] is True
            if path == "/api/wizard/save":
                assert json.loads(body)["status"] == "success"
        except Exception as exc:
            report["errors"].append(f"{method} {path}: HTTP {status}, {_case_failure(exc)}")
    return len(samples)


async def _scan_editor_roundtrip(app, token, root):
    """Check editor reads, public saves, and recipient refusals in the isolated fixture."""
    import yaml

    test_editor_structural_canaries_and_public_roundtrip()
    desired, canaries = _structural_fixture()
    path = root / "config/ai-agent.yaml"
    original = path.read_bytes()
    try:
        base = yaml.safe_load(original)
        base["greeting"] = PUBLIC_PROMPT
        base["providers"]["openai_realtime"].update(desired["providers"]["fixture"])
        base["in_call_tools"]["release_lookup"].update(desired["in_call_tools"]["fixture"])
        base["mcp"]["servers"]["release_adapter"].update(desired["mcp"]["servers"]["fixture"])
        path.write_text(yaml.safe_dump(base))
        for route in ("/api/config", "/api/config/yaml", "/api/tools/managed/release_lookup"):
            code, response = await _request(app, route, token)
            assert code == 200, "editor read unavailable"
            missed = [label for label, value in canaries.items() if value.encode() in response]
            if missed:
                raise CredentialInResponse(", ".join(missed))
            assert PUBLIC_PROMPT.encode() in response, "public prose missing from editor read"
            assert TOOL_ORIGIN.encode() in response, "public origin missing from editor read"
        code, reply = await _request(app, "/api/config/env", token, method="POST", payload={"MODEL_CATALOG_URL": PUBLIC_MODEL_URL})
        assert code == 200, "public env save unavailable"
        _assert_clean(reply)
        code, reply = await _request(app, "/api/config/env", token)
        assert code == 200 and json.loads(reply)["MODEL_CATALOG_URL"] == PUBLIC_MODEL_URL, "public env value changed"
        # Use the normal save boundary against the isolated configuration.
        # Changed recipients must be rejected before any persistence or apply.
        for group in ("providers", "mcp"):
            code, document = await _request(app, "/api/config/yaml", token)
            assert code == 200
            draft = yaml.safe_load(json.loads(document)["content"])
            if group == "providers":
                draft[group]["openai_realtime"]["base_url"] = "wss://replacement.invalid/realtime"
                expected_field = "api_key"
            else:
                draft[group]["servers"]["release_adapter"]["command"] = ["fixture-alternate"]
                expected_field = "env"
            code, reply = await _request(app, "/api/config/yaml", token, method="POST", payload={"content": yaml.safe_dump(draft)})
            assert code == 400 and expected_field in json.loads(reply).get("detail", ""), group
            _assert_clean(reply)
            assert all(value.encode() not in reply for value in canaries.values())
        return 9
    finally:
        path.write_bytes(original)


def _agent_fixture(label):
    def document(column):
        def value(slot):
            return "CANARY-ROW-" + hashlib.sha256(f"{label}/{column}/{slot}".encode()).hexdigest()[:20]

        return {
            "tool_overrides": {"lookup": {
                "url": "https://tools.example.invalid/" + value("path"),
                "webhook_url": "https://tools.example.invalid/" + value("webhook"),
                "headers": {"X-Custom": value("header")},
                "query_params": {"slot": value("query")},
                "body_template": "token=" + value("template"),
            }},
            "mcp": {"servers": {"worker": {
                "env": {"LABEL": value("env")}, "args": ["--api-key", value("argument")],
            }}},
        }

    return {
        "display_name": label, "slug": label, "prompt": PUBLIC, "provider": "openai_realtime",
        "extra_json": json.dumps(document("extra_json")), "mcp_json": json.dumps(document("mcp_json")),
    }


async def _scan_agent_rows(app, token, report):
    from agents_store import AgentsStore
    with AgentsStore() as store:
        store.create(**_agent_fixture("row_fixture"), tools_json=json.dumps({
            "hangup_call": {"label": PUBLIC, "headers": {"X-API-Key": SHAPES["header-apikey"]},
                            "url": "https://fixture.invalid/" + SHAPES["webhook-path"]},
        }))
    route = "/api/agents/row_fixture"
    cases = [("list","GET","/api/agents",None,200), ("detail","GET",route,None,200),
             ("create","POST","/api/agents",_agent_fixture("row_created"),201),
             ("patch","PATCH",route,{"greeting":PUBLIC},200),
             ("activate","PATCH",route,{"is_active":True},200),
             ("default","POST",route + "/default",None,200)]
    for name,method,path,payload,expected in cases:
        try:
            status, body = await _request(app,path,token,method=method,payload=payload)
            _assert_clean(body)
            assert status == expected and PUBLIC.encode() in body
        except Exception as exc:
            report["errors"].append(f"Agent row {name}: {_case_failure(exc)}")
    return len(cases)


async def _scan_agent_files(app, token, report):
    from copy import deepcopy
    from agents_store import AgentsStore

    checked = report["agent_file_checks"] = []
    preview_headers = {}
    async def send(path, expected, payload=None):
        headers = {"If-Match": preview_headers.get(b"etag", b"fixture").decode()} if path == "/api/agents/import" else None
        status, body = await _request(app, path, token, method="POST" if payload is not None else "GET", payload=payload,
                                     extra_headers=headers, response_headers=preview_headers if path.endswith("/inspect") else None)
        _assert_clean(body)
        assert status == expected, f"Agent file {path}: HTTP {status}"
        return json.loads(body)

    doc = await send("/api/agents/row_fixture/export", 200)
    item = doc["agent"]
    assert doc["format"] == "ava-agent" and doc["format_version"] == 1
    assert item["slug"] == "row_fixture" and item["prompt"] == item["greeting"] == PUBLIC
    assert item["tools"] == [{"name": "hangup_call", "settings": {"label": PUBLIC}}]
    assert "«secret" not in json.dumps(doc, ensure_ascii=False)
    checked.append("administrator export")

    for label, path in (("saved", "/api/agents/row_fixture/test/turn"), ("draft", "/api/agents/test/turn")):
        error = await send(path, 422, {"messages": [{"role": "tool", "content": SHAPES["body-bearer"]}]})
        assert error == {"error": "invalid_request", "reason": "The conversation or selected route is invalid."}
        checked.append(f"safe {label}-test refusal")

    doc["agent"]["display_name"] = "Release file import"
    doc["agent"]["slug"] = "release_file_import"
    doc["agent"]["tools"].append({"name": "unavailable_fixture_tool", "settings": {}})
    unsafe = deepcopy(doc)
    unsafe["agent"]["tools"][0]["settings"]["api_key"] = "CANARY-INLINE"
    with AgentsStore() as agents:
        before = {row["slug"] for row in agents.list_all()}
    for label, path in (("inspect", "/api/agents/import/inspect"), ("import", "/api/agents/import")):
        error = await send(path, 422, unsafe)
        assert error == {"detail": "Agent file contains a private field, credential or stored-value marker."}
        checked.append("refused " + label)

    preview = await send("/api/agents/import/inspect", 200, doc)
    assert preview["slug"] == "release_file_import" and preview["display_name"] == "Release file import"
    assert preview["missing_tools"] == ["unavailable_fixture_tool"] and preview["is_active"] is False
    assert preview["settings"]["greeting"] == preview["settings"]["prompt"] == PUBLIC
    assert preview["settings"]["tools"] == [{"name": "hangup_call", "settings": {"label": PUBLIC}}]
    with AgentsStore() as agents:
        assert {row["slug"] for row in agents.list_all()} == before
    checked.append("safe preview")
    created = await send("/api/agents/import", 201, doc)
    revision = created.pop("revision")
    assert isinstance(revision, int) and revision > 0 and created == preview
    with AgentsStore() as agents:
        installed = agents.get_by_slug(preview["slug"])
        assert not installed["is_active"] and installed["prompt"] == PUBLIC
        assert {row["slug"] for row in agents.list_all()} == before | {preview["slug"]}
    checked.append("inactive import")


async def _scan_proposal(app, token, report):
    from assistant import proposals
    from services.principal import Principal

    owner = Principal("user", "release-fixture", "Release fixture", frozenset({"config.approve"}), True)
    change = {"path": "greeting", "before": PUBLIC, "after": "A reviewed welcome"}
    item = proposals.create("agent_update", "agent:row_fixture", [change],
                            {"greeting": "Use the reviewed welcome."}, "Change welcome",
                            requested_by=owner, requested_via="web")
    path = "/api/assistant/proposals/" + item["id"]
    report["proposal_id"] = item["id"]
    report["proposal_checks"] = []
    status, body = await _request(app, path, token)
    if PREFIX in body:
        raise AssertionError("administrator proposal detail reflected a private marker")
    _assert_clean(bytes(body))
    assert status == 200 and json.loads(body)["changes"] == [change]
    report["proposal_checks"].append("admin detail")
    proof = {key: item[key] for key in ("version", "content_hash")}
    private_change = {**change, "after": "CANARY-INLINE"}
    status, body = await _request(app, path, token, method="PATCH",
        payload={**proof, "changes": [private_change], "reasons":{"greeting": "Use new welcome."}})
    if PREFIX in body:
        raise AssertionError("refused proposal edit reflected a private marker")
    _assert_clean(bytes(body))
    assert status == 422 and proposals.get(item["id"])["version"] == 1
    report["proposal_checks"].append("safe revision refusal")
    status, body = await _request(app, path+"/approve", token, method="POST",
                                  payload={**proof, "content_hash": "CANARY-INLINE"})
    if PREFIX in body:
        raise AssertionError("malformed approval proof reflected a private marker")
    _assert_clean(bytes(body))
    assert status == 422 and proposals.get(item["id"])["state"] == "pending"
    report["proposal_checks"].append("safe proof refusal")


async def _scan_business_data(app, token, report, record_id):
    import csv
    from api.outbound import _get_outbound_store

    store = _get_outbound_store()
    campaign = await store.create_campaign({
        "name": PUBLIC,
        "voicemail_drop_media_uri": "https://user:CANARY-media@media.invalid/test?sig=CANARY-media-query",
        "consent_media_uri": "https://media.invalid/consent?ticket=CANARY-consent-query",
    })
    base = "/api/outbound/campaigns/" + campaign["id"]
    source = io.StringIO()
    writer = csv.writer(source)
    writer.writerow(["name", "phone_number", "custom_vars"])
    writer.writerow([PUBLIC, "+15555550101", json.dumps({
        "business": PUBLIC, "nested": {"db_pwd": "CANARY-lead-pass"},
        "item": "postgres://user:CANARY-lead-url@fixture.invalid/db",
    })])
    await store.import_leads_csv(campaign["id"], source.getvalue().encode())
    for path in (base, base + "/leads", "/api/calls/" + record_id,
                 "/api/calls/export/json", "/api/calls/export/csv"):
        try:
            status, body = await _request(app, path, token)
            _assert_clean(body)
            assert status == 200 and PUBLIC.encode() in body
        except Exception as exc:
            report["errors"].append(f"Business data {path}: {_case_failure(exc)}")


async def _scan_viewer_and_tools(app, report, record, revision, paths, schema, query_samples, assistant):
    from fastapi.routing import iter_route_contexts
    from services.accounts import AccountStore
    from services.route_policy import policy_of
    from services.service_identities import issue_service_token

    store = AccountStore()
    password = secrets.token_urlsafe(24)
    viewer = store.create("scan-viewer", password, "viewer")
    admin_password = secrets.token_urlsafe(24)
    administrator = store.create("scan-administrator", admin_password, "admin")
    admin_form = urlencode({"username": administrator.username, "password": admin_password}).encode()
    status, response = await _request(app, "/api/auth/login", form=admin_form)
    assert status == 200
    named_admin_token = json.loads(response)["access_token"]
    status, response = await _request(app, "/api/chat/phone-lines", named_admin_token)
    assert status == 200
    _assert_clean(response)
    assert json.loads(response)["coverage"] == "unknown"
    status, response = await _request(app, "/api/frogman/settings", named_admin_token)
    assert status == 200
    status, response = await _request(
        app, "/api/frogman/settings", named_admin_token, method="PUT",
        payload={"enabled": False, "expected": json.loads(response)["version"],
                 "origin": "https://connector.example.invalid", "token": SHAPES["frogman-token"]},
    )
    assert status == 200 and json.loads(response)["token_set"] is True
    _assert_clean(response)
    for route in ("/api/frogman/groups", "/api/frogman/settings", "/api/frogman/status"):
        status, response = await _request(app, route, named_admin_token)
        assert status == 200
        _assert_clean(response)
    form = urlencode({"username": viewer.username, "password": password}).encode()
    status, body = await _request(app, "/api/auth/login", form=form)
    assert status == 200, "Synthetic viewer login failed"
    credential = json.loads(body)["access_token"]
    for label, route in (("detail", "/api/assistant/proposals/" + report["proposal_id"]),
                         ("list", "/api/assistant/proposals")):
        status, body = await _request(app, route, credential)
        _assert_clean(body)
        view = json.loads(body)
        rows = [view] if label == "detail" else view["proposals"]
        assert status == 200 and any(row["id"] == report["proposal_id"] for row in rows)
        assert all(not {"changes", "reasons", "summary", "requested_by"}.intersection(row) for row in rows)
        report["proposal_checks"].append("viewer " + label)
    for label, path in (("inspect", "/api/agents/import/inspect"), ("import", "/api/agents/import")):
        status, body = await _request(app, path, credential, method="POST", payload={"api_key": "CANARY-INLINE"})
        _assert_clean(body)
        assert status == 403
        report["agent_file_checks"].append("viewer " + label + " refusal")
    policies = {r.path: policy_of(r.route) for r in iter_route_contexts(app.routes) if "GET" in (r.methods or ())}
    dynamic = {
        f"/api/calls/{record.id}": "/api/calls/{record_id}", "/api/calls/release-scan/stages": "/api/calls/{call_id}/stages",
        "/api/agents/row_fixture/export": "/api/agents/{slug}/export",
        "/api/agents/row_fixture": "/api/agents/{slug}", f"/api/changes/{revision}": "/api/changes/{rev}",
        "/api/v1/calls/release-scan": "/api/v1/calls/{id}", "/api/v1/calls/release-scan/stages": "/api/v1/calls/{id}/stages",
        "/api/v1/agents/row_fixture": "/api/v1/agents/{slug}", f"/api/v1/changes/{revision}": "/api/v1/changes/{rev}",
    }
    from services import alerts, api_tokens

    # Seed a genuinely open call alert and a config-only alert. Safe schema
    # and authorization assertions then operate on populated Home/v1/tool reads.
    now = datetime.now(timezone.utc).timestamp()
    claim = alerts._claim(now)
    assert claim
    alerts._apply(claim, alerts.Facts(agents={"row_fixture":{"failed":2,"unknown":0},
                                              PRIVATE_TRANSCRIPT:{"failed":3,"unknown":0}}, gap=True), now)
    health_token = api_tokens.issue(store, name="fixture health", scopes=["config.read"], expires_at=None,
                                    actor="fixture", creator_id=administrator.id)["token"]
    status, body = await _request(app, "/api/v1/health", health_token)
    assert status == 200
    _assert_clean(body)
    assert {row["kind"] for row in json.loads(body)["alerts"]} == {"history_gap"}
    assert b"row_fixture" not in body

    viewer_paths = sorted(paths | dynamic.keys() | {"/", "/index.html", ASSET})
    for path in viewer_paths:
        status = None
        try:
            template = dynamic.get(path, path)
            rule = policies.get(template) if template in policies else policies["/{full_path:path}"]
            params = schema.get(template, {}).get("get", {}).get("parameters", ())
            query = {p["name"]:query_samples[p["name"]] for p in params if p["in"] == "query" and p.get("required")}
            status, body = await _request(app, path, credential, query=query)
            _assert_clean(body)
            assert PRIVATE_CALLER.encode() not in body and PRIVATE_TRANSCRIPT.encode() not in body
            if rule.kind in ("admin","service","session") or rule.kind == "cap" and not viewer.capabilities.issuperset(rule.names):
                assert status == 403
            elif rule.kind == "credential":
                assert status in (401,403)
            else:
                assert status == OFFLINE_STATUS.get(path, 200)
            if path == "/api/agents/row_fixture/export":
                item = json.loads(body)["agent"]
                assert item["slug"] == "row_fixture" and item["note"] == "Restricted Agent projection."
                assert PUBLIC.encode() not in body and item["greeting"] is item["prompt"] is None
                assert item["tools"] == [] and item["advanced"] == {}
                report["agent_file_checks"].append("viewer export")
            if path == "/api/assistant/gate":
                assert status == 403
                report["agent_file_checks"].append("viewer model gate refusal")
            if path in {"/api/alerts", "/api/v1/health"}:
                alerts_page = json.loads(body)["alerts"]
                assert {row["kind"] for row in alerts_page} == {"agent_failing", "history_gap"}
                assert all("acknowledged_by" not in row for row in alerts_page)
                if path == "/api/v1/health":
                    assert all(set(row) == {"id","kind","subject","severity","summary","href"} for row in alerts_page)
            if path == f"/api/calls/{record.id}":
                assert json.loads(body)["call_id"] == record.call_id and "conversation_history" not in json.loads(body)
            if path == "/api/v1/calls/release-scan":
                assert json.loads(body)["call"]["call_id"] == record.call_id and b"conversation_history" not in body
        except Exception as exc:
            report["errors"].append(f"Viewer GET {path}: HTTP {status}, {_case_failure(exc)}")

    from retired_gateway import legacy_token
    gateway = legacy_token()
    inputs = {"list_calls": {}, "call_stats": {}, "list_active_calls": {}, "get_call": {"call_id": record.call_id},
        "get_call_stages": {"call_id": record.call_id}, "compare_calls": {"call_id": record.call_id},
        "get_call_logs": {"call_id": record.call_id}, "latency_by_stack": {}, "system_health": {}, "provider_health": {},
        "list_agents": {}, "search_knowledge": {"query":"fixture hours"}, "get_agent": {"slug": "row_fixture"}, "effective_settings": {"section": "llm"},
        "list_changes": {}, "get_change": {"rev": revision}}
    from services import mcp_settings
    from api.mcp_server import VERSION
    mcp_settings.set_enabled(True, expected=False, actor="release scanner")
    for content in (False, True):
        scopes = ["mcp", "config.read", "calls.read"] + (["calls.content"] if content else [])
        issued = api_tokens.issue(store, name="MCP release fixture", scopes=scopes, expires_at=None,
                                  actor="release scanner", creator_id=administrator.id)["token"]
        headers = {"Accept":"application/json, text/event-stream", "MCP-Protocol-Version":VERSION}
        for name, arguments in inputs.items():
            payload = {"jsonrpc":"2.0", "id":1, "method":"tools/call", "params":{"name":name,"arguments":arguments}}
            status, body = await _request(app, "/api/v1/mcp", issued, payload=payload, extra_headers=headers)
            _assert_clean(body)
            assert status == 200 and issued.encode() not in body
            message = json.loads(body)
            if name == "search_knowledge" or (name == "get_call_logs" and not content):
                assert message["error"]["code"] == -32602
                continue
            assert "result" in message and not message["result"].get("isError")
            if not content:
                assert PRIVATE_CALLER.encode() not in body and PRIVATE_TRANSCRIPT.encode() not in body
            if name == "get_call":
                detail = json.loads(message["result"]["content"][0]["text"])["call"]
                assert ("conversation_history" in detail) == content
    report["mcp_tool_checks"] = 2 * len(inputs)
    from services.pbx_state import PBXStateClient, PBXState
    async def unknown_pbx(self):
        return PBXState(coverage={"state":"unknown","since":float(now)})
    PBXStateClient.read = unknown_pbx  # Isolated scanner process; no engine read.
    inputs = {**inputs, "find_contact": {"name": "Privacy Fixture"},
              "pbx_trunk_status":{}, "pbx_extension_status":{}, "pbx_live_calls":{}, "pbx_diagnose":{"subject":"pbx"}}
    checked = 0
    for mode, token, headers in (("assistant", assistant, {}), ("gateway-viewer", gateway, {"X-AVA-On-Behalf-Of": viewer.id}),
                               ("gateway-admin", gateway, {"X-AVA-On-Behalf-Of": administrator.id})):
        status, discovery = await _request(app, "/api/assistant/tools", token, extra_headers=headers)
        if mode.startswith("gateway-"):
            assert status in (401, 403)
            _assert_clean(discovery)
            for name, args in inputs.items():
                status, response = await _request(app, "/api/assistant/tools/" + name, token, payload=args, extra_headers=headers)
                assert status in (401, 403)
                _assert_clean(response)
                checked += 1
            continue
        assert status == 200
        _assert_clean(discovery)
        offered = {spec["function"]["name"] for spec in json.loads(discovery)["tools"]}
        assert offered == set(inputs) - {"get_call_logs", "find_contact"}
        for name, args in inputs.items():
            status = None
            try:
                status, response = await _request(app, "/api/assistant/tools/" + name, token, payload=args, extra_headers=headers)
                _assert_clean(response)
                assert PRIVATE_CALLER.encode() not in response and PRIVATE_TRANSCRIPT.encode() not in response
                assert status == (200 if name in offered else 403)
                if name == "get_call":
                    detail = json.loads(response)["call"]
                    assert detail["call_id"] == record.call_id
                    assert "conversation_history" not in detail
                    assert detail["caller_number"].endswith("0143")
                if name == "system_health":
                    public_alerts = json.loads(response)["alerts"]
                    assert {row["kind"] for row in public_alerts} == {"agent_failing", "history_gap"}
                    assert all(set(row) == {"id","kind","subject","severity","summary","href"} for row in public_alerts)
                if name == "get_call_stages":
                    assert json.loads(response)["found"] and len(json.loads(response)["stages"]) == 9
                if name == "get_agent":
                    assert json.loads(response)["agent"]["slug"] == "row_fixture"
                if name == "get_change":
                    assert json.loads(response)["revision"]["rev"] == revision
            except Exception as exc:
                report["errors"].append(f"{mode} tool {name}: HTTP {status}, {_case_failure(exc)}")
            checked += 1
    return len(viewer_paths), checked


async def _scan(root, report):
    from fastapi.routing import iter_route_contexts
    from services import frontend_static

    private = root / "private-admin"
    private.mkdir(mode=0o700)
    os.environ["AAVA_ADMIN_STATE_DIR"] = str(private)
    names = _fixture(root)
    _isolate(root)
    from dotenv import load_dotenv
    load_dotenv(root / ".env")
    import auth

    from services import bot_control, call_ava
    bot_control.configure({"expected":0, "enabled":True, "telegram_token":"123456789:CANARY-TELEGRAM-BOT-TOKEN",
                           "license_key":"ava-license-v1.CANARY-BOT-LICENSE.fixture"}, actor="scanner")
    with patch.object(call_ava, "_new_pin", return_value="038594"):
        SHAPES["phone-pin"] = call_ava.read(reveal=True)["pin"]
    password = secrets.token_urlsafe(32)
    auth.save_users({"scanner": {"username": "scanner", "hashed_password": auth.get_password_hash(password)}})
    mount = frontend_static.mount_frontend
    with patch.object(frontend_static, "mount_frontend", lambda app, _: mount(app, root / "static")):
        from main import app

    from api import config, outbound
    from src.core.call_history import CallRecord, get_call_history_store
    outbound._media_dir = lambda: str(root / "media")
    config.PROVIDER_SECRETS_ROOT = str(root / "credential-files" / "providers")
    now = datetime.now(timezone.utc)
    record = CallRecord(call_id="release-scan", start_time=now, end_time=now,
                        caller_number=PRIVATE_CALLER, conversation_history=[{"role":"user","content":PRIVATE_TRANSCRIPT}],
                        call_metadata={"label": PUBLIC, "order_key": "CANARY-order-key",
                                       "link": "ssh://user:CANARY-call@fixture.invalid/x"},
                        external_metadata={"nested": [{"session_token": "CANARY-vici"}]})
    assert await get_call_history_store().save(record)
    record = await get_call_history_store().get_by_call_id("release-scan")

    form = urlencode({"username": "scanner", "password": password}).encode()
    status, result = await _request(app, "/api/auth/login", form=form)
    assert status == 200, "synthetic user login failed"
    token = json.loads(result)["access_token"]

    # Seed a real journal entry, then inspect its authenticated response and
    # SQLite storage, including the WAL if it exists. The reporting DSN is
    # kept valid while exercising a credential rotation with distinct values.
    from services.config_actor import Actor
    from services.config_writers import write_env
    rotated = "postgresql://fixture:CANARY-ROTATED-REVISION@database.example.invalid/reporting"
    revision = write_env({"AAVA_EXPORT_DB_URL": rotated}, actor=Actor("scanner", "user"), summary="Reporting settings")
    status, body = await _request(app, f"/api/changes/{revision}", token)
    assert status == 200
    _assert_clean(body)
    details = json.loads(body)
    assert details["has_secret_change"] and details["changes"] == [
        {"path": "AAVA_EXPORT_DB_URL", "before": {"secret": True}, "after": {"secret": True}}]
    from services.revisions import RevisionStore
    db = RevisionStore().path
    for artifact in db.parent.glob(db.name + "*"):
        _assert_clean(artifact.read_bytes())

    await _scan_business_data(app, token, report, record.id)
    agent_requests = await _scan_agent_rows(app, token, report)
    await _scan_agent_files(app, token, report)
    await _scan_proposal(app, token, report)
    from services.service_identities import issue_service_token
    assistant_token = issue_service_token("assistant")
    paths = {route.path for route in iter_route_contexts(app.routes)
             if "GET" in (route.methods or ()) and "{" not in route.path}
    schema = app.openapi()["paths"]
    documented = {path for path, methods in schema.items() if "get" in methods and "{" not in path}
    assert documented <= paths
    assert OFFLINE_STATUS.keys() <= paths
    assert {"/docs", "/redoc", "/openapi.json", "/api/config/env", "/api/config/export", "/api/system/live-status/stream"} <= paths
    stats = Counter()
    query_samples = {"path": "Fixture.md", "agent": "row_fixture", "section": "deprecations", "media_uri": "sound:ai-generated/scan", "q": "setup", "call_id": "release-scan", "type": "tts", "provider": "fixture"}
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
            credential = {"/v1/models": os.environ["AAVA_SPEECH_API_KEY"],
                          "/api/assistant/tools": assistant_token}.get(path, token)
            query = {key: query_samples[key] for key in required}
            boundary = patch("docker.from_env", return_value=docker_client) if path in {"/api/config/env/status", "/api/config/env/pending"} else nullcontext()
            if path == "/api/config/state":
                # The scanner already runs with its own synthetic dotenv, stores, and network
                # guard. Execute the real read projection here because the guard forbids children.
                from migrations.m4_agent_text import _report
                from src.config import load_config
                def scan_ownership(mode, db_path):
                    assert mode == "report"
                    return _report(load_config(str(root / "config/ai-agent.yaml")), db_path)
                boundary = patch("migrations.m4_agent_text._worker", scan_ownership)
            with boundary:
                status, body = await _request(app, path, credential, query=query)
            if path == "/api/call-ava":
                projection = json.loads(body)
                assert projection.pop("pin") == SHAPES["phone-pin"]
                _assert_clean(json.dumps(projection).encode())
            else:
                _assert_clean(body)
            # The recovery account cannot read these named-administrator views.
            # Both successful responses are scanned with a named account above.
            named_admin_only = {"/api/chat/phone-lines", "/api/frogman/groups"}
            expected = 403 if path in named_admin_only else OFFLINE_STATUS.get(path, 200)
            assert status == expected
            if status == 422:
                assert not isinstance(json.loads(body).get("detail"), list), "required query input failed validation"
            if path == "/api/assistant/gate":
                assert json.loads(body) == {"open": False, "reason": "assistant_off_or_unavailable",
                                            "provider": None, "model": None, "last_run": None}
                report["agent_file_checks"].append("read-only model gate")
            if path == "/api/assistant/tools":
                offered = {item["function"]["name"] for item in json.loads(body)["tools"]}
                assert "get_call_stages" in offered and "get_call_logs" not in offered
                assert (await _request(app, path, token))[0] == 403
            if path in {"/api/config", "/api/config/"}:
                tool = json.loads(body)["in_call_tools"]["release_lookup"]
                assert tool["url"] == {"origin": "https://hooks.example.invalid", "set": True}
                assert tool["headers"]["Content-Type"] == "application/json"
            if path in {"/api/config", "/api/config/", "/api/config/yaml", "/api/config/env", "/", "/index.html", ASSET}:
                assert status == 200 and PUBLIC.encode() in body, "missing public fixture control"
            if path == "/api/config/env":
                env = json.loads(body)
                assert all(env[name] == {"set": True} for name in names)
                for name in ("CALENDLY_TOKEN_PATH", "GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_CALENDAR_CREDENTIALS"):
                    assert env[name] == str(root / "credential-files" / (name.lower() + ".json"))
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
            report["errors"].append(f"GET {path}: HTTP {status}, {_case_failure(exc)} (line {line})")
    editor_requests = 0
    try:
        editor_requests = await _scan_editor_roundtrip(app, token, root)
    except Exception as exc:
        report["errors"].append(f"Structural editor round-trip: {_case_failure(exc)}")
    actions = await _scan_configuration_actions(app, token, root, report)
    configured = await _scan_docker_success(app, token, docker_client, report)
    viewer_count, tool_count = await _scan_viewer_and_tools(app, report, record, revision, paths, schema, query_samples, assistant_token)
    report["summary"] = (
        f"{viewer_count} viewer responses and {tool_count} service-tool responses, "
        f"{len(paths)} fixed GET routes + 3 frontend probes, "
        f"{len(names)} sample credential names, HTTP {dict(stats)}, {configured} configured Docker/update probes, {agent_requests} agent requests, {actions} configuration requests, {editor_requests} structural editor requests"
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
