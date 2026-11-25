"""Pinned preview-only native contract, invented members and fake HTTP."""

import json
import httpx
import pytest
from services import (
    frogman_settings as settings,
    frogman_groups as groups,
    frogman_preview as preview,
)
from services.accounts import AccountStore
from services.principal import Principal


def _response(status, *, json):
    return httpx.Response(
        status,
        headers={"content-type": "application/json"},
        stream=httpx.ByteStream(__import__("json").dumps(json).encode()),
    )


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    tmp_path.chmod(0o700)
    from services import account_audit

    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = AccountStore()
    account = store.create("operator", "invented-password", "admin")
    store.create("standby", "invented-password", "admin")
    actor = Principal("user", account.id, account.username, account.capabilities, True)
    settings.configure(
        settings.Update(
            expected=1,
            enabled=True,
            origin="https://pbx.example.invalid",
            token="fixture-private-token",
        ),
        actor=actor,
    )
    groups.save(
        groups.Update(
            expected=1,
            connection_version=2,
            enabled={
                name: name in {"ring_groups", "extension_directory"}
                for name in groups.GROUPS
            },
        ),
        actor=actor,
    )
    return store, actor


def native_data(operation="add", member="202", description="Fixture group"):
    if operation == "add" and member == "201":
        return {
            "dry_run": True,
            "noop": True,
            "message": "201 is already a member of ring group 600",
        }
    after = ["201", member] if operation == "add" else []
    message = (
        f"Would add {member} to ring group 600 ({description}). Current members: 201. Pass confirm:true to execute."
        if operation == "add"
        else f"Would remove {member} from ring group 600 ({description}). Remaining members: . Pass confirm:true to execute."
    )
    return {
        "dry_run": True,
        "message": message,
        "preview": {
            "ringgroup": "600",
            "description": description,
            "current_members": ["201"],
            "new_members": after,
        },
    }


class Native:
    def __init__(self):
        self.requests = []
        self.description = "Fixture group"
        self.operation = "add"
        self.member = "202"
        self.before_preview = None
        self.before_catalog = None
        self.catalogs = 0
        self.result = None

    def __call__(self, request):
        self.requests.append(request)
        assert request.headers["X-Frogman-Token"] == "fixture-private-token"
        assert str(request.url).startswith(
            "https://pbx.example.invalid/admin/ajax.php?"
        )
        if request.url.params["command"] == "catalog":
            self.catalogs += 1
            if self.before_catalog:
                self.before_catalog(self.catalogs)
            names = [
                "fm_list_extensions",
                "fm_get_ringgroup",
                "fm_ringgroup_add_member",
                "fm_ringgroup_remove_member",
            ]
            return _response(
                200,
                json={
                    "status": "success",
                    "module": "frogman",
                    "version": "2.9.2",
                    "tool_count": len(names),
                    "tools": [
                        {"name": name, "description": "Fixture", "permission": None}
                        for name in names
                    ],
                },
            )
        body = json.loads(request.content)
        assert "confirm" not in request.content.decode() and set(body) == {
            "tool",
            "params",
        }
        if body["tool"] == "fm_list_extensions":
            data = {
                "count": 2,
                "extensions": [
                    {"extension": v, "name": "Fixture phone", "tech": "pjsip"}
                    for v in ["201", "202"]
                ],
            }
        elif body["tool"] == "fm_get_ringgroup":
            data = {
                "grpnum": "600",
                "description": self.description,
                "members": ["201"],
                "member_count": 1,
                "strategy": "ringall",
            }
        else:
            assert body == {
                "tool": {
                    "add": "fm_ringgroup_add_member",
                    "remove": "fm_ringgroup_remove_member",
                }[self.operation],
                "params": {"id": "600", "member": self.member},
            }
            if self.before_preview:
                self.before_preview()
            if self.result is not None:
                return self.result
            data = native_data(self.operation, self.member, self.description)
        return _response(200, json={"status": "success", "auditId": 17, "data": data})


request = lambda: preview.Request(operation="add", group_id="600", member="202")


@pytest.mark.asyncio
async def test_fixed_preview_no_confirmation_full_untrusted_result(site):
    _, actor = site
    native = Native()
    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(native)
    )
    assert (
        result["state"] == "preview"
        and result["untrusted"] is True
        and result["preview"] == native_data()
    )
    assert (
        len(native.requests) == 6
        and sum(b"fm_ringgroup_add_member" in r.content for r in native.requests) == 1
    )
    assert (
        result["manual_steps"] == preview.MANUAL_STEPS
        and "audit" in result["limitations"].lower()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["private", "external", "preimage", "false_dry_run", "extra"]
)
async def test_entire_private_or_ambiguous_preview_withheld(site, change):
    _, actor = site
    native = Native()
    data = native_data()
    if change == "private":
        data["preview"]["description"] = "password=fixture-private-canary"
    if change == "external":
        data["preview"]["current_members"] = ["15555550123"]
    if change == "preimage":
        data["preview"]["current_members"] = []
    if change == "false_dry_run":
        data["dry_run"] = False
    if change == "extra":
        data["preview"]["extra"] = "fixture-private-canary"
    native.result = _response(
        200, json={"status": "success", "auditId": 17, "data": data}
    )
    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(native)
    )
    assert result["state"] != "preview" and result["preview"] is None
    assert "fixture-private-canary" not in json.dumps(
        result
    ) and "15555550123" not in json.dumps(result)
    assert result["manual_steps"] == preview.MANUAL_STEPS


