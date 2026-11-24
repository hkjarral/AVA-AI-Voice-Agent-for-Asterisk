from secrets import token_hex
from unittest.mock import AsyncMock

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import config, tools
from services.yaml_secrets import mask_yaml_secrets, restore_yaml_secrets


def test_mask_and_restore_yaml_preserves_comments_and_reference_fields():
    key = token_hex()
    source = f"# operator note\nproviders:\n  example:\n    api_key: {key} # credential\n    api_key_env: MODEL_AUTH\n"
    masked = mask_yaml_secrets(source)
    assert key not in masked and "# operator note" in masked
    marker = yaml.safe_load(masked)["providers"]["example"]["api_key"]
    assert marker.startswith("«secret:providers.example.api_key~")
    assert "api_key_env: MODEL_AUTH" in masked
    assert restore_yaml_secrets(masked, source) == source
    edited = masked.replace(marker, "replacement")
    assert yaml.safe_load(restore_yaml_secrets(edited, source))["providers"]["example"]["api_key"] == "replacement"


def test_references_stay_visible_and_embedded_defaults_are_masked():
    source = "api_key: ${MY_API_KEY}\nheaders:\n  Authorization: Bearer ${HTTP_AUTH}\n"
    assert mask_yaml_secrets(source) == source
    secret = token_hex()
    assert secret not in mask_yaml_secrets("api_key: ${MY_API_KEY:-" + secret + "}\n")


def test_secret_paths_keep_dotted_keys_and_list_positions_distinct():
    source = "a.b:\n  - api_key: one\na:\n  b:\n    - api_key: two\n"
    result = yaml.safe_load(mask_yaml_secrets(source))
    one, two = result["a.b"][0]["api_key"], result["a"]["b"][0]["api_key"]
    assert one != two
    with pytest.raises(ValueError):
        restore_yaml_secrets(mask_yaml_secrets(source).replace(two, one), source)
    with pytest.raises(ValueError):
        restore_yaml_secrets("x: «secret:a.b.api_key»\n", source)


@pytest.fixture
def api(tmp_path, monkeypatch):
    path = tmp_path / "base.yaml"
    local = tmp_path / "local.yaml"
    key = token_hex()
    cfg = {"providers": {"example": {"api_key": key}},
           "tools": {"hangup_call": {"smtp_password": key},
                     "custom_setting": {"service_token": key},
                     "lookup": {"kind": "generic_http_lookup", "phase": "pre_call", "enabled": True,
                                "url": "https://lookup.invalid", "headers": {"Authorization": key}}}}
    path.write_text(yaml.safe_dump(cfg, sort_keys=False))
    local.write_text("# operator note\n{}\n")
    monkeypatch.setattr(config.settings, "CONFIG_PATH", str(path))
    monkeypatch.setattr(config.settings, "LOCAL_CONFIG_PATH", str(local))
    monkeypatch.setattr(config.settings, "ENV_PATH", str(tmp_path / ".env"))
    monkeypatch.setattr(config, "_fetch_engine_config_state", AsyncMock(return_value=None))
    monkeypatch.setattr(config, "_validate_ai_agent_config", lambda *args, **kwargs: {"warnings": []})
    monkeypatch.setattr(config, "_migrate_inline_provider_secrets", lambda parsed: False)
    app = FastAPI()
    app.include_router(config.router, prefix="/config")
    app.include_router(tools.router, prefix="/tools")
    return TestClient(app), path, local, key


@pytest.mark.parametrize("route", ["/config", "/config/", "/tools/managed", "/tools/managed/lookup",
                                   "/tools/builtin", "/tools/builtin/hangup_call", "/tools/settings"])
def test_structured_reads_return_secret_presence(api, route):
    client, _, _, key = api
    response = client.get(route)
    assert response.status_code == 200 and key not in response.text
    assert '"set":true' in response.text


def test_raw_yaml_noop_is_byte_identical_and_concurrent_secret_change_is_preserved(api):
    client, base, local, key = api
    response = client.get("/config/yaml")
    content = response.json()["content"]
    assert key not in content and "«secret:providers.example.api_key~" in content
    original = local.read_bytes()
    assert client.post("/config/yaml", json={"content": content}).status_code == 200
    assert local.read_bytes() == original
    rotated = token_hex()
    base.write_text(base.read_text().replace(key, rotated))
    changed = client.post("/config/yaml", json={"content": content + "log_level: debug\n"})
    assert changed.status_code == 200 and rotated not in changed.text
    assert config._read_merged_config_dict()["providers"]["example"]["api_key"] == rotated


