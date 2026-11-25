"""Invented records preserving genuine synthetic native display layouts."""

import json
import sqlite3
from unittest.mock import AsyncMock
import httpx
import pytest
from fastapi import FastAPI
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog, pbx_catalog_settings as settings
from services.principal import Principal, get_principal

CODEC_HEADER = (
    "Disclaimer: this command is for informational purposes only.\n\tIt does not indicate anything about your configuration.\n      ID TYPE  NAME         FORMAT           DESCRIPTION\n"
    + "-" * 96
    + "\n"
)


def codec(
    number=1,
    kind="audio",
    name="invented",
    format="invented",
    description="Private description",
):
    return f"{number:8d} {kind:<5} {name:<12} {format:<16} ({description})"


DRIVER_HEADER = (
    f'{"Type":<16} {"Description":<40} {"Devicestate":<13} {"Presencestate":<13} {"Indications":<13} {"Transfer":<13}\n'
    + f'{"-------------":<16} {"-------------":<40} {"-------------":<13} {"-------------":<13} {"-------------":<13} {"-------------":<13}\n'
)
DRIVERS = (
    DRIVER_HEADER
    + f'{"PrivateDriver":<16} {"Private description":<40} {"yes":<13} {"no":<13} {"yes":<13} {"no":<13}\n----------\n1 channel drivers registered.'
)
FILES = (
    f'{"Format":<10} {"Name":<10} {"Extensions":<20}\n'
    + f'{"------":<10} {"----":<10} {"----------":<20}\n'
    + f'{"invented":<10} {"fixture":<10} {"fake|test":<20}\n1 file formats registered.'
)
IMAGES = "      Name Extensions                                        Description     Format\n      ---- ----------                                        -----------     ------\n\n0 image formats registered."
PERSON = Principal("user", "invented", "Human", frozenset({"config.read"}), False)
FORMS = [
    (
        "codecs",
        "core show codecs",
        CODEC_HEADER + codec(),
        {
            "observed_codecs": 1,
            "audio_codecs": 1,
            "video_codecs": 0,
            "image_codecs": 0,
            "text_codecs": 0,
            "inventory_complete": False,
        },
    ),
    (
        "channeltypes",
        "core show channeltypes",
        DRIVERS,
        {"registered_channeltypes": 1, "inventory_complete": True},
    ),
    (
        "file_formats",
        "core show file formats",
        FILES,
        {"registered_file_formats": 1, "inventory_complete": True},
    ),
    (
        "image_formats",
        "core show image formats",
        IMAGES,
        {"registered_image_formats": 0, "inventory_complete": True},
    ),
    (
        "pjsip_version",
        "pjsip show version",
        "PJPROJECT version currently running against: 2.17",
        {"pjproject_version": "2.17"},
    ),
]


@pytest.mark.parametrize("key,command,text,data", FORMS)
def test_native_forms_closed_typed_nonidentifying(
    key, command, text, data, monkeypatch
):
    assert catalog.resolve_request(command) == (key, None)
    result = catalog.parse(key, text)
    assert result == data and pbx_catalog.validate(key, result) == data
    assert "Private" not in json.dumps(result) and "invented" not in json.dumps(result)
    seen = []

    def run(command, arg=None, **kw):
        seen.append((command, arg, kw))
        return text

    monkeypatch.setattr(ctl, "run", run)
    assert ops.dispatch({"op": "catalog_read", "check": key}) == data
    assert seen == [
        (catalog.COMMANDS[key], None, {"timeout_s": 3, "require_socket_identity": True})
    ]


@pytest.mark.parametrize("kind", ["audio", "video", "image", "text"])
def test_codec_filters_reconcile_type_and_no_invented_footer(kind):
    key = "codecs_" + kind
    assert catalog.resolve("core show codecs " + kind) == key
    result = catalog.parse(key, CODEC_HEADER + codec(kind=kind))
    assert result[kind + "_codecs"] == 1 and result["inventory_complete"] is False
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(
            key, CODEC_HEADER + codec(kind="video" if kind == "audio" else "audio")
        )
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, CODEC_HEADER)


@pytest.mark.parametrize(
    "key,text",
    [
        ("codecs", CODEC_HEADER + codec() + "\n1 codecs registered."),
        ("codecs", CODEC_HEADER + codec() + "\n" + codec()),
        ("codecs", CODEC_HEADER + codec() + "\nsecret=private"),
        ("codecs", CODEC_HEADER + codec(description="bad\x1b[2J")),
        ("codecs", CODEC_HEADER + codec(kind="data")),
        ("codecs", "x" * 65537),
        ("channeltypes", DRIVERS.replace("1 channel", "2 channel")),
        ("channeltypes", DRIVERS.rsplit("\n", 1)[0]),
        ("channeltypes", DRIVERS + "\nextra"),
        ("file_formats", FILES.replace("1 file", "0 file")),
        ("file_formats", FILES.rsplit("\n", 1)[0]),
        ("image_formats", IMAGES.replace("0 image", "1 image")),
        ("pjsip_version", "PJPROJECT version currently running against: privatehost"),
        ("pjsip_version", "PJPROJECT version currently running against: 2.17\nsecret"),
    ],
)
def test_unverified_extra_inconsistent_and_malformed_evidence_is_unknown(key, text):
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse(key, text)


