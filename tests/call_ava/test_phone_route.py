from types import SimpleNamespace
import pytest
from src.core.call_ava_agent import phone_route, phone_route_reason


@pytest.mark.parametrize("config_type", [dict, SimpleNamespace])
def test_saved_and_inherited_route_share_the_hosted_action_restriction(config_type):
    config = config_type(
        providers={
            "hosted": {"type": "elevenlabs_agent"},
            "safe": {"type": "openai_realtime"},
            "off": {"type": "grok", "enabled": False},
        },
        pipelines={"desk": {"tts": "elevenlabs_tts"}},
        default_provider="hosted",
        active_pipeline="desk",
    )
    assert phone_route_reason(config, None, {"provider": "hosted"}) == "hosted_actions"
    assert phone_route_reason(config, {"kind": "provider", "name": "hosted"}, None) == "hosted_actions"
    for selected, context, wanted in [
        (None, {"provider": "safe"}, ("provider", "safe")),
        ({"kind": "pipeline", "name": "desk"}, None, ("pipeline", "desk")),
        (None, {"pipeline": "desk", "provider": "hosted"}, ("pipeline", "desk")),
    ]:
        assert phone_route(config, selected, context) == wanted
        assert phone_route_reason(config, selected, context) is None
    for selected, context in [
        (None, None),
        ({"kind": "provider", "name": "off"}, None),
        ({"kind": "pipeline", "name": "missing"}, None),
    ]:
        assert phone_route(config, selected, context) is None
        assert phone_route_reason(config, selected, context) == "unavailable"


@pytest.mark.parametrize("extra_tools", [[{"type": "mcp"}], [{"type": "file_search"}], [{"type": "x_search"}], [{"type": "web_search"}]])
def test_grok_native_tools_refuse_alias_in_selected_and_inherited_routes(extra_tools):
    config = {"providers": {"operator": {"type": "grok", "extra_tools": extra_tools}}}
    for selected, context in [({"kind": "provider", "name": "operator"}, None),
                              (None, {"provider": "operator"})]:
        assert phone_route_reason(config, selected, context) == "hosted_actions"
        assert phone_route(config, selected, context) is None
    assert config["providers"]["operator"]["extra_tools"] == extra_tools