@pytest.mark.parametrize("method,route,payload", [
    ("patch", "/tools/builtin/hangup_call", {"smtp_password": {"set": True}}),
    ("put", "/tools/builtin/hangup_call", {"smtp_password": {"set": False}}),
    ("patch", "/tools/settings", {"custom_setting": {"service_token": {"set": True}}}),
    ("patch", "/tools/managed/lookup", {"headers": {"Authorization": {"set": True}}}),
    ("put", "/tools/managed/lookup", {"phase": "pre_call", "url": "https://lookup.invalid",
                                      "headers": {"Authorization": {"set": True}}}),
])
def test_structured_write_preserves_and_masks_echoed_secret(api, method, route, payload):
    client, _, local, key = api
    response = client.request(method, route, json=payload)
    assert response.status_code == 200 and key not in response.text
    assert '"set":true' in response.text
    assert "{'set'" not in local.read_text() and "set: true" not in local.read_text()
    cfg = config._read_merged_config_dict()["tools"]
    assert cfg["lookup"]["headers"]["Authorization"] == cfg["custom_setting"]["service_token"] == cfg["hangup_call"]["smtp_password"] == key


def test_managed_create_masks_secret_and_cannot_claim_unrelated_stored_value(api):
    client, _, _, key = api
    body = {"name": "new_tool", "phase": "pre_call", "url": "https://lookup.invalid", "headers": {"X-API-Key": {"set": True}}}
    assert client.post("/tools/managed", json=body).status_code == 400
    body["headers"]["X-API-Key"] = key
    response = client.post("/tools/managed", json=body)
    assert response.status_code == 201 and key not in response.text
    assert response.json()["config"]["headers"]["X-API-Key"] == {"set": True}


def test_invalid_yaml_never_returns_text_or_logs_source(api, caplog):
    client, base, _, key = api
    base.write_text(f"api_key: [{key}\n")
    response = client.get("/config/yaml")
    assert response.status_code == 400 and key not in response.text and key not in caplog.text
    refused = client.post("/config/yaml", json={"content": f"api_key: [{key}\n"})
    assert refused.status_code == 400 and key not in refused.text and key not in caplog.text


def test_invalid_structured_requests_do_not_reflect_private_input(api):
    client, _, _, key = api
    for route, body in [
        ("/config/yaml", {"content": {"api_key": key}}),
        ("/tools/managed", {"phase": "pre_call", "headers": {"Authorization": [key]}}),
    ]:
        result = client.post(route, json=body)
        assert result.status_code == 422 and key not in result.text


def test_opaque_structured_credentials_and_aliases_are_private(api):
    client, base, _, key = api
    base.write_text(f"provider_token: &t {key}\nlegacy_alias: *t\ncredentials: &c {{account: &account {key}}}\naccount_alias: *account\ncopy: *c\n")
    for route in ("/config", "/config/yaml"):
        assert key not in client.get(route).text


def test_concurrent_managed_edits_cannot_revert_a_credential_rotation(api, monkeypatch):
    client, base, _, old = api
    rotated = token_hex()
    async def rotate(_doc):
        base.write_text(base.read_text().replace(old, rotated))
    monkeypatch.setattr(tools, "_validate_summary_provider_selection", rotate)
    result = client.patch("/tools/managed/lookup", json={"headers": {"Authorization": {"set": True}}})
    assert result.status_code == 409
    assert config._read_merged_config_dict()["tools"]["lookup"]["headers"]["Authorization"] == rotated


def test_saved_provider_probe_uses_credential_only_for_saved_config(api, monkeypatch):
    import httpx

    client, base, _, key = api
    provider = {"llm_model": "gemini-test", "api_key": key}
    base.write_text(yaml.safe_dump({"providers": {"google_live": provider}}))
    masked = yaml.safe_load(client.get("/config/yaml").json()["content"])["providers"]["google_live"]
    stub = AsyncMock()
    stub.__aenter__.return_value = stub
    stub.get.return_value = httpx.Response(200)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: stub)
    reply = client.post("/config/providers/test", json={"name": "google_live", "config": masked})
    assert reply.json()["success"] and stub.get.await_args.kwargs["headers"] == {"x-goog-api-key": key}
    changed = client.post("/config/providers/test", json={"name": "google_live", "config": {**masked, "base_url": "https://changed.invalid"}})
    assert not changed.json()["success"] and stub.get.await_count == 1


def test_http_tool_probe_uses_scoped_saved_header_and_masks_receiver_echo(api, monkeypatch):
    import httpx

    client, _, _, key = api
    doc = yaml.safe_load(client.get("/config/yaml").json()["content"])["tools"]["lookup"]
    payload = {"tool_name": "lookup", "url": doc["url"], "headers": doc["headers"]}
    stub = AsyncMock()
    stub.__aenter__.return_value = stub
    stub.request.return_value = httpx.Response(200, text=key)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: stub)
    monkeypatch.setattr(tools, "_validate_http_tool_test_target", lambda url: None)
    response = client.post("/tools/test-http", json=payload)
    assert response.status_code == 200 and key not in response.text
    assert stub.request.await_args.kwargs["headers"]["Authorization"] == key
    refused = client.post("/tools/test-http", json={**payload, "url": "https://changed.invalid"})
    assert refused.status_code == 400 and stub.request.await_count == 1


@pytest.mark.parametrize("stored", ["api_key: [", "- a list\n"])
def test_valid_raw_save_leaves_unreadable_local_document_untouched(api, stored):
    client, _, local, key = api
    body = stored + " # " + key
    local.write_text(body)
    response = client.post("/config/yaml", json={"content": "valid_setting: true\n"})
    assert response.status_code == 400 and key not in response.text
    assert local.read_text() == body


