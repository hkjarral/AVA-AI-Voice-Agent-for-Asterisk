"""Invented identities; only display grammar is derived from approved recordings."""

import json
import pytest
from pbx_helper import catalog, ctl
from services import pbx_catalog, pbx_catalog_settings

ENDPOINT_HEADER = (
    """ Endpoint:  <Endpoint/CID.....................................>  <State.....>  <Channels.>
    I/OAuth:  <AuthId/UserName...........................................................>
        Aor:  <Aor............................................>  <MaxContact>
      Contact:  <Aor/ContactUri..........................> <Hash....> <Status> <RTT(ms)..>
  Transport:  <TransportId........>  <Type>  <cos>  <tos>  <BindAddress..................>
   Identify:  <Identify/Endpoint.........................................................>
        Match:  <criteria.........................>
    Channel:  <ChannelId......................................>  <State.....>  <Time.....>
        Exten: <DialedExten...........>  CLCID: <ConnectedLineCID.......>
"""
    + ("=" * 90)
    + "\n"
)
ENDPOINT = ENDPOINT_HEADER + """ Endpoint:  101/privateCID     Unavailable  0 of inf
     InAuth:  privateAuth/101
        Aor:  101  1
"""
CONTACT_HEADER = (
    "  Contact:  <Aor/ContactUri..............................> <Hash....> <Status> <RTT(ms)..>\n"
    + "=" * 90
    + "\n"
)
CONTACT = (
    CONTACT_HEADER
    + " Contact:  hidden/sip:privateUser@192.0.2.20:5060   abcdef0123 Avail 12.000\n\nObjects found: 1\n"
)
QUEUE = """privateQueue has 0 calls (max unlimited) in 'ringall' strategy (0s holdtime, 0s talktime), W:0, C:0, A:0, SL:0.0%, SL2:0.0% within 60s
   Members:
      privateMember (Local/101@private-context from hint:101@private-hint) (ringinuse enabled)\x1b[0m (\x1b[1;31;40mBusy\x1b[0m) has taken no calls yet (login was 5 secs ago)
   No Callers

secondQueue has 0 calls (max unlimited) in 'ringall' strategy (0s holdtime, 0s talktime), W:0, C:0, A:0, SL:0.0%, SL2:0.0% within 0s
   No Members
   No Callers
"""


@pytest.mark.parametrize(
    "key,text,expected",
    [
        (
            "endpoints",
            ENDPOINT,
            {
                "observed_endpoints": 1,
                "unavailable_endpoints": 1,
                "active_channels": 0,
                "inventory_complete": False,
            },
        ),
        (
            "contacts",
            CONTACT,
            {
                "observed_contacts": 1,
                "available_contacts": 1,
                "inventory_complete": True,
            },
        ),
        (
            "queues",
            QUEUE,
            {
                "observed_queues": 2,
                "queued_callers": 0,
                "observed_members": 1,
                "inventory_complete": False,
            },
        ),
    ],
)
def test_complete_reviewed_layouts_only_safe_aggregates(key, text, expected):
    result = catalog.parse(key, text)
    assert result == expected and pbx_catalog.validate(key, result) == result
    assert not any(
        value in json.dumps(result)
        for value in ["private", "192.0.2.20", "abcdef0123", "101", "hidden"]
    )
    assert catalog.resolve(catalog.COMMANDS[key].value) == key


@pytest.mark.parametrize(
    "key,text",
    [
        ("endpoints", ENDPOINT.replace("Unavailable", "Avail")),
        ("endpoints", ENDPOINT.replace("0 of inf", "1 of inf")),
        ("endpoints", ENDPOINT.replace("Aor:  101  1", "Aor:  102  1")),
        ("endpoints", ENDPOINT.replace("InAuth:", "Password:")),
        ("endpoints", ENDPOINT.rsplit("Aor:", 1)[0]),
        ("endpoints", ENDPOINT + ENDPOINT[len(ENDPOINT_HEADER) :]),
        ("endpoints", ENDPOINT + "secret=value\n"),
        ("contacts", CONTACT.replace("Objects found: 1", "Objects found: 2")),
        ("contacts", CONTACT.replace("Avail", "NonQual")),
        ("contacts", CONTACT.replace("abcdef0123", "not-a-hash")),
        ("contacts", CONTACT + "password=private\n"),
        ("queues", QUEUE.replace("has 0 calls", "has 1 calls", 1)),
        ("queues", QUEUE.replace("No Callers", "1. private caller", 1)),
        ("queues", QUEUE.replace("ringall", "random")),
        ("queues", QUEUE.replace("Busy", "In use")),
        ("queues", QUEUE.replace("No Members", "Members:")),
        ("queues", QUEUE.replace("No Callers", "", 1)),
        ("queues", QUEUE.replace("\x1b[0m", "\x1b[2J", 1)),
        ("queues", QUEUE + "password=private\n"),
        ("queues", QUEUE.replace("secondQueue", "privateQueue")),
    ],
)
def test_unreviewed_or_incomplete_listing_is_unknown(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text)


