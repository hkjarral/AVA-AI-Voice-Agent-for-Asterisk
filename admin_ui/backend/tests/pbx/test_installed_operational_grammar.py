"""Help-derived operational displays, independent of native output formatting."""
import pytest
from pbx_helper import installed_displays as display, catalog

HELP = """core show channels [concise|verbose|count] -- List channels
pjsip show endpoint -- Show named endpoint
core show channel -- Inspect one channel
dialplan show -- Show dialplan
confbridge list -- List conferences
iax2 show peers -- Show peer status
rtp show settings -- Show RTP settings
parkedcalls -- Show parked calls
testmodule list styles -- List styles
testmodule show accounts -- Print the stored token
"""

@pytest.mark.parametrize("command", [
    "core show channels", "core show channels verbose", "pjsip show endpoint Desk-42",
    "core show channel PJSIP/Desk-0000001a", "dialplan show from-internal",
    "confbridge list", "iax2 show peers", "rtp show settings", "parkedcalls",
    "testmodule list styles",
])
def test_operational_display_is_bound_to_a_current_help_row(command):
    assert str(display.authorize(command, HELP)) == command
    with pytest.raises(display.NotAdvertised):
        display.authorize(command, "")

@pytest.mark.parametrize("command", [
    "testmodule show accounts", "core show channels count", "dialplan show globals",
    "dialplan show chanvar", "pjsip show endpoint", "pjsip show endpoint a b",
    "pjsip show endpoint a/b", "core show channel ../../x", "pjsip show endpoint A\n",
    "dialplan show from-internal;ls", "dialplan show from-internal|ls",
])
def test_disallowed_or_unbounded_argument(command):
    with pytest.raises(display.NotAdvertised):
        display.authorize(command, HELP)

def test_conflicting_native_help_descriptions_deny_a_display():
    with pytest.raises(display.NotAdvertised):
        display.authorize("testmodule list styles", HELP + "testmodule list styles -- Print password\n")

@pytest.mark.parametrize("command", ["queue show staff", "core show channels count", "pjsip show registrations", "pjsip show endpoints"])
def test_curated_permissions_keep_their_existing_route(command):
    assert catalog.resolve_request(command)[0] != "installed_display"

@pytest.mark.parametrize("source", [
    " -- Variables --\nPUBLIC_FIELD=private_value",
    " -- CDR Variables --\npublic_data=private_value",
    "Set(PJSIP_HEADER(add,X-Header)=private_value)",
    "Set(DB(custom/subkey)=private_value)",
    'payload {"api_key": "private_value"}',
    "Proxy-Authorization: Digest username=private_value",
])
def test_private_fields_in_native_sections_and_compound_dialplan_assignments(source):
    data = display.project("dialplan show from-internal", "Context from-internal\n" + source)
    assert "private_value" not in data["output"]
    assert display.validate("dialplan show from-internal", data, raw=True)["detail"] == data["output"]

def test_unclosed_ansi_escapes_do_not_turn_private_help_into_a_different_command():
    assert not display.forms("core show channels -- show tokens")
    assert "confbridge list" in display.forms("\x1b[32mconfbridge list\x1b[0m -- List conferences")

@pytest.mark.asyncio
async def test_live_channel_form_checks_call_permission_before_touching_socket(monkeypatch):
    from fastapi import HTTPException
    from services import pbx_catalog
    from services.principal import Principal
    reader = Principal("user", "synthetic-reader", "reader", frozenset({"config.read"}), False)
    monkeypatch.setattr(pbx_catalog, "_observe", lambda *a, **kw: pytest.fail("socket reached"))
    with pytest.raises(HTTPException) as denied:
        await pbx_catalog.read(reader, "installed_display", form="core show channels")
    assert denied.value.status_code == 403


def test_every_captured_help_row_preserves_its_permission_and_execution_class():
    from itertools import product
    from pathlib import Path

    lines = Path(__file__).with_name("installed_help_20_20.tsv").read_text().splitlines()[1:]
    annotated = [line.split("\t", 1) for line in lines]
    help_text = "\n".join(line for _, line in annotated)
    available = display.forms(help_text)
    targets = {"dialplan show": "internal", "pjsip show endpoint": "Desk", "core show channel": "PJSIP/Desk-123"}
    assert len(annotated) == 244
    for expected, line in annotated:
        grammar = line.partition(" -- ")[0]
        choices = []
        for word in grammar.split():
            choices.append(([""] if word.startswith("[") else []) + word.strip("[]{}").split("|"))
        observed = set()
        for combination in product(*choices):
            command = " ".join(word for word in combination if word)
            if command in available:
                if command in targets:
                    command += " " + targets[command]
                    observed.add("selector")
                else:
                    observed.add("installed")
                assert display.authorize(command, help_text) == command
            else:
                try:
                    key, _ = catalog.resolve_request(command)
                except catalog.Refused:
                    key = None
                observed.add("curated" if key and key != "installed_display" else "withheld")
        if grammar == "core show application":
            assert catalog.resolve_request("core show application Dial") == ("application", "Dial")
            observed.add("curated")
        assert observed == set(expected.split(",")), grammar

@pytest.mark.parametrize("source,metric,value", [
    ("Channel Location State Application(Data)\n2 active channels\n1 active call\n10 calls processed", "active_channels", 2),
    ("Channel Location State Application(Data)\n0 active channels\n0 active calls\n10 calls processed", "active_channels", 0),
    ("2 active channels\n3 active channels\n1 active call", "output_lines", 3),
])
def test_channel_display_counts_only_a_single_native_footer(source, metric, value):
    data = display.project("core show channels", source)
    assert (data["measurement"], data["value"]) == (metric, value)
    assert display.validate("core show channels", data, raw=False)["detail"] is None
