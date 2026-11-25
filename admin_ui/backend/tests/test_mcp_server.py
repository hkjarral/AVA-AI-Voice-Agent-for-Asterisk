"""The mounted stateless endpoint uses real short-lived synthetic credentials."""
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from fastapi.middleware.cors import CORSMiddleware
import pytest

import auth
from api import mcp_server
from services import api_tokens, mcp_settings
from services.accounts import AccountStore
from services.route_policy import enforce

VERSION = "2025-11-25"
HEADERS = {"Accept": "application/json, text/event-stream", "MCP-Protocol-Version": VERSION}
SECRET = "PRIVATE-MCP-CANARY-fixture"
INIT = {"protocolVersion": VERSION, "clientInfo": {"name":"fixture", "version":"1"}, "capabilities":{}}


@pytest.fixture
def site(tmp_path, monkeypatch):
    (tmp_path/"private").mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path / "private"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(auth, "SECRET_KEY", "fixture-mcp-signing-key")
    auth.save_users({"admin":{"username":"admin","hashed_password":"unused"}})
    mcp_settings.set_enabled(True, expected=False, actor="fixture")
    app = FastAPI(dependencies=[Depends(enforce)])
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])
    app.add_middleware(mcp_server.MCPBoundary)
    app.include_router(mcp_server.router)
    def issue(scopes, **kw):
        return api_tokens.issue(AccountStore(), name="fixture", scopes=scopes, actor="admin", creator_id="recovery",
                                expires_at=kw.get("expires_at"))
    return TestClient(app), issue


def post(client, token, method, params=None, **kw):
    body = {"jsonrpc":"2.0", "id":1, "method":method}
    if params is not None:
        body["params"] = params
    return client.post("/api/v1/mcp", headers={**HEADERS,"Authorization":"Bearer "+token, **kw}, json=body)


def test_disabled_is_empty_before_auth_and_cors_including_preflight(site, monkeypatch):
    client, _ = site
    monkeypatch.setattr(mcp_settings,"is_enabled",lambda:False)
    for method in ("get", "post", "options", "delete"):
        for path in ("/api/v1/mcp", "/api/v1/mcp/"):
            response = getattr(client,method)(path,headers={"Origin":"http://localhost:3003","Access-Control-Request-Method":"POST"})
            assert response.status_code == 404 and response.content == b""
            assert not any(k.startswith("access-control-") for k in response.headers)


def test_auth_scope_creator_recheck_expiry_revocation_and_last_use(site,monkeypatch):
    client, issue = site
    assert client.post("/api/v1/mcp", json={}).status_code == 401
    token = issue(["calls.read"])
    assert post(client,token["token"],"tools/list").status_code == 403
    assert post(client, auth.create_access_token({"sub":"admin"}), "tools/list").status_code == 403
    now = datetime.now(timezone.utc)
    monkeypatch.setattr(api_tokens, "_now", lambda: now)
    token = issue(["mcp","calls.read"], expires_at=now+timedelta(seconds=10))
    assert post(client, token["token"], "tools/list").status_code == 200
    assert next(i for i in api_tokens.list_tokens(AccountStore()) if i["id"]==token["id"])["last_used_at"]
    now += timedelta(seconds=10)
    assert post(client,token["token"],"tools/list").status_code == 401
    token=issue(["mcp"])
    api_tokens.revoke(AccountStore(), token["id"], actor="admin")
    assert post(client,token["token"],"tools/list").status_code == 401


