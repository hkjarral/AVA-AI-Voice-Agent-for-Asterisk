"""Exercise the real ASGI policy for every mounted method, without executing mutations."""
import asyncio
import hashlib
from collections import Counter
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
from unittest.mock import AsyncMock, patch

from reviewed_access import differences, reviewed_routes
from test_no_secret_in_responses import ASSET, BACKEND, REPO, _fixture, _isolate, _request


def test_mounted_routes_with_session_bearer_phone_and_chat_identities(tmp_path):
    result = subprocess.run([sys.executable, __file__, str(tmp_path)], cwd=tmp_path,
        env={"PYTHONPATH":os.pathsep.join(map(str,(BACKEND,REPO))),"PYTHONDONTWRITEBYTECODE":"1",
             "TMPDIR":str(tmp_path),"PROJECT_ROOT":str(tmp_path),"PATH":os.defpath,"ENABLE_API_DOCS":"true"},
        capture_output=True, timeout=120)
    receipt = tmp_path / "route-access.json"
    assert receipt.is_file(), f"Route matrix worker exited {result.returncode}"
    report = json.loads(receipt.read_text())
    assert not report["errors"], "\n".join(report["errors"])
    assert report.get("engine_phone_routes") == ["POST /internal/call-ava/revoke", "POST /internal/call-ava/tools/{name}", "POST /internal/call-ava/verify"]
    assert report.get("chat_routes") == ["POST /internal/chat/control", "POST /internal/chat/deliveries", "POST /internal/chat/live-calls", "POST /internal/chat/message", "POST /internal/chat/proposal-decision", "POST /internal/chat/redeem"]
    assert report.get("agent_cancel_route") == "POST /internal/agent/cancel_pending"
    assert report.get("agent_intent_route") == "POST /internal/agent/intent"
    assert report.get("viewer_agent_export") == "/api/agents/row_fixture/export"
    assert result.returncode == 0
    print("Mounted route matrix", json.dumps(report["counts"], sort_keys=True))


def concrete(path):
    if path == "/api/agents/{slug}/export":
        return "/api/agents/row_fixture/export"
    if path == "/assets":
        return ASSET
    if path == "/{full_path:path}":
        return "/index.html"
    return re.sub(r"\{[^}]+\}", "17", path)


def expected(identity, path, rule):
    if identity == "gateway":
        return False
    service = rule == "service(assistant)"
    if service or identity in ("assistant", "gateway"):
        return service and identity == "assistant"
    if identity == "api_token":
        return path == "/api/v1/openapi.json" or (path.startswith("/api/v1/") and rule == "cap(calls.read)")
    if rule == "public":
        return True
    if identity == "viewer":
        return rule in ("authenticated", "cap(calls.read)", "cap(config.read)")
    return rule == f"credential({identity})"


async def check_open_stream(viewer, store, token):
    """Consume the real SSE iterator across a named account disablement."""
    from starlette.requests import Request
    from api import live_status
    from services import principal

    queue = asyncio.Queue()
    event = {"id": 1, "event": "snapshot", "data": {"summary": {"state": "ready"},
             "components": {"ai_engine": {"state": "ready", "details": {"note": "synthetic private note"}}}}}
    request = Request({"type": "http", "method": "GET", "path": "/api/system/live-status/stream",
                       "headers": [(b"authorization", ("Bearer " + token).encode())]})
    before = await principal.get_principal(request)
    assert before.id == viewer.id
    now = [200.]
    with patch.object(principal, "_clock", lambda: now[0]), patch.object(request, "is_disconnected", AsyncMock(return_value=False)), \
            patch.object(live_status, "_ensure_probe_loop"), \
            patch.object(live_status.status_hub, "subscribe", AsyncMock(return_value=queue)), \
            patch.object(live_status.status_hub, "unsubscribe", AsyncMock()) as unsubscribe:
        response = await live_status.stream_live_status(request, before)
        queue.put_nowait(event)
        first = await anext(response.body_iterator)
        assert "ai_engine" in first and "synthetic private note" not in first
        store.set_disabled(viewer.id, True)
        now[0] += 31
        queue.put_nowait(event)
        assert await anext(response.body_iterator, None) is None
        unsubscribe.assert_awaited_once_with(queue)


