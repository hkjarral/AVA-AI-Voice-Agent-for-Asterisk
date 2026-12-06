"""Membership guidance must use only the read-level protocol."""
from test_passive import setup


def test_no_membership_preview_protocol_or_assistant_tool():
    from assistant.registry import REGISTRY, load_tools
    from main import app
    from services import frogman
    from src.core.assistant_model import _MODEL_TOOLS

    load_tools()
    assert "frogman_ringgroup_preview" not in REGISTRY
    assert "frogman_ringgroup_preview" not in _MODEL_TOOLS
    paths = app.openapi()["paths"]
    assert "/api/frogman/ring-groups/{group_id}/members" in paths
    assert "/api/frogman/ring-groups/preview" not in paths
    assert not hasattr(frogman, "ringgroup_preview")


def test_member_card_uses_only_projected_members_and_explicit_manual_instructions():
    from services import frogman_reads

    text = frogman_reads.membership_instructions({
        "data": {"grpnum": "600", "members": ["201", "202"],
                 "description": "Untrusted operator text", "member_count": 2}
    })
    assert "600" in text and "201, 202" in text
    assert "Untrusted operator text" not in text
    assert "Frogman can’t confirm the list wasn’t changed by someone else in the meantime" in text
    assert "1." in text and "Applications" in text and "Ring Groups" in text
    assert "Apply Config" in text
    assert "no change" in text.lower()


def test_bound_member_lookup_from_admin_page(monkeypatch, setup):
    import json

    import auth
    import httpx
    from fastapi.testclient import TestClient
    from services import frogman
    from test_api import app
    from test_passive import enable, native

    store, actor = setup
    state = enable(actor)
    account = store.get(actor.id)
    token = auth.create_access_token({
        "sub": "u:" + account.id, "tv": account.token_version,
        "ag": account.session_generation,
    })
    calls = []

    def adapter(request):
        calls.append(request.method)
        if request.method == "GET":
            return native({"status": "success", "module": "frogman", "version": "2.9.2",
                           "tool_count": 1, "tools": [{"name": "fm_get_ringgroup", "description": "Synthetic lookup", "permission": None}]})
        assert json.loads(request.content) == {"tool": "fm_get_ringgroup", "params": {"id": "600"}}
        return native({"status": "success", "data": {"grpnum": "600", "description": "private label",
                       "members": ["201"], "member_count": 1, "strategy": "ringall", "unknown": "private"}})

    transport = httpx.MockTransport(adapter)
    original = frogman.passive_read

    async def read(*args, **kwargs):
        return await original(*args, **dict(kwargs, transport=transport))

    monkeypatch.setattr(frogman, "passive_read", read)
    route = "/api/frogman/ring-groups/600/members"
    params = {"group_version": state["version"], "connection_version": state["connection_version"]}
    headers = {"Authorization": "Bearer " + token}
    with TestClient(app()) as client:
        assert client.get(route, params=params).status_code == 401
        stale = client.get(route, params={**params, "connection_version": 1}, headers=headers)
        assert stale.status_code == 409 and calls == []
        result = client.get(route, params=params, headers=headers)
        assert result.status_code == 200, result.text
        assert result.json() == {"group_id": "600", "members": ["201"]}
        assert result.headers["cache-control"] == "no-store"
        assert calls == ["GET", "POST"]
        enable(actor, ring_groups=False)
        assert client.get(route, params=params, headers=headers).status_code == 409
        assert calls == ["GET", "POST"]


def test_failure_notices_use_current_operations_path_and_plain_guidance():
    from services import frogman, frogman_reads
    for reason in ("untested_version", "authentication_failed", "certificate_untrusted", "unavailable"):
        text = frogman_reads.failure_notice(frogman_reads.ConnectionRefused(reason))
        assert "AVA Bot → Operations → Unlock full FreePBX control (optional)" in text
        assert "AVA Bot → Frogman" not in text
    assert "Core's private Admin storage" not in frogman.guidance("not_configured")
    assert "hostname and chain" not in frogman.guidance("certificate_untrusted")