def test_handshake_then_scoped_registry_list_call_denied_and_redaction(site, monkeypatch):
    from assistant import registry
    from dataclasses import replace
    client, issue = site
    token = issue(["mcp","config.read"])["token"]
    init = post(client,token,"initialize",INIT)
    assert init.json()["result"]["protocolVersion"] == VERSION
    assert init.json()["result"]["capabilities"] == {"tools":{}}
    assert "mcp-session-id" not in init.headers
    notify = client.post("/api/v1/mcp",headers={**HEADERS,"Authorization":"Bearer "+token},
                         json={"jsonrpc":"2.0","method":"notifications/initialized"})
    assert notify.status_code == 202 and not notify.content
    tools = post(client,token,"tools/list").json()["result"]["tools"]
    names = {t["name"] for t in tools}
    assert "get_agent" in names and "get_call" not in names and not any(n.startswith("propose") for n in names)
    assert all(t["inputSchema"]["type"]=="object" for t in tools)
    registry.load_tools()
    async def private_agent(principal, args):
        assert principal.id != "assistant" and principal.kind == "token"
        return {"found":False, "agent":None}
    monkeypatch.setitem(registry.REGISTRY,"get_agent",replace(registry.REGISTRY["get_agent"],handler=private_agent))
    for method, arguments, allowed in (("get_agent",{"slug":"desk"},True),("get_call",{"call_id":SECRET},False),
                                       ("propose_agent_create",{},False),(SECRET,{},False),("get_agent",{"other":SECRET},False)):
        response = post(client,token,"tools/call",{"name":method,"arguments":arguments})
        assert response.status_code == 200 and SECRET not in response.text and token not in response.text
        assert ("result" in response.json()) == allowed


def test_method_version_size_and_origin_boundaries(site):
    client, issue = site
    token = issue(["mcp"])["token"]
    headers = {**HEADERS, "Authorization":"Bearer "+token}
    for origin in ("null","http://localhost:3003","https://example.invalid"):
        for method in ("post","options"):
            reply = getattr(client,method)("/api/v1/mcp",headers={**headers,"Origin":origin,"Access-Control-Request-Method":"POST"})
            assert reply.status_code == 403 and not any(k.startswith("access-control-") for k in reply.headers)
    assert client.get("/api/v1/mcp",headers=headers).status_code == 405
    assert post(client,token,"resources/list").json()["error"]["code"] == -32601
    assert post(client,token,"initialize",{**INIT,"protocolVersion":"1900-01-01"}).json()["error"]
    assert post(client,token,"tools/list",**{"MCP-Protocol-Version":"1900-01-01"}).status_code==400
    assert client.post("/api/v1/mcp",headers=headers,json=[{"jsonrpc":"2.0","id":1,"method":"tools/list"}]).json()["error"]["code"]==-32600
    assert client.post("/api/v1/mcp",headers={**headers,"Content-Type":"application/json"},content=b"{").json()["error"]["code"]==-32700
    assert client.post("/api/v1/mcp",headers={**headers,"Content-Type":"application/json"},content=(b" "*262145)).status_code==413
    assert client.post("/api/v1/mcp",headers={**headers,"Content-Type":"application/json"},content=iter([b" "*150000,b" "*150000])).status_code==413


