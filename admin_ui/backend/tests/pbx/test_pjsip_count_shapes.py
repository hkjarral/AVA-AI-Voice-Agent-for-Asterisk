"""Invented socket outputs reproducing local synthetic Asterisk20 display shapes."""

import json
import pytest
from pbx_helper import catalog, ctl
from services import pbx_catalog
from test_catalog_inventory import ENDPOINT_HEADER, ENDPOINT, CONTACT_HEADER, CONTACT

TRANSPORT = "  Transport:  synthetic-udp udp 0 0 192.0.2.1:5060\n"
OFFLINE = (
    ENDPOINT_HEADER
    + " Endpoint:  42 Unavailable 0 of inf\n Aor: 42 1\n"
    + TRANSPORT
    + "Objects found: 1\n"
)
REGISTERED = (
    ENDPOINT_HEADER
    + " Endpoint: 42 Not in use 0 of inf\n Aor: 42 1\n Contact: 42/sip:42@192.0.2.2:5093 abcdef0123 NonQual nan\n"
    + TRANSPORT
    + "Objects found: 1\n"
)
NONQUAL = (
    CONTACT_HEADER
    + " Contact: synthetic/sip:synthetic@192.0.2.2:5093 abcdef0123 NonQual nan\nObjects found: 1\n"
)


@pytest.mark.parametrize(
    "key,text,expected",
    [
        (
            "endpoints",
            OFFLINE,
            {
                "schema_version": 2,
                "observed_endpoints": 1,
                "unavailable_endpoints": 1,
                "not_in_use_endpoints": 0,
                "active_channels": 0,
                "listed_contacts": 0,
                "available_contacts": 0,
                "nonqualified_contacts": 0,
                "unavailable_contacts": 0,
                "inventory_complete": True,
            },
        ),
        (
            "endpoints",
            REGISTERED,
            {
                "schema_version": 2,
                "observed_endpoints": 1,
                "unavailable_endpoints": 0,
                "not_in_use_endpoints": 1,
                "active_channels": 0,
                "listed_contacts": 1,
                "available_contacts": 0,
                "nonqualified_contacts": 1,
                "unavailable_contacts": 0,
                "inventory_complete": True,
            },
        ),
        (
            "contacts",
            NONQUAL,
            {
                "schema_version": 2,
                "observed_contacts": 1,
                "available_contacts": 0,
                "nonqualified_contacts": 1,
                "unavailable_contacts": 0,
                "inventory_complete": True,
            },
        ),
    ],
)
def test_explicit_v2_counts_only(key, text, expected):
    result = catalog.parse(key, text, listing_schema=2)
    assert (
        result == expected
        and pbx_catalog.validate(key, result, listing_schema=2) == result
    )
    assert all(
        value not in json.dumps(result)
        for value in ("synthetic", "192.0.2", "abcdef0123", "NonQual", "sip:")
    )


@pytest.mark.parametrize(
    "key,text",
    [("endpoints", REGISTERED), ("contacts", NONQUAL), ("endpoints", OFFLINE)],
)
def test_legacy_default_remains_unknown_for_new_shapes(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text)


@pytest.mark.parametrize("key,text", [("endpoints", ENDPOINT), ("contacts", CONTACT)])
def test_existing_layouts_and_v1_payloads_preserved(key, text):
    old = catalog.parse(key, text)
    assert "schema_version" not in old
    new = catalog.parse(key, text, listing_schema=2)
    assert new["schema_version"] == 2
    for field, value in old.items():
        assert new[field] == value


