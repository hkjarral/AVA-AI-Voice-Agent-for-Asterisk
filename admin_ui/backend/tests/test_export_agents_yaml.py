import pytest
import yaml
from agents_store import AgentsStore
from export_agents_yaml import export_yaml
from src.tools.telephony.hangup_policy import HangupPolicyConfigError

def test_roundtrip(tmp_path):
    store = AgentsStore(db_path=str(tmp_path / "agents.db"))
    store.create(display_name="Sales", provider="p", prompt="sys", greeting="hi",
                 extra_json='{"pipeline":"local_hybrid"}',
                 tool_configs_json='{"transfer":{"destination_policy":"none","destination_keys":[]}}',
                 hangup_policy_json='{"strategy":"extend","end_call":["да","нет"]}')
    out = export_yaml(store)
    doc = yaml.safe_load(out)
    assert doc["contexts"]["sales"]["prompt"] == "sys"
    assert doc["contexts"]["sales"]["pipeline"] == "local_hybrid"
    assert doc["contexts"]["sales"]["tool_configs"]["transfer"]["destination_policy"] == "none"
    assert doc["contexts"]["sales"]["hangup_policy"] == {
        "strategy": "extend",
        "end_call": ["да", "нет"],
    }


def test_malformed_json_fields_skipped_not_crashed(tmp_path):
    """An agent with bad tools_json or extra_json must not abort the whole export."""
    store = AgentsStore(db_path=str(tmp_path / "agents.db"))
    store.create(display_name="Good", provider="p", prompt="good")
    store.create(display_name="Bad", provider="p", prompt="bad",
                 tools_json="not-json", extra_json="{broken")
    out = export_yaml(store)
    doc = yaml.safe_load(out)
    # Both agents appear in the output
    assert "good" in doc["contexts"]
    assert "bad" in doc["contexts"]
    # Malformed fields are simply absent (skipped), not raised
    assert "tools" not in doc["contexts"]["bad"]


def test_malformed_hangup_policy_aborts_lossy_export(tmp_path):
    store = AgentsStore(db_path=str(tmp_path / "agents.db"))
    store.create(
        display_name="Unsafe",
        provider="p",
        prompt="bad policy",
        hangup_policy_json="{broken",
    )

    with pytest.raises(HangupPolicyConfigError, match="valid JSON"):
        export_yaml(store)


def test_canonical_tool_configs_win_over_stale_extra_payload(tmp_path):
    store = AgentsStore(db_path=str(tmp_path / "agents.db"))
    store.create(
        display_name="Scoped",
        provider="p",
        prompt="sys",
        tool_configs_json='{"voicemail":{"mailbox_policy":"selected","mailbox_key":"sales"}}',
        extra_json='{"tool_configs":{"voicemail":{"mailbox_policy":"none","mailbox_key":null}}}',
    )

    doc = yaml.safe_load(export_yaml(store))

    assert doc["contexts"]["scoped"]["tool_configs"] == {
        "voicemail": {"mailbox_policy": "selected", "mailbox_key": "sales"}
    }


def test_redacted_recovery_export_omits_private_fields_and_preserves_public_values(tmp_path):
    with AgentsStore(db_path=str(tmp_path / "agents.db")) as store:
        store.create(display_name="Support", provider="local", prompt="Public prompt",
                     extra_json='{"pipeline":"local","tool_overrides":{"hook":{"url":"https://fixture.invalid/secret","headers":{"X-Version":"private","Content-Type":"text/plain"}}}}')
        assert "fixture.invalid/secret" in export_yaml(store, redact=False)
        assert export_yaml(store) == export_yaml(store, redact=True)
        context = yaml.safe_load(export_yaml(store, redact=True))["contexts"]["support"]
        assert context["pipeline"] == "local" and context["prompt"] == "Public prompt"
        assert context["tool_overrides"]["hook"] == {"headers": {"Content-Type": "text/plain"}}


def test_recovery_cli_requires_explicit_secret_opt_in(tmp_path, monkeypatch, capsys):
    import export_agents_yaml as recovery

    database = str(tmp_path / "agents.db")
    with AgentsStore(db_path=database) as store:
        store.create(display_name="Support", provider="local", prompt="Visible",
                     extra_json='{"api_key":"synthetic-private-value","language":"en"}')
        original = recovery.export_yaml(store, redact=False)
    monkeypatch.setattr(recovery, "AgentsStore", lambda: AgentsStore(db_path=database))

    for flags in ([], ["--redact"]):
        recovery.main(flags)
        output = capsys.readouterr()
        assert "synthetic-private-value" not in output.out
        assert yaml.safe_load(output.out)["contexts"]["support"]["language"] == "en"
        assert output.err == ""

    recovery.main(["--include-secrets"])
    output = capsys.readouterr()
    assert output.out == original
    assert "synthetic-private-value" in output.out
    assert "credentials" in output.err
    assert "synthetic-private-value" not in output.err

    with pytest.raises(SystemExit):
        recovery.main(["--include-secrets", "--redact"])
    assert not capsys.readouterr().out
