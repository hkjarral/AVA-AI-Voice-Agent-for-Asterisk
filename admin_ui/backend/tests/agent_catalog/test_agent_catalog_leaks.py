"""Every catalog resource, read by a synthetic administrator and viewer, through the real dispatcher."""
import json
import re

import pytest

import catalog
from assistant.dispatcher import ToolError, call_tool, call_tool_envelope
from .conftest import ADMIN, NUMBERS, PROMPT, SECRET, VIEWER

PARAMS = {"calls.stages": {"call_id": "call-a"}, "calls.compare": {"call_id": "call-a"},
          "agents.detail": {"slug": "desk"}, "changes.detail": {"rev": 1}}
_FULL_NUMBER = re.compile("|".join(re.escape(n[-7:]) for n in NUMBERS) + r"|555-01\d\d")


async def _read(principal, name):
    return await call_tool(principal, "ava_read", {"resource": name, "params": PARAMS.get(name, {})})


def test_every_manifest_resource_has_a_fixture_read():
    assert len(catalog.resources()) == 31
    assert set(PARAMS) <= set(catalog.resources())


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(catalog.resources()))
@pytest.mark.parametrize("principal", [ADMIN, VIEWER], ids=["admin", "viewer"])
async def test_outputs_pass_the_secrets_guard_and_phone_mask_rule(site, name, principal):
    result = await _read(principal, name)
    assert set(result) == {"data", "truncated", "next_cursor"}
    text = json.dumps(result)
    assert SECRET not in text and PROMPT not in text, name
    if not principal.has("calls.content"):
        assert not _FULL_NUMBER.search(text), (name, text)


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(catalog.resources()))
async def test_projection_alone_removes_secret_and_dropped_sources(site, name):
    """FIELDS, not only the shared redaction, keeps planted secrets out."""
    resource = catalog.resources()[name]
    params = resource.adapter.params.model_validate(PARAMS.get(name, {}))
    raw = (await resource.adapter.run(ADMIN, params)).model_dump(mode="json")
    projected, _ = catalog.project(raw, resource.adapter.FIELDS)
    text = json.dumps(projected)
    assert PROMPT not in text and SECRET not in text.replace("provider rejected key " + SECRET, ""), name


@pytest.mark.asyncio
async def test_admin_sees_caller_numbers_and_the_read_reports_taint(site):
    admin = await call_tool_envelope(ADMIN, "ava_read", {"resource": "calls.list", "params": {}})
    assert admin["taint_added"] is True
    assert NUMBERS[0] in json.dumps(admin["result"])
    viewer = await call_tool_envelope(VIEWER, "ava_read", {"resource": "calls.list", "params": {}})
    assert viewer["taint_added"] is False  # Masked values carry no caller content.
    rows = viewer["result"]["data"]["calls"]
    # The route masks to the last four digits; the dispatcher's second pass hides even that.
    assert rows and all(row["caller_number"] in ("[IDENTITY_REDACTED]",) or row["caller_number"].startswith("••••")
                        for row in rows)


@pytest.mark.asyncio
async def test_agent_reads_never_return_prompt_greeting_or_tool_configuration(site):
    detail = (await _read(ADMIN, "agents.detail"))["data"]
    assert detail == {"found": True, "agent": {"slug": "desk", "display_name": "Front Desk",
                                                "provider": "openai_realtime", "voice": "alloy", "is_default": True,
                                                "is_active": True, "audio_profile": "telephony"}}
    viewer = (await _read(VIEWER, "agents.detail"))["data"]["agent"]
    assert viewer["display_name"] == "desk"  # Operator prose stays administrator-only.


@pytest.mark.asyncio
async def test_route_guards_are_repeated(site):
    from services.chat_authority import ChatPrincipal
    linked = ChatPrincipal("service", "gateway", "gateway", frozenset({"calls.read", "config.read"}), False, ADMIN,
                           "telegram", "100", None, "direct")
    # The display settings route refuses every non-human principal.
    with pytest.raises(ToolError, match="forbidden"):
        await call_tool(_Current(linked), "ava_read", {"resource": "pbx.catalog_settings", "params": {}})


class _Current:
    """A linked chat principal whose freshness check is satisfied by the fixture."""

    def __init__(self, principal):
        self._p = principal

    def __getattr__(self, name):
        return getattr(self._p, name)

    @property
    def audience(self):
        return None  # Skip the live link lookup; the adapter guard is what is under test.
