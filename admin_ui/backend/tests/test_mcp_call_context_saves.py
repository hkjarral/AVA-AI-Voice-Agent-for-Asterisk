import copy

import pytest
import yaml
from api import config

SERVER = {"enabled": True, "transport": "stdio", "command": ["crm"], "speak_field": "say"}


def _save(monkeypatch, saved, submitted, **options):
    persisted = []
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"mcp": {"servers": saved}})
    monkeypatch.setattr(config, "persist_config_content", lambda text: persisted.append(yaml.safe_load(text)))
    before = copy.deepcopy(saved)
    config._save_editor_config(yaml.safe_dump({"mcp": {"servers": submitted}}), **options)
    assert saved == before
    return persisted[0]["mcp"]["servers"]["crm"]


@pytest.mark.parametrize("saved", [
    {"crm": SERVER},
    {"crm": {**SERVER, "send_call_context": False}},
    {"crm": {**SERVER, "send_call_context": "false"}},
    {"crm": {**SERVER, "command": ["other"], "send_call_context": True}},
    {},
])
def test_a_stale_form_cannot_restore_send_call_context(monkeypatch, saved):
    crm = _save(monkeypatch, saved, {"crm": {**SERVER, "enabled": False, "send_call_context": True}}, form_save=True)
    kept = {**SERVER, "enabled": False}
    if saved.get("crm", {}).get("command") != SERVER["command"]:
        del kept["speak_field"]  # not this program's either
    assert crm == kept


@pytest.mark.parametrize("now", [None, "reply"])
def test_a_stale_form_cannot_restore_speak_field(monkeypatch, now):
    saved = {key: value for key, value in SERVER.items() if key != "speak_field"}
    if now:
        saved["speak_field"] = now
    crm = _save(monkeypatch, {"crm": saved}, {"crm": {**SERVER, "enabled": False}}, form_save=True)
    assert "speak_field" not in crm


@pytest.mark.parametrize("saved, kept", [
    ({"share_error_text": True}, True),
    ({}, False),  # removed since the form loaded
    ({"share_error_text": True, "command": ["other"]}, False),
    ({"share_error_text": True, "cwd": "/srv/other"}, False),
    ({"share_error_text": True, "env": {"PATH": "/srv/other"}}, False),
])
def test_a_form_keeps_share_error_text_only_for_the_same_program(monkeypatch, saved, kept):
    crm = _save(monkeypatch, {"crm": {**SERVER, **saved}},
                {"crm": {**SERVER, "enabled": False, "share_error_text": True}}, form_save=True)
    assert ("share_error_text" in crm) is kept


def test_dropping_one_grant_leaves_a_server_sharing_its_anchor(monkeypatch):
    persisted = []
    granted = {**SERVER, "send_call_context": True}
    monkeypatch.setattr(config, "_read_merged_config_dict",
                        lambda: {"mcp": {"servers": {"a": dict(SERVER), "b": dict(granted)}}})
    monkeypatch.setattr(config, "persist_config_content", lambda text: persisted.append(yaml.safe_load(text)))
    config._save_editor_config(yaml.safe_dump({"mcp": {"servers": {"a": granted, "b": granted}}}), form_save=True)
    assert not persisted or persisted[0]["mcp"]["servers"] == {"a": SERVER, "b": granted}


def test_a_form_keeps_a_current_grant(monkeypatch):
    granted = {**SERVER, "send_call_context": True}
    assert _save(monkeypatch, {"crm": granted}, {"crm": {**granted, "enabled": False}}, form_save=True) == {
        **granted, "enabled": False}


TEMPLATE = "${CRM_CONTEXT:-true}"


@pytest.mark.parametrize("saved", [{}, {"send_call_context": False}, {"send_call_context": "${CRM_CONTEXT:-false}"}])
def test_a_stale_form_cannot_restore_a_templated_grant(monkeypatch, saved):
    stale = {**SERVER, "enabled": False, "send_call_context": TEMPLATE}
    assert _save(monkeypatch, {"crm": {**SERVER, **saved}}, {"crm": stale}, form_save=True) == {
        **SERVER, "enabled": False}


@pytest.mark.parametrize("value", [TEMPLATE, False, "off"])
def test_a_form_keeps_an_unchanged_templated_or_off_value(monkeypatch, value):
    server = {**SERVER, "send_call_context": value}
    assert _save(monkeypatch, {"crm": server}, {"crm": {**server, "enabled": False}}, form_save=True) == {
        **server, "enabled": False}


def test_the_raw_editor_can_still_grant(monkeypatch):
    granted = {**SERVER, "send_call_context": True}
    assert _save(monkeypatch, {"crm": SERVER}, {"crm": granted}) == granted


@pytest.mark.asyncio
@pytest.mark.parametrize("form_save", [True, False])
async def test_the_yaml_endpoint_passes_form_save_on(monkeypatch, form_save):
    persisted = []

    async def reconcile(result):
        return result

    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {"mcp": {"servers": {"crm": SERVER}}})
    monkeypatch.setattr(config, "persist_config_content",
                        lambda text: persisted.append(yaml.safe_load(text)) or {"status": "success"})
    monkeypatch.setattr(config, "reconcile_apply_result_with_engine_state", reconcile)
    content = yaml.safe_dump({"mcp": {"servers": {"crm": {**SERVER, "enabled": False, "send_call_context": True}}}})
    await config.update_yaml_config(config.ConfigUpdate(content=content, form_save=form_save))
    assert ("send_call_context" in persisted[0]["mcp"]["servers"]["crm"]) is not form_save