def test_row_limits_and_declared_empty_contacts():
    assert (
        catalog.parse("contacts", CONTACT_HEADER + "Objects found: 0")[
            "observed_contacts"
        ]
        == 0
    )
    for key, text in [
        (
            "contacts",
            CONTACT_HEADER
            + (" Contact: hidden/sip:private@192.0.2.20 abcdef0123 Avail 1.0\n" * 501)
            + "Objects found: 501",
        ),
        ("endpoints", ENDPOINT_HEADER + (ENDPOINT[len(ENDPOINT_HEADER) :] * 501)),
        ("queues", QUEUE * 501),
    ]:
        with pytest.raises(ctl.UnrecognisedOutput):
            catalog.parse(key, text)


def test_new_groups_default_off_and_upgrade_preserves_old_choices():
    import sqlite3

    db = sqlite3.connect(":memory:")
    db.execute(
        "CREATE TABLE pbx_catalog_settings(id INTEGER PRIMARY KEY,document TEXT,version INTEGER)"
    )
    old = {"enabled": {"uptime": True, "channels": False, "pjsip_module": True}}
    db.execute("INSERT INTO pbx_catalog_settings VALUES(1,?,7)", (json.dumps(old),))
    result = pbx_catalog_settings.read_in(db)
    assert result["version"] == 7 and result["enabled"]["uptime"] is True
    assert all(
        result["enabled"][key] is False for key in ("queues", "endpoints", "contacts")
    )


@pytest.mark.parametrize("key", ["queues", "endpoints", "contacts"])
@pytest.mark.asyncio
async def test_new_group_disabled_precedes_io_and_no_calls_grant(key, monkeypatch):
    from services.principal import Principal

    principal = Principal(
        "user", "invented", "viewer", frozenset({"config.read", "calls.read"}), False
    )
    monkeypatch.setattr(pbx_catalog, "enabled", lambda _: False)
    monkeypatch.setattr(pbx_catalog, "_observe", lambda _: pytest.fail("no helper"))
    assert (await pbx_catalog.read(principal, key))["reason"] == "disabled"
    if key == "queues":
        principal = Principal(
            "user", "invented", "viewer", frozenset({"config.read"}), False
        )
        with pytest.raises(Exception) as e:
            await pbx_catalog.read(principal, key)
        assert e.value.status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "key,reply",
    [
        ("queues", {"ok": False, "error": "unrecognised_asterisk_output"}),
        (
            "endpoints",
            {
                "ok": True,
                "result": {
                    "observed_endpoints": 1,
                    "unavailable_endpoints": 1,
                    "active_channels": 0,
                    "inventory_complete": False,
                    "private": "secret",
                },
            },
        ),
        (
            "contacts",
            {
                "ok": True,
                "result": {
                    "observed_contacts": 1,
                    "available_contacts": 2,
                    "inventory_complete": True,
                },
            },
        ),
        (
            "queues",
            {
                "ok": True,
                "result": {
                    "observed_queues": 1,
                    "queued_callers": 1,
                    "observed_members": 0,
                    "inventory_complete": False,
                },
            },
        ),
    ],
)
async def test_unreviewed_or_tampered_helper_output_is_unknown(key, reply, monkeypatch):
    from services import pbx_commands, pbx_launcher
    from unittest.mock import AsyncMock

    monkeypatch.setattr(pbx_commands, "_local", AsyncMock(return_value=True))
    monkeypatch.setattr(
        pbx_commands,
        "_probe_identity",
        AsyncMock(return_value=pbx_launcher.HostIds(999, 999)),
    )
    monkeypatch.setattr(pbx_launcher, "run_helper", AsyncMock(return_value=reply))
    result = await pbx_catalog._observe(key)
    assert (
        result["coverage"] == "unknown"
        and result["data"] is None
        and result["reason"] == "invalid_evidence"
    )
    assert "secret" not in json.dumps(result)


@pytest.mark.parametrize(
    "key,text",
    [
        (
            "queues",
            QUEUE.replace(
                "   No Callers",
                "      privateMember (Local/101@private-context from hint:101@private-hint) (ringinuse enabled) (Busy) has taken no calls yet (login was 8 secs ago)\n   No Callers",
                1,
            ),
        ),
        (
            "contacts",
            CONTACT_HEADER
            + " Contact: hidden/sip:private@192.0.2.20 abcdef0123 Avail 1.0\n" * 2
            + "Objects found: 2",
        ),
    ],
)
def test_duplicate_resource_rows_are_not_additive_evidence(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text)