@pytest.mark.asyncio
async def test_timeout_no_retry_and_read_token_denial_manual_only(site):
    _, actor = site
    native = Native()

    def timeout():
        raise httpx.ReadTimeout("fixture-private-outcome")

    native.before_preview = timeout
    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(native)
    )
    assert result["state"] == "unknown" and result["preview"] is None
    assert sum(b"fm_ringgroup_add_member" in r.content for r in native.requests) == 1
    native = Native()
    native.result = _response(
        400, json={"status": "error", "message": "Permission denied write tier"}
    )
    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(native)
    )
    assert result["preview"] is None and "stronger" not in json.dumps(result).lower()


@pytest.mark.asyncio
async def test_revocation_after_io_withholds_members(site):
    store, actor = site
    native = Native()
    native.before_preview = lambda: store.set_disabled(actor.id, True)
    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(native)
    )
    assert result["preview"] is None


@pytest.mark.asyncio
async def test_unverified_member_stops_before_preview(site):
    _, actor = site
    native = Native()
    result = await preview.prepare(
        actor,
        preview.Request(operation="add", group_id="600", member="203"),
        transport=httpx.MockTransport(native),
    )
    assert result["preview"] is None and not any(
        b"fm_ringgroup_add_member" in r.content for r in native.requests
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"confirm": True},
        {"tool": "fm_ringgroup_add_member"},
        {"url": "https://other.invalid"},
        {"params": {}},
    ],
)
def test_no_confirmation_or_generic_inputs(extra):
    with pytest.raises(ValueError):
        preview.Request.model_validate(
            {"operation": "add", "group_id": "600", "member": "202", **extra}
        )


def test_model_transport_permits_only_exact_preview_name_not_generic_calls():
    from src.core.assistant_model import _validate, InvalidRequest, READ_TOOLS

    schema = {
        "type": "function",
        "function": {
            "name": "frogman_ringgroup_preview",
            "description": "Bounded preview",
            "parameters": preview.Request.model_json_schema(),
        },
    }
    assert "frogman_ringgroup_preview" not in READ_TOOLS
    assert (
        "frogman_ringgroup_preview"
        in _validate(
            {"messages": [{"role": "user", "content": "preview"}], "tools": [schema]}
        ).schemas
    )
    with pytest.raises(InvalidRequest):
        _validate(
            {
                "messages": [{"role": "user", "content": "preview"}],
                "tools": [
                    {
                        **schema,
                        "function": {**schema["function"], "name": "frogman_call"},
                    }
                ],
            }
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["connection", "groups", "password"])
async def test_binding_changed_after_catalog_blocks_preview_post(site, change):
    store, actor = site
    native = Native()

    def changed(number):
        if number != 3:
            return
        if change == "connection":
            settings.configure(
                settings.Update(
                    expected=2,
                    enabled=True,
                    origin="https://other.example.invalid",
                    token="new-invented-token",
                ),
                actor=actor,
            )
        if change == "groups":
            groups.save(
                groups.Update(
                    expected=2,
                    connection_version=2,
                    enabled={name: False for name in groups.GROUPS},
                ),
                actor=actor,
            )
        if change == "password":
            store.set_password(actor.id, "new-invented-password")

    native.before_catalog = changed
    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(native)
    )
    assert result["preview"] is None and not any(
        b"fm_ringgroup_add_member" in r.content for r in native.requests
    )
    assert all("other.example.invalid" not in str(r.url) for r in native.requests)


@pytest.mark.asyncio
async def test_preview_is_not_truncated_to_hide_tail_members_or_private_fields(site):
    _, actor = site
    native = Native()
    data = native_data()
    data["message"] += "x" * 8192
    native.result = _response(200, json={"status": "success", "data": data})
    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(native)
    )
    assert result["preview"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("operation,member", [("remove", "201"), ("add", "201")])
async def test_pinned_remove_and_add_noop_remain_preview_only(site, operation, member):
    _, actor = site
    native = Native()
    native.operation = operation
    native.member = member
    result = await preview.prepare(
        actor,
        preview.Request(operation=operation, group_id="600", member=member),
        transport=httpx.MockTransport(native),
    )
    assert result["state"] == "preview" and result["preview"] == native_data(
        operation, member
    )
    assert not any(b"confirm" in r.content for r in native.requests)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capability", ["calls.content", "config.approve", "config.read"]
)
async def test_missing_any_full_private_grant_causes_no_remote_io(site, capability):
    from dataclasses import replace

    _, actor = site
    restricted = replace(actor, capabilities=actor.capabilities - {capability})
    native = Native()
    assert not preview.can_offer(restricted)
    result = await preview.prepare(
        restricted, request(), transport=httpx.MockTransport(native)
    )
    assert result["preview"] is None and not native.requests


@pytest.mark.asyncio
async def test_rotated_target_cannot_be_recaptured_by_a_nested_passive_read(
    site, monkeypatch
):
    from services import frogman_reads

    _, actor = site
    original = frogman_reads._snapshot
    snapshots = [0]

    def rotate_before_next_snapshot(*args, **kwargs):
        snapshots[0] += 1
        if snapshots[0] == 3:
            settings.configure(
                settings.Update(
                    expected=2,
                    enabled=True,
                    origin="https://other.example.invalid",
                    token="new-invented-token",
                ),
                actor=actor,
            )
            groups.save(
                groups.Update(
                    expected=2,
                    connection_version=3,
                    enabled={
                        name: name in {"ring_groups", "extension_directory"}
                        for name in groups.GROUPS
                    },
                ),
                actor=actor,
            )
        return original(*args, **kwargs)

    monkeypatch.setattr(frogman_reads, "_snapshot", rotate_before_next_snapshot)
    requests = []

    def capture(request):
        requests.append(request)
        return _response(400, json={"status": "error"})

    result = await preview.prepare(
        actor, request(), transport=httpx.MockTransport(capture)
    )
    assert settings.public()["version"] == 3 and groups.public()["version"] == 3
    assert result["preview"] is None and not requests