EDITED = {**SERVER, "defaults": {"timeout_ms": 5000}}


@pytest.mark.parametrize("now", [False, "off", "${CRM_ENABLED:-false}"])
@pytest.mark.parametrize("command", [["crm"], ["other"]])
def test_a_stale_form_cannot_re_enable_a_disabled_server(monkeypatch, now, command):
    saved = {**SERVER, "enabled": now, "command": command}
    crm = _save(monkeypatch, {"crm": saved}, {"crm": EDITED}, form_save=True)
    assert crm["enabled"] == now
    assert crm["defaults"] == {"timeout_ms": 5000}  # its other edits are saved


def test_a_stale_form_that_omits_enabled_cannot_re_enable_a_disabled_server(monkeypatch):
    stale = {key: value for key, value in EDITED.items() if key != "enabled"}
    assert _save(monkeypatch, {"crm": {**SERVER, "enabled": False}}, {"crm": stale}, form_save=True)["enabled"] is False


def test_a_form_can_switch_a_server_on(monkeypatch):
    assert _save(monkeypatch, {"crm": {**SERVER, "enabled": False}}, {"crm": SERVER}, form_save=True,
                 mcp_servers_switched_on=["crm"]) == SERVER


def test_a_form_can_add_an_enabled_server(monkeypatch):
    new = {"enabled": True, "transport": "stdio", "command": ["crm"]}
    assert _save(monkeypatch, {}, {"crm": new}, form_save=True, mcp_servers_switched_on=["crm"]) == new


def test_a_stale_form_cannot_bring_a_deleted_server_back_on(monkeypatch):
    assert _save(monkeypatch, {}, {"crm": EDITED}, form_save=True)["enabled"] is False


def _save_master(monkeypatch, saved, submitted, **options):
    persisted = []
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: saved)
    monkeypatch.setattr(config, "persist_config_content", lambda text: persisted.append(yaml.safe_load(text)))
    config._save_editor_config(yaml.safe_dump({"mcp": submitted, "llm": {"model": "new"}}), **options)
    assert persisted[0]["llm"] == {"model": "new"}  # other edits are saved
    return persisted[0]["mcp"]["enabled"]


@pytest.mark.parametrize("saved, kept", [
    ({"mcp": {"enabled": False}}, False),
    ({"mcp": {"enabled": "${MCP_ENABLED:-false}"}}, "${MCP_ENABLED:-false}"),
    ({"mcp": {}}, False),  # the engine leaves MCP off when the key is missing
    ({}, False),
])
def test_a_stale_form_cannot_turn_mcp_back_on(monkeypatch, saved, kept):
    assert _save_master(monkeypatch, saved, {"enabled": True}, form_save=True) == kept


def test_mcp_can_be_switched_on_or_off_or_left_on(monkeypatch):
    off, on = {"mcp": {"enabled": False}}, {"mcp": {"enabled": True}}
    assert _save_master(monkeypatch, off, {"enabled": True}, form_save=True, mcp_switched_on=True) is True
    assert _save_master(monkeypatch, off, {"enabled": True}) is True  # the raw editor
    assert _save_master(monkeypatch, on, {"enabled": True}, form_save=True) is True
    assert _save_master(monkeypatch, on, {"enabled": False}, form_save=True) is False


def test_the_raw_editor_can_still_enable(monkeypatch):
    assert _save(monkeypatch, {"crm": {**SERVER, "enabled": False}}, {"crm": SERVER}) == SERVER


def test_keeping_one_server_disabled_leaves_a_server_sharing_its_anchor(monkeypatch):
    persisted = []
    monkeypatch.setattr(config, "_read_merged_config_dict",
                        lambda: {"mcp": {"servers": {"a": {**SERVER, "enabled": False}, "b": dict(SERVER)}}})
    monkeypatch.setattr(config, "persist_config_content", lambda text: persisted.append(yaml.safe_load(text)))
    config._save_editor_config(yaml.safe_dump({"mcp": {"servers": {"a": EDITED, "b": EDITED}}}), form_save=True)
    assert persisted[0]["mcp"]["servers"] == {"a": {**EDITED, "enabled": False}, "b": EDITED}


@pytest.mark.asyncio
@pytest.mark.parametrize("switched_on, master", [([], True), (["crm"], False)])
async def test_the_yaml_endpoint_passes_what_was_switched_on(monkeypatch, switched_on, master):
    persisted = []

    async def reconcile(result):
        return result

    monkeypatch.setattr(config, "_read_merged_config_dict",
                        lambda: {"mcp": {"enabled": False, "servers": {"crm": {**SERVER, "enabled": False}}}})
    monkeypatch.setattr(config, "persist_config_content",
                        lambda text: persisted.append(yaml.safe_load(text)) or {"status": "success"})
    monkeypatch.setattr(config, "reconcile_apply_result_with_engine_state", reconcile)
    content = yaml.safe_dump({"mcp": {"enabled": True, "servers": {"crm": EDITED}}})
    await config.update_yaml_config(config.ConfigUpdate(
        content=content, form_save=True, mcp_servers_switched_on=switched_on, mcp_switched_on=master))
    assert persisted[0]["mcp"]["enabled"] is master
    assert persisted[0]["mcp"]["servers"]["crm"]["enabled"] is bool(switched_on)
