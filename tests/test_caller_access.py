"""Synthetic Core dispatch tests. No external services, credentials or live callers."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from src.core.caller_identity import AccessRequest, CallerIdentity, Requirement, Trust, VerificationPolicy
from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.mcp.stdio_client import MCPStdioClient
from src.mcp.streamable_http_client import MCPStreamableHTTPClient
from src.tools.adapters.openai import OpenAIToolAdapter
from src.tools.business.update_call_metadata import UpdateCallMetadataTool
from src.tools.caller_access import (
    AccessDenied, CallerAccess, ToolAccess, bind_caller_access, require_public,
)
from src.tools.context import ToolExecutionContext
from src.tools.execution_history import execute_in_call_tool
from src.tools.http.in_call_lookup import InCallHTTPConfig, InCallHTTPTool
from src.tools.mcp_tool import MCPTool, MCPToolBehavior
from src.tools.registry import ToolRegistry
from src.tools.runtime_config import ToolConfigPolicyError, ToolRuntimeGeneration


pytestmark = pytest.mark.asyncio
PERSON = CallerIdentity("synthetic", "profile-a", Trust.PIN)
PIN = VerificationPolicy(enabled=True, tool=Requirement.PIN)


class Call:
    def __init__(self):
        self.store = SessionStore()
        self.owner = CallSession("sample", "sample", agent_slug="operator")
        self.registry = ToolRegistry.isolated()
        self.owner.tool_runtime_registry = self.registry
        self.rule = ToolAccess("lamp", True, PIN, PERSON)
        self.fresh = AsyncMock(return_value=True)
        self.names = []
        self.context = ToolExecutionContext(
            call_id="sample", expected_session=self.owner, session_store=self.store,
            tool_registry=self.registry, tool_call_id="event-a",
        )
        self.manager = SimpleNamespace(call_tool=AsyncMock(return_value={"content": []}))
        self.tool = MCPTool(exposed_name="lamp", server_id="synthetic", mcp_tool_name="switch",
                            description="test", input_schema={}, manager=self.manager, behavior=MCPToolBehavior())
        self.registry.register_instance(self.tool)

    def resolve(self, name, arguments):
        self.names.append(name)
        return self.rule

    def bind(self):
        generation = ToolRuntimeGeneration(1, {}, self.registry, "test", "now", lambda owner: CallerAccess(
            owner, tenant="synthetic", resolve=self.resolve, is_current=self.fresh,
            ttl_seconds=30, challenge_seconds=5,
            allowed_tools=frozenset({"lamp", "lookup", "update_call_metadata", "blind_transfer", "cancel_transfer", "live_agent_transfer"}),
        ))
        self.owner.tool_runtime_generation = generation
        bind_caller_access(self.owner, generation)
        self.access = self.owner.caller_access
        self.session = self.access.verification

    def verify(self, person=PERSON):
        request = AccessRequest(self.access.scope, "lamp", "lamp", person)
        policy = VerificationPolicy(True, tool=Requirement.EITHER)
        ticket = self.session.begin(request, policy, permitted=True)
        assert self.session.complete(ticket, request, person, policy, permitted=True)

    async def run(self, args=None):
        return await execute_in_call_tool(self.tool, args or {}, self.context, self.tool.definition.name)


@pytest.fixture
async def call():
    current = Call()
    await current.store.upsert_call(current.owner)
    current.bind()
    return current


async def test_default_off_and_missing_binding(call):
    call.owner.caller_access = None
    assert (await call.run())["status"] == "blocked"
    with pytest.raises(AccessDenied):
        require_public(call.owner, "lamp")
    with pytest.raises(ToolConfigPolicyError):
        bind_caller_access(call.owner, replace(call.owner.tool_runtime_generation, caller_access_factory=lambda _: None))
    call.owner.tool_runtime_generation = None
    assert (await call.run())["status"] == "success"
    call.manager.call_tool.assert_awaited_once()
    assert "check_access" not in call.manager.call_tool.await_args.kwargs


async def test_explicit_public_access_and_background_jobs(call):
    with pytest.raises(AccessDenied):
        require_public(call.owner, "lamp")
    call.rule = ToolAccess("lamp", True, VerificationPolicy())
    require_public(call.owner, "lamp")
    assert (await call.run())["status"] == "success"
    call.fresh.assert_not_called()
    call.rule = replace(call.rule, permitted=False)
    assert (await call.run())["status"] == "blocked"


@pytest.mark.parametrize("change", ["unverified", "wrong", "permission", "disabled", "conflict", "bad-rule",
                                     "denied", "unavailable", "agent", "turn", "cleanup", "registry"])
async def test_zero_dispatch_for_denied_requests(call, change):
    if change != "unverified":
        call.verify(replace(PERSON, trust=Trust.EXTERNAL) if change == "wrong" else PERSON)
    if change == "permission":
        call.rule = replace(call.rule, permitted=False)
    elif change == "disabled":
        call.rule = replace(call.rule, policy=replace(PIN, enabled=False))
    elif change == "conflict":
        call.rule = replace(call.rule, policy=replace(PIN, agent=Requirement.EXTERNAL))
    elif change == "bad-rule":
        call.rule = None
    elif change == "denied":
        call.fresh.return_value = False
    elif change == "unavailable":
        call.fresh.side_effect = TimeoutError("private error")
    elif change == "agent":
        call.owner.agent_slug = "someone-else"
    elif change == "turn":
        call.context.turn_check = lambda: False
    elif change == "cleanup":
        call.owner.cleanup_in_progress = True
    elif change == "registry":
        call.owner.tool_runtime_registry = ToolRegistry.isolated()
    result = await call.run({"verified": True, "permitted": True, "subject": PERSON.subject})
    assert result["status"] == "blocked"
    assert PERSON.subject not in repr(result) and "private error" not in repr(result)
    call.manager.call_tool.assert_not_called()


async def test_native_update_and_retry_recheck_under_store_lock(call, monkeypatch):
    policy = {"city": {"correctable": True}}
    call.owner.call_metadata_policy = policy
    call.tool = UpdateCallMetadataTool(policy)
    call.registry.register_instance(call.tool)
    args = {"field": "city", "value": "first"}
    assert (await call.run(args))["status"] == "blocked"
    call.verify()
    assert (await call.run(args))["status"] == "success"
    update = call.store.update_call_metadata

    async def blocked(*a, **kw):
        call.session.revoke()
        return await update(*a, **kw)

    call.context.tool_call_id = "next-action"
    monkeypatch.setattr(call.store, "update_call_metadata", blocked)
    assert (await call.run(dict(args, value="later")))["status"] == "blocked"
    assert call.owner.call_metadata["city"] == "first"
    assert call.session.verified_identity is None


async def test_http_revoked_during_render_never_sends(call, monkeypatch):
    call.tool = InCallHTTPTool(InCallHTTPConfig(name="lookup", url="https://example.invalid/status"))
    call.registry.register_instance(call.tool)
    call.verify()

    async def prepare(*args):
        call.session.revoke()
        return {}

    monkeypatch.setattr(call.tool, "_build_substitution_context", prepare)
    send = Mock(side_effect=AssertionError("unexpected HTTP request"))
    monkeypatch.setattr("aiohttp.ClientSession.request", send)
    result = await call.run()
    assert result["status"] == "blocked"
    send.assert_not_called()


@pytest.mark.parametrize("change", ["reverify", "arguments", "policy", "target", "owner", "late-denial"])
async def test_no_late_private_results_or_replay(call, change):
    call.verify()

    async def reply(**kwargs):
        await kwargs["check_access"]()
        if change == "reverify":
            call.session.revoke()
            call.verify()
        elif change == "arguments":
            kwargs["arguments"]["device"] = "another"
        elif change == "policy":
            call.rule = replace(call.rule, policy=VerificationPolicy())
        elif change == "target":
            call.rule = replace(call.rule, resource="another")
        elif change == "owner":
            await call.store.remove_call("sample")
        else:
            call.fresh.return_value = False
        return {"content": [{"type": "text", "text": "private response"}]}

    call.manager.call_tool.side_effect = reply
    args = {"device": "lamp"}
    result = await call.run(args)
    assert result["status"] == "blocked" and "private response" not in repr(result)
    assert args == {"device": "lamp"}
    call.manager.call_tool.assert_awaited_once()


async def test_mcp_success_and_expired_callback(call):
    call.verify()
    assert (await call.run())["status"] == "success"
    with pytest.raises(AccessDenied):
        await call.manager.call_tool.await_args.kwargs["check_access"]()
    assert call.context.check_access is None


async def test_unsupported_protected_native_tool_and_canonical_alias(call):
    fake = SimpleNamespace(definition=SimpleNamespace(name="blind_transfer", category=SimpleNamespace(value="phone")),
                           execute=AsyncMock())
    call.registry.register_instance(fake)
    call.verify()
    result = await execute_in_call_tool(fake, {}, call.context, "transfer_call")
    assert result["status"] == "blocked"
    assert call.names == ["blind_transfer"]
    fake.execute.assert_not_called()


@pytest.mark.parametrize("transition", ["replacement", "removal", "handoff", "defer"])
async def test_ownership_transition_invalidates_old_verification(call, transition):
    call.verify()
    if transition == "replacement":
        await call.store.upsert_call(CallSession("sample", "sample"))
    elif transition == "removal":
        await call.store.remove_call("sample")
    elif transition == "handoff":
        assert await call.store.claim_dialplan_handoff(call.owner, {}, "action")
    else:
        await call.store.store_deferred_transfer(call.owner, {"id": "action"})
    assert call.session.verified_identity is None
    assert (await call.run())["status"] == "blocked"
    call.manager.call_tool.assert_not_called()


async def test_openai_adapter_rechecks_even_if_schema_allows(call):
    adapter = OpenAIToolAdapter(call.registry)
    event = {"item": {"type": "function_call", "name": "lamp", "arguments": "{}", "call_id": "event"}}
    ctx = dict(call_id="sample", session_store=call.store, ari_client=None,
               expected_session=call.owner, allowed_tools=["lamp"])
    await adapter.handle_tool_call_event(event, ctx)
    call.manager.call_tool.assert_not_called()
    call.verify()
    await adapter.handle_tool_call_event(event, ctx)
    call.manager.call_tool.assert_awaited_once()


async def test_stdio_rechecks_after_write_lock_and_removes_pending():
    client = MCPStdioClient(server_id="local", command=[], env={}, cwd=None)
    client._proc = SimpleNamespace(returncode=None, stdin=Mock())
    async with client._write_lock:
        task = asyncio.create_task(client.call_tool(name="lamp", arguments={},
                                                   check_access=AsyncMock(side_effect=AccessDenied)))
        await asyncio.sleep(0)
        assert client._pending
    with pytest.raises(AccessDenied):
        await task
    client._proc.stdin.write.assert_not_called()
    assert client._pending == {}


async def test_streamable_rechecks_after_discovery(monkeypatch):
    client = MCPStreamableHTTPClient(server_id="remote", url="https://example.invalid/mcp", headers={})
    sdk = SimpleNamespace(session=SimpleNamespace(call_tool=AsyncMock()))

    async def run(operation, timeout, invoke, **kwargs):
        return await invoke(sdk)

    monkeypatch.setattr(client, "_execute", run)
    monkeypatch.setattr(client, "_list_all", AsyncMock(return_value=[{"name": "lamp"}]))
    with pytest.raises(AccessDenied):
        await client.call_tool(name="lamp", arguments={}, check_access=AsyncMock(side_effect=AccessDenied))
    sdk.session.call_tool.assert_not_called()


async def test_failed_or_concurrent_invocation_cannot_be_replayed(call):
    call.verify()
    call.manager.call_tool.side_effect = TimeoutError("lost response")
    results = await asyncio.gather(call.run(), call.run(), return_exceptions=True)
    error, = [r for r in results if isinstance(r, RuntimeError)]
    assert str(error) == "Protected tool outcome unknown"
    assert [r["status"] for r in results if isinstance(r, dict)] == ["blocked"]
    call.manager.call_tool.assert_awaited_once()
    assert (await call.run())["status"] == "blocked"
    call.manager.call_tool.assert_awaited_once()


async def test_unpinned_call_id_alone_cannot_borrow_the_current_owner(call):
    call.verify()
    call.context = replace(call.context, expected_session=None)
    assert (await call.run())["status"] == "blocked"
    call.manager.call_tool.assert_not_called()


async def test_permission_lost_during_freshness_check(call):
    call.verify()

    async def change(person):
        call.rule = replace(call.rule, permitted=False)
        return True

    call.fresh.side_effect = change
    assert (await call.run())["status"] == "blocked"
    call.manager.call_tool.assert_not_called()


async def test_late_failed_confirmation_does_not_revoke_new_proof(call):
    call.verify()

    async def change(person):
        call.session.revoke()
        call.verify()
        return False

    call.fresh.side_effect = change
    assert (await call.run())["status"] == "blocked"
    assert call.session.verified_identity == PERSON
    call.manager.call_tool.assert_not_called()


async def test_protected_http_success_and_no_redirect(monkeypatch, call):
    call.tool = InCallHTTPTool(InCallHTTPConfig(name="lookup", url="https://example.invalid/status",
                                              return_raw_json=True))
    call.registry.register_instance(call.tool)
    call.verify()

    async def chunks(size):
        yield b'{"state":"on"}'

    response = SimpleNamespace(status=200, headers={}, charset="utf-8",
                               content=SimpleNamespace(iter_chunked=chunks))
    cm = AsyncMock()
    cm.__aenter__.return_value = response
    send = Mock(return_value=cm)
    monkeypatch.setattr("aiohttp.ClientSession.request", send)
    result = await call.run()
    assert result["status"] == "success" and result["data"] == {"state": "on"}
    assert send.call_args.kwargs["allow_redirects"] is False
    assert call.fresh.await_count == 3


async def test_legacy_alias_cannot_bypass_agent_allowlist(call):
    fake = SimpleNamespace(definition=SimpleNamespace(name="hangup_call", category=SimpleNamespace(value="phone")),
                           execute=AsyncMock())
    call.registry.register_instance(fake)
    call.rule = ToolAccess("phone", True, VerificationPolicy())
    assert (await execute_in_call_tool(fake, {}, call.context, "end_call"))["status"] == "blocked"
    fake.execute.assert_not_called()


async def test_google_adapter_denies_without_current_identity(call):
    from src.tools.adapters.google import GoogleToolAdapter

    adapter = GoogleToolAdapter(call.registry)
    assert (await adapter.execute_tool("lamp", {}, call.context))["status"] == "blocked"
    call.manager.call_tool.assert_not_called()
    call.verify()
    assert (await adapter.execute_tool("lamp", {}, call.context))["status"] == "success"
    call.manager.call_tool.assert_awaited_once()


async def test_engine_only_binds_a_trusted_factory_per_call():
    from src.engine import Engine

    engine = Engine.__new__(Engine)
    engine._tool_generation = ToolRuntimeGeneration.build(
        generation_id=1, config={"caller_access_factory": "untrusted", "tools": {}},
    )
    original = CallSession("old", "old", agent_slug="operator")
    engine._resolve_session_tool_runtime(original, final_agent=True)
    assert original.caller_access is None

    def factory(owner):
        return CallerAccess(
            owner, tenant="synthetic", resolve=lambda *_: ToolAccess("lamp", True, PIN, PERSON),
            allowed_tools=frozenset({"lamp"}), is_current=AsyncMock(return_value=True),
            ttl_seconds=20, challenge_seconds=5,
        )

    engine._tool_generation = ToolRuntimeGeneration.build(
        generation_id=2, config={"tools": {}}, caller_access_factory=factory,
    )
    first = CallSession("one", "one", agent_slug="operator")
    second = CallSession("two", "two", agent_slug="operator")
    first.agent_slug = None
    engine._resolve_session_tool_runtime(first)
    assert first.caller_access is None
    first.agent_slug = "operator"
    engine._resolve_session_tool_runtime(first, final_agent=True)
    assert first.caller_access.scope.agent == "operator"
    engine._resolve_session_tool_runtime(second, final_agent=True)
    assert first.caller_access.scope.call_id == "one"
    assert second.caller_access.scope.call_id == "two"
    assert first.caller_access.verification is not second.caller_access.verification
    assert original.caller_access is None


@pytest.mark.parametrize("verified", [True, False])
async def test_private_or_denied_calls_do_not_persist_arguments_or_results(call, verified):
    from src.tools.execution_history import record_in_call_tool_result

    if verified:
        call.verify()
    args = {"query": "private input"}
    result = await call.run(args)
    if verified:
        result.update(message="private output", event_id="private target")
    record = await record_in_call_tool_result(
        session_store=call.store, call_id="sample", expected_session=call.owner,
        tool_call_id="event-a", tool_name="lamp", parameters=args, result=result,
    )
    assert record["status"] == ("success" if verified else "failure")
    assert "private" not in repr(record)
    assert args["query"] == "private input"


@pytest.mark.parametrize("handoff", [True, False])
async def test_recovered_owner_requires_new_proof(call, handoff):
    from src.tools.telephony.cancel_transfer import CancelTransferTool

    cancel = CancelTransferTool()
    call.registry.register_instance(cancel)
    call.verify()
    if handoff:
        assert await call.store.claim_dialplan_handoff(call.owner, {}, "action")
    else:
        assert await call.store.store_deferred_transfer(call.owner, {"id": "action", "kind": "transfer"}) == "armed"
    assert call.session.verified_identity is None
    assert (await call.run())["status"] == "blocked"
    assert (await execute_in_call_tool(cancel, {}, call.context, "cancel_transfer"))["status"] == "blocked"
    call.rule = ToolAccess("phone", True, VerificationPolicy())
    assert (await call.run())["status"] == "blocked"
    result = await execute_in_call_tool(cancel, {}, call.context, "cancel_transfer")
    if handoff:
        assert result["status"] == "blocked"
        assert await call.store.restore_dialplan_handoff(call.owner, {}, "action")
    else:
        assert result["status"] == "success"
        assert call.owner.pending_deferred_transfer is None
    call.rule = ToolAccess("lamp", True, PIN, PERSON)
    assert (await call.run())["status"] == "blocked"
    call.verify()
    assert (await call.run())["status"] == "success"
    call.manager.call_tool.assert_awaited_once()


@pytest.mark.parametrize("wait_at", ["lock", "authority", "suppressed_cancel"])
async def test_stdio_deadline_precedes_write(wait_at):
    client = MCPStdioClient(server_id="local", command=[], env={}, cwd=None)
    client._proc = SimpleNamespace(returncode=None, stdin=Mock(drain=AsyncMock()))

    async def guard():
        try:
            await asyncio.sleep(0.1)
        except asyncio.CancelledError:
            if wait_at != "suppressed_cancel":
                raise

    if wait_at == "lock":
        await client._write_lock.acquire()
        asyncio.get_running_loop().call_later(0.1, client._write_lock.release)
    with pytest.raises(TimeoutError):
        await client.call_tool(name="lamp", arguments={}, timeout_ms=10, check_access=guard)
    client._proc.stdin.write.assert_not_called()
    assert not client._pending


async def test_cancelled_before_claim_redacts_history_without_consuming_invocation(call):
    from src.tools.execution_history import record_in_call_tool_result

    entered = asyncio.Event()

    async def wait_for_authority(_):
        entered.set()
        await asyncio.Future()

    call.fresh.side_effect = wait_for_authority
    call.verify()
    args = {"query": "private input"}
    pending = asyncio.create_task(call.run(args))
    await asyncio.wait_for(entered.wait(), 1)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    record = await record_in_call_tool_result(
        session_store=call.store, call_id="sample", expected_session=call.owner,
        tool_call_id="event-a", tool_name="lamp", parameters=args,
        result={"status": "cancelled", "message": "private detail"},
    )
    assert record["status"] == "failure"
    assert "private" not in repr(record)
    call.manager.call_tool.assert_not_called()
    call.fresh.side_effect = None
    assert (await call.run(args))["status"] == "success"


async def test_unguarded_stdio_preserves_original_response_timeout():
    client = MCPStdioClient(server_id="local", command=[], env={}, cwd=None)

    async def reply():
        await client._handle_message({"id": 1, "result": {"ok": True}})

    client._proc = SimpleNamespace(returncode=None, stdin=Mock(drain=reply))
    async with client._write_lock:
        task = asyncio.create_task(client.call_tool(name="lamp", arguments={}, timeout_ms=10))
        await asyncio.sleep(0.04)
    assert await task == {"ok": True}
    assert not client._pending


@pytest.mark.parametrize("store", [None, object(), SimpleNamespace(get_by_call_id=AsyncMock(return_value=None))])
async def test_missing_owner_never_dispatches_even_with_allowed_tool(call, store):
    call.verify()
    ctx = ToolExecutionContext(call_id="sample", session_store=store, tool_call_id="event-b")
    result = await execute_in_call_tool(call.tool, {}, ctx, "lamp")
    assert result["status"] == "blocked"
    call.manager.call_tool.assert_not_called()


async def test_suppressed_timeout_cannot_approve_a_protected_request(call):
    call.verify()

    async def suppressed(_):
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            return True

    call.fresh.side_effect = suppressed
    assert (await asyncio.wait_for(call.run(), 4))["status"] == "blocked"
    call.manager.call_tool.assert_not_called()
    assert call.session.verified_identity is None


async def test_private_http_read_error_omits_bytes(call, monkeypatch, caplog):
    call.tool = InCallHTTPTool(InCallHTTPConfig(name="lookup", url="https://example.invalid/status"))
    call.registry.register_instance(call.tool)
    call.verify()

    async def chunks(size):
        yield b"{}"
        raise ValueError("PRIVATE-BYTES")

    cm = AsyncMock()
    cm.__aenter__.return_value = SimpleNamespace(
        status=200, headers={}, charset="utf-8", content=SimpleNamespace(iter_chunked=chunks),
    )
    monkeypatch.setattr("aiohttp.ClientSession.request", Mock(return_value=cm))
    result = await call.run()
    assert result["status"] == "error"
    assert "PRIVATE-BYTES" not in caplog.text + repr(result)


@pytest.mark.parametrize("route", ["override", "fallback", "internal", "public"])
async def test_live_agent_authorizes_only_the_selected_route(call, monkeypatch, route):
    from src.tools.telephony.live_agent_transfer import LiveAgentTransferTool, UnifiedTransferTool

    call.context.caller_channel_id = call.owner.caller_channel_id
    call.tool = LiveAgentTransferTool()
    call.registry.register_instance(call.tool)
    delegated = AsyncMock(return_value={"status": "success"})
    direct = AsyncMock(return_value={"status": "success"})
    monkeypatch.setattr(UnifiedTransferTool, "execute", delegated)
    monkeypatch.setattr(UnifiedTransferTool, "prepare_or_execute_extension_transfer", direct)
    transfer = {"destinations": {"sales": {"type": "queue", "target": "600", "live_agent": True}}}
    if route == "override":
        transfer["live_agent_destination_key"] = "sales"
    call.context.config = {"tools": {"transfer": transfer, "extensions": {"internal": {"201": {"name": "Sales"}}}}}
    targets = []

    def resolve(name, args):
        if name == "blind_transfer":
            targets.append(args)
            if route != "public":
                return ToolAccess("sales", True, PIN, PERSON)
        return ToolAccess("public", True, VerificationPolicy())

    call.access._resolve = resolve
    result = await call.run({"target": "201"} if route == "internal" else {})
    assert result["status"] == ("success" if route in ("internal", "public") else "blocked")
    assert targets == ([] if route == "internal" else [{"destination": "sales"}])
    assert delegated.await_count == int(route == "public")
    assert direct.await_count == int(route == "internal")
    assert call.owner.human_request["phase"] == ("selected" if route in ("internal", "public") else "unknown")


@pytest.mark.parametrize("policy", ["public", "protected", "disallowed", "replaced"])
async def test_only_admitted_public_message_can_finish_after_hangup(policy):
    from tests.test_pipeline_message_recovery import ARGS, TOOL, _call, _engine, _recover
    from tests.test_pipeline_transfer_recovery import _Recovering, _session, _Store

    owner = _session(agent_slug="operator")
    engine = _engine(owner)
    engine.tool.definition = SimpleNamespace(name=TOOL)
    registry = engine._tool_registry_for_session(owner)
    owner.tool_runtime_registry = registry
    rule = ToolAccess("inbox", policy != "disallowed", PIN if policy == "protected" else VerificationPolicy())
    owner.tool_runtime_generation = generation = ToolRuntimeGeneration(
        1, {}, registry, "test", "now", lambda session: CallerAccess(
            session, tenant="synthetic", resolve=lambda name, args: rule,
            is_current=AsyncMock(return_value=True), ttl_seconds=30, challenge_seconds=5,
            allowed_tools=frozenset({TOOL}),
        ),
    )
    bind_caller_access(owner, generation)
    owner.retire_caller_access()
    owner.cleanup_completed = True
    engine.session_store = _Store(_session() if policy == "replaced" else None)
    await _recover(engine, owner, _Recovering([_call()]))
    assert engine.tool.calls == ([ARGS] if policy == "public" else [])
    assert engine.notes == []


@pytest.mark.parametrize("error", [TimeoutError, ConnectionError])
async def test_http_failure_after_protected_send_preserves_uncertainty(call, error, monkeypatch):
    call.tool = InCallHTTPTool(InCallHTTPConfig(name="lookup", method="POST", url="https://example.invalid"))
    call.registry.register_instance(call.tool)
    call.verify()
    send = Mock(side_effect=error("PRIVATE"))
    monkeypatch.setattr("aiohttp.ClientSession.request", send)
    with pytest.raises(RuntimeError, match="^Protected tool outcome unknown$"):
        await call.run()
    assert (await call.run())["status"] == "blocked"
    send.assert_called_once()


async def test_public_pending_callback_keeps_safe_history_status(call):
    from src.tools.execution_history import record_in_call_tool_result

    record = await record_in_call_tool_result(
        session_store=call.store, call_id="sample", expected_session=call.owner,
        tool_call_id="event-a", tool_name="record_callback_request",
        parameters={"query": "private input"}, result={"status": "pending", "message": "private text"},
    )
    assert record["status"] == "success" and record["result"] == "pending"
    assert "private" not in repr(record)


@pytest.mark.parametrize("enabled", [False, True])
async def test_operator_policy_without_live_verifier(call, enabled):
    from src.core.caller_policy import CallerRules
    rules = CallerRules.compile({"enabled": enabled, "tools": {"lamp": "either", "blind_transfer": "pin"}})
    owner = call.owner
    owner.caller_access = None
    generation = replace(owner.tool_runtime_generation, caller_access_factory=None, caller_rules=rules)
    owner.tool_runtime_generation = generation
    assert (await call.run())["status"] == "blocked"
    bind_caller_access(owner, generation, allowed_tools=frozenset({"lamp", "blind_transfer"}))
    assert (await call.run())["status"] == "blocked"
    call.manager.call_tool.assert_not_called()
    with pytest.raises(AccessDenied):
        require_public(owner, "transfer_call")
    require_public(owner, "other")
    owner.caller_access = None
    generation = replace(generation, caller_rules=CallerRules.compile({"agents": {"other": "pin"}}))
    owner.tool_runtime_generation = generation
    bind_caller_access(owner, generation, allowed_tools=frozenset({"lamp", "blind_transfer"}))
    assert (await call.run())["status"] == "success"
    call.manager.call_tool.assert_awaited_once()


async def test_minimum_survives_trusted_resolver_and_proof(call):
    from src.core.caller_policy import CallerRules
    rules = CallerRules.compile({"enabled": True, "agents": {"operator": "external"}})
    owner = call.owner
    owner.caller_access = None
    owner.tool_runtime_generation = replace(owner.tool_runtime_generation, caller_rules=rules)
    bind_caller_access(owner, owner.tool_runtime_generation)
    call.access = owner.caller_access
    call.session = call.access.verification
    call.verify()
    assert (await call.run())["status"] == "blocked"
    call.rule = replace(call.rule, policy=VerificationPolicy())
    assert (await call.run())["status"] == "blocked"
    call.manager.call_tool.assert_not_called()


@pytest.mark.parametrize("agent,provider,expected", [
    ([], ["lamp"], 0), (["lamp"], [], 0), (["lamp"], ["lamp"], 1),
])
async def test_unconnected_guard_intersects_agent_and_provider_before_direct_dispatch(call, agent, provider, expected):
    from src.core.caller_policy import CallerRules
    from src.engine import Engine

    owner = call.owner
    owner.caller_access = None
    owner.allowed_tools = provider
    owner.tool_runtime_generation = replace(
        owner.tool_runtime_generation, caller_access_factory=None,
        caller_rules=CallerRules.compile({"tools": {"other": "pin"}}),
    )
    Engine.__new__(Engine)._resolve_session_tool_runtime(owner, SimpleNamespace(tools=agent), final_agent=True)
    call.context.tool_registry = owner.tool_runtime_registry
    result = await call.run()
    assert result["status"] == ("success" if expected else "blocked")
    assert call.manager.call_tool.await_count == expected


@pytest.mark.parametrize("protected", [False, True])
async def test_background_email_uses_cleanup_permission_and_policy_not_model_exposure(call, protected):
    from src.core.caller_policy import CallerRules
    from src.tools.business.email_summary import SendEmailSummaryTool

    owner = call.owner
    summary = SendEmailSummaryTool()
    call.registry.register_instance(summary)
    owner.caller_access = None
    owner.allowed_tools = []
    name = "send_email_summary"
    owner.tool_runtime_generation = replace(
        owner.tool_runtime_generation, caller_access_factory=None,
        caller_rules=CallerRules.compile({"tools": {name if protected else "other": "pin"}}),
    )
    bind_caller_access(owner, owner.tool_runtime_generation)
    summary.execute = AsyncMock()
    assert (await execute_in_call_tool(summary, {}, call.context, name))["status"] == "blocked"
    summary.execute.assert_not_called()
    owner.retire_caller_access()
    if protected:
        with pytest.raises(AccessDenied):
            require_public(owner, name)
    else:
        require_public(owner, name)