@pytest.mark.parametrize(
    "key,text",
    [
        ("endpoints", REGISTERED.replace("Objects found: 1", "Objects found: 2")),
        ("endpoints", REGISTERED.replace("NonQual", "Unknown")),
        ("endpoints", REGISTERED.replace("nan", "inf")),
        ("endpoints", REGISTERED.replace("Aor: 42", "Aor: 43")),
        ("endpoints", REGISTERED.replace("Contact: 42/", "Contact: 43/")),
        ("endpoints", REGISTERED.replace("Not in use", "In use")),
        ("endpoints", REGISTERED.replace("0 of inf", "1 of inf")),
        ("endpoints", REGISTERED.replace(TRANSPORT, "")),
        ("endpoints", REGISTERED + "Auth: private-secret\n"),
        ("contacts", NONQUAL.replace("Objects found: 1", "Objects found: 0")),
        ("contacts", NONQUAL.replace("NonQual nan", "Avail nan")),
        ("contacts", NONQUAL.replace("NonQual nan", "Unavail 12.000")),
        ("contacts", NONQUAL.replace("NonQual nan", "NonQual 12.000")),
        (
            "contacts",
            "No ethernet interface found for seeding global EID. You will have to set it manually.\n"
            + NONQUAL,
        ),
    ],
)
def test_unknown_or_incomplete_output_is_not_evidence(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text, listing_schema=2)


@pytest.mark.parametrize("key", ["endpoints", "contacts"])
def test_explicit_empty_native_listing_and_strict_schema(key):
    result = catalog.parse(key, "No objects found.\n", listing_schema=2)
    assert result["inventory_complete"] is True and all(
        value == 0
        for name, value in result.items()
        if name not in {"schema_version", "inventory_complete"}
    )
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, "No objects found.\n", listing_schema=3)


@pytest.mark.parametrize(
    "read_request",
    [
        {"op": "catalog_read", "check": "contacts", "listing_schema": True},
        {"op": "catalog_read", "check": "contacts", "listing_schema": 3},
        {"op": "catalog_read", "check": "uptime", "listing_schema": 2},
    ],
)
def test_helper_schema_refused_before_socket(read_request, monkeypatch):
    from pbx_helper import ops

    monkeypatch.setattr(ctl, "run", lambda *a, **kw: pytest.fail("no socket"))
    with pytest.raises(ops.OperationError):
        ops.dispatch(read_request)


def test_helper_v2_fixed_read(monkeypatch):
    from pbx_helper import ops

    seen = []

    def run(command, arg=None, **kwargs):
        seen.append((command, arg, kwargs["require_socket_identity"]))
        return NONQUAL

    monkeypatch.setattr(ctl, "run", run)
    result = ops.dispatch(
        {"op": "catalog_read", "check": "contacts", "listing_schema": 2}
    )
    assert result["nonqualified_contacts"] == 1 and seen == [
        (ctl.Command.CONTACTS, None, True)
    ]


@pytest.mark.asyncio
async def test_typed_tool_selects_v2_without_changing_other_command_abi(monkeypatch):
    from assistant.tools import pbx_catalog as tool
    from services.principal import Principal
    from unittest.mock import AsyncMock

    actor = Principal(
        "user", "synthetic", "operator", frozenset({"config.read"}), False
    )
    reader = AsyncMock(
        return_value={"coverage": "unknown", "reason": "disabled", "data": None}
    )
    monkeypatch.setattr(pbx_catalog, "read", reader)
    await tool.curated_read(actor, tool.Read(command="pjsip show contacts"))
    assert reader.call_args.kwargs == {"listing_schema": 2}
    await tool.curated_read(actor, tool.Read(command="core show uptime"))
    assert reader.call_args.kwargs == {}


@pytest.mark.asyncio
async def test_v2_has_same_grant_and_switch_checks(monkeypatch):
    from services.principal import Principal
    from fastapi import HTTPException

    actor = Principal(
        "user", "synthetic", "operator", frozenset({"config.read"}), False
    )
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: False)
    assert (await pbx_catalog.read(actor, "contacts", listing_schema=2))[
        "reason"
    ] == "disabled"
    denied = Principal("user", "other", "other", frozenset(), False)
    with pytest.raises(HTTPException) as error:
        await pbx_catalog.read(denied, "contacts", listing_schema=2)
    assert error.value.status_code == 403