def test_admission_shared_with_v1_and_records_only_bounded_metadata(site,monkeypatch):
    import sqlite3
    from api import v1
    from services import token_reads
    client, issue = site
    client.app.include_router(v1.router,prefix="/api/v1")
    monkeypatch.setattr(token_reads, "PER_TOKEN", 2)
    monkeypatch.setattr(token_reads, "GLOBAL", 3)
    monkeypatch.setattr(token_reads, "_clock", lambda: 6005.)
    token = issue(["mcp","config.read"])
    other = issue(["mcp","calls.read"])
    def rpc(item,name,args):
        return post(client,item["token"],"tools/call",{"name":name,"arguments":args})
    assert rpc(token,"get_agent",{"slug":"unavailable"}).status_code==200
    headers={"Authorization":"Bearer "+token["token"]}
    assert client.get("/api/v1/calls",headers=headers).status_code==403
    limited = rpc(token,"get_call",{"call_id":SECRET})
    assert (limited.status_code, limited.headers["retry-after"]) == (429,"55")
    assert rpc(other,SECRET,{}).json()["error"]
    assert client.get("/api/v1/calls", headers={"Authorization":"Bearer "+other["token"]}).status_code==429
    with sqlite3.connect(AccountStore().path) as db:
        entries=db.execute("SELECT token_id,tool,outcome,duration_ms FROM token_read_outcomes ORDER BY id").fetchall()
    assert [e[2] for e in entries] == ["ok","forbidden","rate_limited","forbidden","rate_limited"]
    assert all(e[0] in {token["id"],other["id"]} and e[3]>=0 for e in entries)
    assert SECRET not in str(entries) and token["token"] not in str(entries)
    monkeypatch.setattr(token_reads, "MAX_OUTCOMES",2)
    monkeypatch.setattr(token_reads, "_clock",lambda:6070.)
    rpc(token,"get_agent",{"slug":"desk"})
    with sqlite3.connect(AccountStore().path) as db:
        assert db.execute("SELECT COUNT(*) FROM token_read_outcomes").fetchone()[0]==2
    monkeypatch.setattr(token_reads, "_clock", lambda:6070.+8*86400)
    rpc(token,"get_agent",{"slug":"desk"})
    with sqlite3.connect(AccountStore().path) as db:
        assert db.execute("SELECT COUNT(*) FROM token_read_outcomes").fetchone()[0]==1


def test_official_streamable_http_client_over_loopback(site):
    import uvicorn
    from importlib.util import find_spec
    sdk = os.environ.get("MCP_SDK_TEST_PYTHON")
    if sdk is None and find_spec("mcp") is None:
        pytest.skip("Install the pinned test-only SDK or set MCP_SDK_TEST_PYTHON")
    client, issue = site
    token=issue(["mcp","config.read"])["token"]
    events = []
    async def instrument(scope, receive, send):
        if scope["type"]=="http" and scope["method"]=="POST":
            async def capture():
                message=await receive()
                if message.get("body"):
                    events.append(json.loads(message["body"])["method"])
                return message
            return await client.app(scope,capture,send)
        return await client.app(scope, receive, send)
    with socket.socket() as listener:
        listener.bind(("127.0.0.1",0))
        listener.listen()
        endpoint="http://127.0.0.1:"+str(listener.getsockname()[1])+"/api/v1/mcp"
        server=uvicorn.Server(uvicorn.Config(instrument,log_level="warning",lifespan="off",access_log=False))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[listener]},daemon=True)
        thread.start()
        try:
            until=time.monotonic()+4
            while not server.started and time.monotonic()<until:
                time.sleep(.01)
            assert server.started
            completed=subprocess.run([sdk or sys.executable,str(Path(__file__).with_name("mcp_sdk_client.py"))],
                input=json.dumps([endpoint,token]),text=True,capture_output=True,timeout=12,
                env={"PATH":os.defpath,"PYTHONNOUSERSITE":"1"})
            assert completed.returncode==0, completed.stderr.replace(token,"[redacted]")
        finally:
            server.should_exit=True
            thread.join(4)
        assert not thread.is_alive()
    assert events == ["initialize","notifications/initialized","tools/list","tools/call","tools/call"]


def test_preupgrade_token_can_use_v1_after_restart_without_visiting_settings(site):
    import sqlite3
    from api import v1
    client, issue = site
    token = issue(["config.read"])
    client.app.include_router(v1.router,prefix="/api/v1")
    with sqlite3.connect(AccountStore().path) as db:
        db.execute("DROP TABLE token_read_windows")
        db.execute("DROP TABLE token_read_outcomes")
        db.execute("PRAGMA user_version=8")
        db.execute("DELETE FROM schema_migrations WHERE version=9")
    response=client.get("/api/v1/agents/desk",headers={"Authorization":"Bearer "+token["token"]})
    assert response.status_code==200 and response.json()["found"] is False