async def exercise(root, report):
    _fixture(root)
    _isolate(root)
    os.environ["AVA_CHAT_BOT_PEER_IP"] = "172.31.4.2"
    from dotenv import load_dotenv
    load_dotenv(root / ".env")
    from fastapi import Depends, HTTPException, Request
    from fastapi.routing import iter_route_contexts
    from services import api_tokens, frontend_static, mcp_settings, route_policy
    from services.accounts import AccountStore
    from services.principal import get_principal
    from services.service_identities import issue_service_token
    import auth
    auth.save_users({})
    mount = frontend_static.mount_frontend
    with patch.object(frontend_static, "mount_frontend", lambda app, _: mount(app, root/"static")):
        from main import app

    store = AccountStore()
    mcp_settings.set_enabled(True, expected=False, actor="matrix-admin")
    viewer = store.create("matrix-viewer", secrets.token_urlsafe(24), "viewer")
    issued = api_tokens.issue(store,name="matrix-read",scopes=["calls.read"],expires_at=None,
                              actor="matrix-admin",creator_id=viewer.id)
    from api.live_status import _push_token
    from retired_gateway import legacy_token
    identities = {
        "viewer": (auth.create_access_token({"sub":"u:"+viewer.id,"tv":viewer.token_version}), {}),
        "assistant": (issue_service_token("assistant"), {}),
        "gateway": (legacy_token(), {"X-AVA-On-Behalf-Of":viewer.id}),
        "api_token": (issued["token"], {}),
        "speech": (os.environ["AAVA_SPEECH_API_KEY"], {}),
        "engine_push": (_push_token(), {}),
    }
    # Exercise the mounted reader with a real row before the policy-only sweep.
    from agents_store import AgentsStore
    from test_no_secret_in_responses import PUBLIC, _agent_fixture, _assert_clean
    with AgentsStore() as agents:
        agents.create(**_agent_fixture("row_fixture"))
    export_path = concrete("/api/agents/{slug}/export")
    status, body = await _request(app, export_path, identities["viewer"][0])
    _assert_clean(body)
    assert status == 200 and PUBLIC.encode() not in body
    item = json.loads(body)["agent"]
    assert item["slug"] == "row_fixture" and item["note"] == "Restricted Agent projection."
    report["viewer_agent_export"] = export_path
    labels = []
    async def after_real_policy(request: Request, principal=Depends(get_principal)):
        await route_policy.enforce(request, principal)
        labels.append(request.scope["endpoint"])
        raise HTTPException(418, "Policy admitted the fixture")
    app.dependency_overrides[route_policy.enforce] = after_real_policy
    from tools.list_routes import inventory, methods_for
    routes = {(r.path, method): r for r in iter_route_contexts(app.routes) for method in methods_for(r)}
    counts = {name: Counter() for name in identities}
    matrix = list(inventory(app))
    assert any(rule == "credential(speech)" for _, _, rule in matrix)
    assert {path for _,path,rule in matrix if rule == "service(assistant)"} == {"/api/assistant/tools","/api/assistant/tools/{name}"}
    assert any(path == "/api/v1/calls/{id}" for _,path,_ in matrix)
    # Both progress and destructive cleanup remain administrator-only.
    cleanup_routes = {(m,p):r for m,p,r in matrix if p == "/api/system/docker/prune"}
    assert cleanup_routes == {("GET", "/api/system/docker/prune"): "admin", ("POST", "/api/system/docker/prune"): "admin"}
    reviewed = reviewed_routes()
    report["errors"].extend(differences({(m, p): r for m, p, r in matrix}, reviewed))
    # Sign with a separate synthetic engine identity and exercise each mounted route.
    from src.core import phone_pairing
    from src.core.admin_request_auth import AdminRequestVerifier
    private = root / "phone-private"
    private.mkdir(mode=0o700)
    trust = root / "phone-trust"
    trust.mkdir()
    with patch.object(phone_pairing, "PRIVATE_DIR", private), patch.object(phone_pairing, "PUBLIC_KEY", trust/"phone.pub"):
        assert phone_pairing.ensure_phone_pairing() == "paired"
        app.state.phone_verifier = AdminRequestVerifier(phone_pairing.PUBLIC_KEY)
        accepted = []
        for method, path, rule in matrix:
            target = concrete(path).replace("/internal/call-ava/tools/17", "/internal/call-ava/tools/system_health")
            is_phone = rule == "credential(engine-phone)"
            signing_path = target if is_phone else "/internal/call-ava/verify"
            payload = ({"call_id":"fixture", "grant":"a"*43, "arguments":{}} if "/tools/" in signing_path
                       else {"call_id":"fixture", "grant":"a"*43} if signing_path.endswith("/revoke")
                       else {"call_id":"fixture", "caller_extension":"", "digits":""})
            body, headers = phone_pairing.signed_phone_json("POST", "http://127.0.0.1"+signing_path, payload)
            if method == "WS":
                from starlette.testclient import TestClient
                from starlette.websockets import WebSocketDisconnect
                try:
                    with TestClient(app).websocket_connect(target, headers=headers):
                        raise AssertionError("Phone signer admitted to a browser WebSocket")
                except WebSocketDisconnect as exc:
                    assert exc.code == 1008
                continue
            async def loopback(scope, receive, send):
                scope = {**scope, "ava.socket_peer":("127.0.0.1", 1234),
                         "headers":[(k,v) for k,v in scope["headers"] if k not in (b"host",b"content-type")]
                                   + [(b"host",b"127.0.0.1"),(b"content-type",b"application/json")]}
                await app(scope, receive, send)
            labels.clear()
            status, _ = await _request(loopback, target, method="GET" if method=="MOUNT" else method,
                                        form=body, extra_headers=headers)
            if is_phone:
                assert status == 418 and labels == [routes[path,method].endpoint]
                accepted.append(method+" "+path)
            else:
                assert status == 403 and not labels, (method,path,status)
        report["engine_phone_routes"] = sorted(accepted)
    # A genuine signature on a bot protocol request has no authority on other routes.
    from services.chat_boundary import ChatVerifier, PATHS as chat_paths
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    from src.core.admin_request_auth import signature_input, signed_timestamp
    signer = Ed25519PrivateKey.generate()
    public = root / "bot.pub"
    public.write_bytes(signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw))
    public.chmod(0o644)
    app.state.chat_verifier = ChatVerifier(public)
    body = b'{}'
    admitted_chat = []
    for method, path, rule in matrix:
        dest = path if path in chat_paths else "/internal/chat/message"
        stamp, nonce = signed_timestamp(), secrets.token_hex(16)
        digest = hashlib.sha256(body).hexdigest()
        headers = {"Content-Type":"application/json", "X-AVA-Nonce":nonce, "X-AVA-Timestamp":stamp,
                   "X-AVA-Content-SHA256":digest, "X-AVA-Signature":signer.sign(signature_input('POST',dest,body,stamp,nonce)).hex()}
        if method == "WS":
            from starlette.testclient import TestClient
            from starlette.websockets import WebSocketDisconnect
            try:
                with TestClient(app).websocket_connect(concrete(path), headers=headers):
                    raise AssertionError("Chat signature admitted to a browser WebSocket")
            except WebSocketDisconnect as exc:
                assert exc.code == 1008
            continue
        async def bridge(scope, receive, send):
            scope = {**scope, "ava.socket_peer": ("172.31.4.2",1234),
                     "headers": [(k,v) for k,v in scope['headers'] if k != b'content-type'] + [(b'content-type',b'application/json')]}
            await app(scope, receive, send)
        labels.clear()
        status, _ = await _request(bridge, concrete(path), method="GET" if method == "MOUNT" else method,
                                   form=body, extra_headers=headers)
        if path in chat_paths and method == 'POST':
            assert status == 418 and labels == [routes[path,method].endpoint], (method, path, status)
            admitted_chat.append(method + ' ' + path)
        else:
            assert status in (401,403) and not labels, (method,path,status)
    report['chat_routes'] = sorted(admitted_chat)
    # This changes owner-held approval state: only an agent-signed request can
    # pass the policy, never a generic read capability or another signer.
    from agent.signing import AgentKey
    from services.agent_boundary import AgentVerifier
    agent_key=AgentKey()
    app.state.agent_verifier=AgentVerifier(agent_key.write(root/'matrix-agent.json'))
    for label,path in (('agent_cancel_route','/internal/agent/cancel_pending'),
                       ('agent_intent_route','/internal/agent/intent')):
        assert reviewed['POST',path]=='service(agent)'
        headers=agent_key.headers(path,body)
        labels.clear()
        status,_=await _request(bridge,path,method='POST',form=body,extra_headers=headers)
        assert status==418 and labels==[routes[path,'POST'].endpoint]
        report[label]='POST '+path

    for method, path, rule in matrix:
        route = routes[path, method]
        if method == "WS":
            from starlette.testclient import TestClient
            from api import agent_audio_test
            with patch.object(agent_audio_test, "_upstream") as upstream:
                for identity, (token, _) in identities.items():
                    with TestClient(app).websocket_connect(concrete(path), headers={"Origin":"http://testserver"}) as socket:
                        socket.send_json({"type":"start", "token":token})
                        assert socket.receive_json()["type"] == "error"
                    counts[identity]["refused"] += 1
                upstream.assert_not_called()
            continue
        if method != "MOUNT":
            if not any(dependency.call is route_policy.enforce for dependency in route.dependant.dependencies):
                report["errors"].append(f"{method} {path} lacks the application admission gate")
                continue
        elif path != "/assets":
            raise AssertionError("Unrecognized mounted resource")
        for identity, (token, headers) in identities.items():
            for actual_method in (("GET","HEAD") if method == "MOUNT" else (method,)):
                labels.clear()
                status, _ = await _request(app, concrete(path), token, method=actual_method, extra_headers=headers)
                allow = expected(identity, path, reviewed.get((method, path), "admin"))
                denied_statuses = (403,) if identity in ("assistant", "api_token") else (401, 403)
                if method == "MOUNT":
                    correct = status == 200 if allow else status in denied_statuses
                elif allow:
                    correct = status == 418 and labels == [route.endpoint]
                else:
                    correct = status in denied_statuses and not labels
                counts[identity]["admitted" if allow else "refused"] += 1
                if not correct:
                    report["errors"].append(f"{identity} {actual_method} {path} {rule} returned {status}")
    await check_open_stream(viewer, store, identities["viewer"][0])
    report["stream_revocation"] = "closed at next event after 31 s; subscriber removed"
    report["routes"] = sorted(matrix, key=lambda item: (item[1], item[0]))
    report["counts"] = {"registered":len(matrix),"per_identity":counts}
    assert {sum(group.values()) for group in counts.values()} == {len(matrix)+1}


if __name__ == "__main__":
    root = Path(sys.argv[1])
    receipt = {"errors":[], "counts":{}}
    try:
        asyncio.run(exercise(root, receipt))
    except Exception as exc:
        import traceback
        frame = traceback.extract_tb(exc.__traceback__)[-1]
        receipt["errors"].append(f"{type(exc).__name__} at {Path(frame.filename).name}:{frame.lineno}")
    (root / "route-access.json").write_text(json.dumps(receipt))