@pytest.mark.parametrize(
    "key,text",
    [
        ("endpoints", REGISTERED.replace("NonQual nan", "Avail 12.000")),
        ("contacts", NONQUAL.replace("NonQual nan", "Avail 12.000")),
    ],
)
def test_available_shape_counts_are_distinct_from_nonqualified(key, text):
    result = catalog.parse(key, text, listing_schema=2)
    assert result["available_contacts"] == 1 and result["nonqualified_contacts"] == 0


@pytest.mark.parametrize(
    "key,text",
    [
        (
            "contacts",
            NONQUAL.replace("Objects found: 1", "Objects found: 2").replace(
                "Objects found: 2", NONQUAL.splitlines()[-2] + "\nObjects found: 2"
            ),
        ),
        ("endpoints", REGISTERED + REGISTERED[len(ENDPOINT_HEADER) :]),
    ],
)
def test_duplicate_or_appended_listings_rejected(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text, listing_schema=2)


@pytest.mark.parametrize(
    "patch",
    [
        {"available_contacts": 2},
        {"nonqualified_contacts": True},
        {"schema_version": True},
        {"private_uri": "sip:secret@192.0.2.2"},
    ],
)
def test_helper_output_cannot_add_private_fields_or_inconsistent_counts(patch):
    data = catalog.parse("contacts", NONQUAL, listing_schema=2)
    with pytest.raises(ValueError):
        pbx_catalog.validate("contacts", {**data, **patch}, listing_schema=2)


def test_native_schema2_is_a_valid_typed_tool_result_without_identifiers():
    from assistant.tools.pbx_catalog import Result

    for key, text in [("endpoints", REGISTERED), ("contacts", NONQUAL)]:
        result = Result.model_validate(
            {
                "coverage": "known",
                "observed_at": 1.0,
                "data": catalog.parse(key, text, listing_schema=2),
            }
        )
        assert result.data.schema_version == 2
        assert result.data.nonqualified_contacts == 1
        assert "192.0.2" not in result.model_dump_json()


@pytest.mark.parametrize("recovered", [False, True])
def test_qualified_available_loss_and_recovery_are_typed_counts(recovered):
    from assistant.tools.pbx_catalog import Result

    available = REGISTERED.replace("NonQual nan", "Avail 501.295")
    lost = available.replace("Not in use", "Unavailable").replace(
        "Avail 501.295", "Unavail nan"
    )
    final = available.replace("501.295", "503.473") if recovered else lost
    result = catalog.parse("endpoints", final, listing_schema=2)
    assert result["unavailable_contacts"] == (0 if recovered else 1)
    assert result["available_contacts"] == (1 if recovered else 0)
    assert result["unavailable_endpoints"] == (0 if recovered else 1)
    assert pbx_catalog.validate("endpoints", result, listing_schema=2) == result
    assert Result.model_validate(
        {"coverage": "known", "observed_at": 1.0, "data": result}
    ).data.unavailable_contacts == (0 if recovered else 1)
    contacts = NONQUAL.replace(
        "NonQual nan", "Avail 503.473" if recovered else "Unavail nan"
    )
    result = catalog.parse("contacts", contacts, listing_schema=2)
    assert result["unavailable_contacts"] == (0 if recovered else 1)
    assert result["nonqualified_contacts"] == 0
    assert Result.model_validate(
        {"coverage": "known", "observed_at": 1.0, "data": result}
    ).data.unavailable_contacts == (0 if recovered else 1)


@pytest.mark.parametrize(
    "endpoint,status",
    [
        ("Unavailable", "Avail 12.000"),
        ("Unavailable", "NonQual nan"),
        ("Not in use", "Unavail nan"),
    ],
)
def test_unverified_endpoint_contact_state_pairing_is_unknown(endpoint, status):
    text = REGISTERED.replace("Not in use", endpoint).replace("NonQual nan", status)
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("endpoints", text, listing_schema=2)


@pytest.mark.parametrize("key", ["endpoints", "contacts"])
def test_v1_remains_unknown_for_native_qualification_timeout(key):
    text = (
        REGISTERED.replace("Not in use", "Unavailable")
        if key == "endpoints"
        else NONQUAL
    ).replace("NonQual nan", "Unavail nan")
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text)