def test_generated_guide_matches_shipped_registry_and_release_scope():
    from scripts.gen_mcp_docs import ROOT, render
    assert render() == (ROOT / "docs/mcp-server.md").read_text()
    assert all(not name.startswith("propose") for name in mcp_server.READ_TOOLS)


@pytest.mark.asyncio
async def test_idle_install_prunes_expired_outcomes_without_a_new_invocation(site,monkeypatch):
    import asyncio
    import sqlite3
    from services import token_reads
    client, issue = site
    token = issue(["mcp","config.read"])
    monkeypatch.setattr(token_reads,"_clock",lambda:6005.)
    post(client,token["token"],"tools/call",{"name":"get_agent","arguments":{"slug":"absent"}})
    path = AccountStore().path
    now = [6005.]
    monkeypatch.setattr(token_reads,"_clock",lambda:now[0])
    def count():
        with sqlite3.connect(path) as db:
            return db.execute("SELECT count(*) FROM token_read_outcomes").fetchone()[0]
    async with token_reads.retention(interval=.01):
        assert count()==1
        now[0]+=8*86400
        for _ in range(100):
            await asyncio.sleep(.01)
            if count()==0:
                break
    assert count()==0


def test_invalid_tool_envelope_is_charged_and_recorded_without_storing_its_content(site,monkeypatch):
    import sqlite3
    from services import token_reads
    client, issue=site
    token=issue(["mcp","config.read"])
    monkeypatch.setattr(token_reads,"PER_TOKEN",1)
    response=post(client,token["token"],"tools/call",{"name":"get_agent","arguments":[SECRET]})
    assert response.json()["error"]["code"] == -32602 and SECRET not in response.text
    assert post(client,token["token"],"tools/call",{"name":"get_agent","arguments":{}}).status_code==429
    with sqlite3.connect(AccountStore().path) as db:
        assert db.execute("SELECT tool,outcome FROM token_read_outcomes ORDER BY id").fetchall()==[
            ("get_agent","bad_args"),("get_agent","rate_limited")]


def test_demoting_the_creator_suspends_transport_scope(site):
    client,_ = site
    store=AccountStore()
    account=store.create("mcp-creator","temporary-fixture-password","admin")
    token=api_tokens.issue(store,name="fixture",scopes=["mcp","calls.read"],expires_at=None,
                           actor="fixture",creator_id=account.id)
    assert post(client,token["token"],"tools/list").status_code==200
    store.update(account.id,role="viewer",extra_capabilities=[])
    assert post(client,token["token"],"tools/list").status_code==401


def test_invalid_v1_tool_query_and_valid_mcp_call_share_the_same_budget(site,monkeypatch):
    import sqlite3
    from api import v1
    from services import token_reads
    client,issue=site
    client.app.include_router(v1.router,prefix="/api/v1")
    token=issue(["mcp","calls.read"])
    monkeypatch.setattr(token_reads,"PER_TOKEN",1)
    bad=client.get("/api/v1/calls?limit=invalid",headers={"Authorization":"Bearer "+token["token"]})
    assert bad.status_code==422
    assert post(client,token["token"],"tools/call",{"name":"get_call","arguments":{"call_id":"desk"}}).status_code==429
    with sqlite3.connect(AccountStore().path) as db:
        assert db.execute("SELECT tool,outcome FROM token_read_outcomes ORDER BY id").fetchall()==[
            ("list_calls","bad_args"),("get_call","rate_limited")]


def test_refused_proposal_is_recognizable_without_retaining_supplied_values(site):
    import sqlite3
    client,issue=site
    token=issue(["mcp","config.read"])
    for name in ("propose_agent_create",SECRET):
        result=post(client,token["token"],"tools/call",{"name":name,"arguments":{"summary":SECRET}})
        assert SECRET not in result.text and result.json()["error"]["code"] == -32602
    with sqlite3.connect(AccountStore().path) as db:
        assert db.execute("SELECT tool,outcome FROM token_read_outcomes ORDER BY id").fetchall()==[
            ("propose_agent_create","forbidden"),("unlisted","forbidden")]


