import pytest
from fastapi import HTTPException
from api import config
import yaml


@pytest.mark.parametrize("structured", [True, False])
def test_omitted_fields_survive_structured_forms_and_can_be_deleted_in_raw_yaml(monkeypatch, structured):
    persisted = []
    previous = {"providers": {"desk": {"greeting": "Old", "instructions": "Keep", "voice": "v"},
                              "removed": {"greeting": "Deleted"}},
                "llm": {"initial_greeting": "Global", "prompt": "Global role"},
                "pipelines": {"tour": {"options": {"llm": {"system_prompt": "Tour"}}}}}
    submitted = {"providers": {"desk": {"voice": "w", "greeting": "An intentional edit"}},
                 "llm": {"model": "changed"}, "pipelines": {"tour": {"llm": "other"}}}
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: previous)
    monkeypatch.setattr(config, "persist_config_content", lambda text: persisted.append(yaml.safe_load(text)))
    config._save_editor_config(yaml.safe_dump(submitted), preserve_agent_text=structured)
    saved = persisted[0]
    assert "removed" not in saved["providers"]
    assert saved["providers"]["desk"]["greeting"] == "An intentional edit"
    assert ("instructions" in saved["providers"]["desk"]) == structured
    assert ("prompt" in saved["llm"]) == structured
    if structured:
        assert saved["pipelines"]["tour"]["options"]["llm"]["system_prompt"] == "Tour"
    else:
        assert "options" not in saved["pipelines"]["tour"]


@pytest.mark.asyncio
async def test_admin_ownership_state_does_not_report_empty_usage_on_failure(monkeypatch):
    from migrations import m4_agent_text
    monkeypatch.setattr(m4_agent_text, "read_agent_text_state", lambda: {"status": "unavailable"})
    with pytest.raises(HTTPException) as exc:
        await config.agent_text_state("deprecations")
    assert exc.value.status_code == 503