@pytest.mark.parametrize(
    "command",
    [
        "core show codecs all",
        "core show codecs audio extra",
        "core show codec 1",
        "pjsip show version; quit",
        "module show",
        "core show channeltype PrivateDriver",
    ],
)
def test_grammar_not_raw_cli(command):
    with pytest.raises(catalog.Refused):
        catalog.resolve_request(command)


def test_single_media_group_default_off_and_old_maps_preserved():
    assert settings.defaults()["enabled"]["media_inventory"] is False
    for groups in [
        settings.LEGACY_GROUPS,
        settings.PREVIOUS_GROUPS,
        tuple(k for k in settings.GROUPS if k != "media_inventory"),
    ]:
        db = sqlite3.connect(":memory:")
        settings.create_tables(db)
        old = {k: True for k in groups}
        db.execute(
            "UPDATE pbx_catalog_settings SET document=?",
            (json.dumps({"enabled": old}),),
        )
        current = settings.read_in(db)["enabled"]
        assert current["media_inventory"] is False and all(current[k] for k in old)
    for key, _, _, _ in FORMS:
        assert catalog.GROUP_FOR[key] == (
            "version" if key == "pjsip_version" else "media_inventory"
        )


@pytest.mark.asyncio
async def test_real_mounted_api_and_assistant_share_persisted_switch(
    monkeypatch, tmp_path
):
    import auth
    from api.pbx_catalog import router
    from assistant.dispatcher import call_tool
    from services import accounts, account_audit

    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = accounts.AccountStore()
    account = store.create("operator", "synthetic-password", "admin")
    actor = Principal("user", account.id, account.username, account.capabilities, True)
    seen = []
    texts = {key: text for key, _, text, _ in FORMS}

    def run(command, arg=None, **kw):
        return texts[next(k for k, v in catalog.COMMANDS.items() if v is command)]

    async def helper(req, **kw):
        seen.append(req)
        return {"ok": True, "result": ops.dispatch(req)}

    monkeypatch.setattr(ctl, "run", run)
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_local", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_probe_identity", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(pbx_catalog.pbx_launcher, "run_helper", helper)
    assert (await pbx_catalog.read(PERSON, "codecs"))["reason"] == "disabled"
    settings.configure(
        {
            "enabled": {
                **settings.defaults()["enabled"],
                "media_inventory": True,
                "version": True,
            }
        },
        expected=1,
        actor=actor,
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx")
    app.dependency_overrides[get_principal] = lambda: PERSON
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        for key, command, _, data in FORMS:
            response = await client.post(
                "/api/pbx/catalog/read", json={"command": command}
            )
            assert response.status_code == 200 and response.json()["data"] == data
            result = await call_tool(PERSON, "pbx_curated_read", {"command": command})
            assert result["data"] == data
    assert len(seen) == 10


@pytest.mark.asyncio
async def test_human_grant_and_disabled_or_withdrawn_switch_before_results(monkeypatch):
    from assistant.dispatcher import call_tool, ToolError

    monkeypatch.setattr(
        pbx_catalog, "_observe", lambda *a, **kw: pytest.fail("no socket")
    )
    for kind, caps in [
        ("service", {"config.read"}),
        ("token", {"config.read"}),
        ("user", set()),
    ]:
        with pytest.raises(ToolError):
            await call_tool(
                Principal(kind, "x", "x", frozenset(caps), False),
                "pbx_curated_read",
                {"command": "core show codecs"},
            )
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: False)
    assert (await pbx_catalog.read(PERSON, "codecs"))["reason"] == "disabled"


def test_media_row_capacity_and_partial_observation_semantics():
    text = CODEC_HEADER + "\n".join(
        codec(number=i, name="entry", format="fmt" + str(i)) for i in range(1, 501)
    )
    assert catalog.parse("codecs", text)["observed_codecs"] == 500
    with pytest.raises(ctl.UnrecognisedOutput):
        catalog.parse("codecs", text + "\n" + codec(number=501, format="extra"))
    # No invented footer: complete-looking prefixes remain explicitly partial.
    one = catalog.parse("codecs", CODEC_HEADER + codec())
    assert one["observed_codecs"] == 1 and one["inventory_complete"] is False
    assert all(
        catalog.GROUP_FOR["codecs" + suffix] == "media_inventory"
        for suffix in ("", "_audio", "_video", "_image", "_text")
    )


@pytest.mark.asyncio
async def test_media_switch_revocation_during_read_hides_result(monkeypatch):
    flags = iter([True, False])
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: next(flags))

    async def observe(key):
        return {"coverage": "known", "observed_at": 1, "data": FORMS[0][3]}

    monkeypatch.setattr(pbx_catalog, "_observe", observe)
    assert (await pbx_catalog.read(PERSON, "codecs"))["reason"] == "disabled"