def test_one_rate_limit_audit_per_token_and_window_including_concurrent_denials(site, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import sqlite3
    from services import token_reads

    _, issue = site
    first = issue(["mcp"])["id"]
    second = issue(["mcp"])["id"]
    now = [6005]
    monkeypatch.setattr(token_reads, "_clock", lambda:now[0])
    monkeypatch.setattr(token_reads, "PER_TOKEN", 1)
    monkeypatch.setattr(token_reads, "MAX_OUTCOMES", 5)
    assert token_reads._begin(first, "list_calls")[1] == 0
    with ThreadPoolExecutor(max_workers=4) as workers:
        assert list(workers.map(lambda _:token_reads._begin(first, "list_calls")[1], range(12))) == [55]*12
    with sqlite3.connect(AccountStore().path) as observer:
        version = observer.execute("PRAGMA data_version").fetchone()
        assert token_reads._begin(first, "list_calls")[1] == 55
        assert observer.execute("PRAGMA data_version").fetchone() == version
    assert token_reads._begin(second, "list_calls")[1] == 0
    assert token_reads._begin(second, "list_calls")[1] == 55
    now[0] += 60
    assert token_reads._begin(first, "list_calls")[1] == 0
    with sqlite3.connect(AccountStore().path) as db:
        rows = db.execute("SELECT token_id,outcome FROM token_read_outcomes ORDER BY id").fetchall()
    assert rows == [(first,"interrupted"),(first,"rate_limited"),(second,"interrupted"),
                    (second,"rate_limited"),(first,"interrupted")]


def test_initialize_and_discovery_consume_the_same_quota_as_reads(site, monkeypatch):
    import sqlite3
    from services import token_reads
    client, issue = site
    token = issue(["mcp", "config.read"])
    monkeypatch.setattr(token_reads, "PER_TOKEN", 2)
    assert post(client, token["token"], "initialize", INIT).status_code == 200
    assert post(client, token["token"], "tools/list").status_code == 200
    assert post(client, token["token"], "tools/call", {"name":"get_agent","arguments":{"slug":"desk"}}).status_code == 429
    with sqlite3.connect(AccountStore().path) as db:
        assert db.execute("SELECT tool,outcome FROM token_read_outcomes ORDER BY id").fetchall() == [
            ("mcp_initialize","ok"), ("mcp_list","ok"), ("get_agent","rate_limited")
        ]


def test_failed_credentials_have_bounded_anonymous_audit_and_leave_valid_token_usable(site, monkeypatch):
    import sqlite3
    from services import token_reads
    client, issue = site
    valid = issue(["mcp"])
    monkeypatch.setattr(token_reads, "PER_TOKEN", 2)
    assert client.post("/api/v1/mcp", json={}).status_code == 401
    assert post(client,"ava_"+SECRET,"tools/list").status_code == 401
    assert post(client,"ava_"+SECRET,"tools/list").status_code == 429
    assert post(client, valid["token"],"tools/list").status_code == 200
    with sqlite3.connect(AccountStore().path) as db:
        rows = db.execute("SELECT token_id,tool,outcome FROM token_read_outcomes ORDER BY id").fetchall()
    assert rows[:3] == [("mcp:anonymous","mcp_auth_missing","forbidden"),
                        ("mcp:anonymous","mcp_auth_invalid","forbidden"),
                        ("mcp:anonymous","mcp_auth_invalid","rate_limited")]
    assert SECRET not in repr(rows)


def test_disabled_install_with_no_account_database_does_not_create_one_on_mcp_requests(site):
    from services.accounts import account_db_path
    client, _ = site
    path = account_db_path()
    path.rename(path.with_suffix(".fixture-backup"))
    response = client.post("/api/v1/mcp", headers={"Authorization":"Bearer ava_"+SECRET}, json={})
    assert response.status_code == 404
    assert not path.exists()