def test_blank_raw_save_leaves_existing_document_untouched(api):
    client, _, local, key = api
    body = "api_key: " + key + "\n"
    local.write_text(body)
    response = client.post("/config/yaml", json={"content": "   \n"})
    assert response.status_code == 400 and key not in response.text
    assert local.read_text() == body


def test_location_and_embedded_credentials_mask_without_hiding_destinations(api):
    from services.yaml_secrets import mask_config, restore_config

    key = token_hex()
    url = f"https://user:{key}@example.invalid/hooks/{key}?sig={key}&mode={key}"
    doc = {"url": url, "body_template": f'{{"authorization": "Bearer {key}"}}',
           "servers": {"fixture": {"env": {"LABEL": key}, "args": ["sk-" + key]}},
           "ws_extra_headers": {"Version": key, "Accept": "application/json"},
           "headers": {"apikey": key, "X-Auth": key}, "query_params": {"sig": key},
           "service_account_json": '{"opaque":"' + key + '"}'}
    for raw in (True, False):
        masked = mask_config(doc, raw=raw)
        assert key not in repr(masked)
        assert "example.invalid/hooks/" in masked["url"] and "?sig=" in masked["url"]
        assert masked["ws_extra_headers"]["Accept"] == "application/json"
        assert restore_config(masked, doc) == doc


def test_fingerprinted_markers_can_move_only_to_private_unchanged_values():
    from services.yaml_secrets import mask_config, restore_config

    key = token_hex()
    current = {"tools": {"old": {"url": "https://example.invalid", "headers": {"X-Auth": key}}},
               "items": [{"title": "first"}, {"api_key": key}]}
    masked = mask_config(current, raw=True)
    clone = masked["tools"]["old"].copy()
    edited = {"tools": {"new": clone}, "items": masked["items"][1:]}
    assert restore_config(edited, current) == {"tools": {"new": current["tools"]["old"]}, "items": current["items"][1:]}
    marker = clone["headers"]["X-Auth"]
    with pytest.raises(ValueError):
        restore_config({"title": marker}, current)
    with pytest.raises(ValueError):
        restore_config({"tools": {"new": {**clone, "url": "https://other.invalid"}}}, current)
    current["tools"]["old"]["headers"]["X-Auth"] = token_hex()
    with pytest.raises(ValueError):
        restore_config(edited, current)


def test_reject_public_presence_markers_and_preserve_plain_selectors(api):
    from services.yaml_secrets import mask_config, restore_config

    doc = {"tools": {"leave_voicemail": {"default_mailbox_key": "operations"},
                     "microsoft_calendar": {"accounts": {"one": {"token_cache_path": "/stored/cache.json"}}}}}
    assert mask_config(doc) == doc
    with pytest.raises(ValueError):
        restore_config({"headers": {"Accept": {"set": True}}}, {"headers": {"Accept": "text/plain"}})
    with pytest.raises(ValueError):
        restore_config({"ordinary": {"set": False}}, {})


def test_masked_probe_handles_stored_url_query_body_and_structured_headers(api, monkeypatch):
    import httpx

    client, base, _, secret = api
    tool = {"url": f"https://example.invalid/hooks/{secret}?item={secret}", "method": "POST",
            "phase": "pre_call", "kind": "generic_http_lookup", "headers": {"X-Auth": secret},
            "query_params": {"note": secret}, "body_template": '{"msg":"Bearer ' + secret + '"}'}
    base.write_text(yaml.safe_dump({"tools": {"fixture": tool}}))
    visible = client.get("/tools/managed/fixture").json()["config"]
    stub = AsyncMock()
    stub.__aenter__.return_value = stub
    stub.request.return_value = httpx.Response(200, text=secret)
    monkeypatch.setattr(httpx, "AsyncClient", lambda **_: stub)
    monkeypatch.setattr(tools, "_validate_http_tool_test_target", lambda _: None)
    response = client.post("/tools/test-http", json={**visible, "tool_name": "fixture"})
    assert response.status_code == 200 and response.json()["success"] and secret not in response.text
    assert stub.request.await_args.kwargs["url"] == tool["url"]
    modified = {**visible, "url": visible["url"].replace("example.invalid", "unapproved.invalid"), "tool_name": "fixture"}
    assert client.post("/tools/test-http", json=modified).status_code == 400 and stub.request.await_count == 1


def test_markers_still_resolve_if_another_edit_already_moved_the_same_value():
    from services.yaml_secrets import mask_config, restore_config

    key = token_hex()
    original = {"items": [{"api_key": key}, {"title": "item"}]}
    edited = {"items": [{"title": "item"}, mask_config(original, raw=True)["items"][0]]}
    current = {"items": [{"title": "item"}, {"api_key": key}]}
    assert restore_config(edited, current) == current
    current["items"][1]["api_key"] = token_hex()
    with pytest.raises(ValueError):
        restore_config(edited, current)
