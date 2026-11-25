"""Synthetic native20.20.1 layouts, actual stores and mounted human read paths."""

import json, sqlite3
from unittest.mock import AsyncMock
import httpx, pytest
from fastapi import FastAPI, Depends
from pbx_helper import catalog, ctl, ops
from services import pbx_catalog, pbx_catalog_settings as settings
from services.principal import Principal

HEADER = "Bridge-ID                            Name                                 Chans Type            Technology      Duration"
TH = "Name                 Type                 Priority Suspended"
TECH = [
    ("native_rtp", "Native", 90),
    ("simple_bridge", "1to1Mix", 50),
    ("holding_bridge", "Holding", 50),
    ("softmix", "MultiMix", 10),
]


def row(n=0):
    return (
        f"{n:08x}-0000-0000-0000-000000000000 "
        + f'{"private-fixture":<36} {1:5d} {"base":<15} {"holding_bridge":<15} 00:00:00'
    )


def listing(rows=None):
    return HEADER + ("\n" + "\n".join(rows) if rows else "")


def tech():
    return TH + "\n" + "\n".join(f"{n:<20} {t:<20} {p:8d} No" for n, t, p in TECH)


DATA = {
    "observed_bridges": 1,
    "observed_bridge_member_channels": 1,
    "inventory_complete": False,
}
TD = {
    "observed_bridge_technologies": 4,
    "observed_suspended_technologies": 0,
    "inventory_complete": False,
}


@pytest.mark.parametrize(
    "key,command,text,data",
    [
        ("bridges", "bridge show all", listing([row()]), DATA),
        ("bridge_technologies", "bridge technology show", tech(), TD),
        (
            "bridges",
            "bridge show all",
            HEADER,
            {**DATA, "observed_bridges": 0, "observed_bridge_member_channels": 0},
        ),
    ],
)
def test_closed_helper_typed_counts(key, command, text, data, monkeypatch):
    assert catalog.resolve_request(command) == (key, None)
    assert catalog.parse(key, text) == data == pbx_catalog.validate(key, data)
    seen = []

    def run(c, arg=None, **kw):
        seen.append((c, arg, kw))
        return text + "\n\n"

    monkeypatch.setattr(ctl, "run", run)
    assert ops.dispatch({"op": "catalog_read", "check": key}) == data
    assert seen == [
        (catalog.COMMANDS[key], None, {"timeout_s": 3, "require_socket_identity": True})
    ]
    assert "private" not in json.dumps(data)


@pytest.mark.parametrize(
    "text",
    [
        listing([row(), row()]),
        listing([row().replace("    1", "    2")]),
        listing([row().replace("base", "mixing")]),
        listing([row().replace("00:00:00", "00:60:00")]),
        listing([row().replace("holding_bridge", "softmix")]),
        listing([row() + " extra"]),
        HEADER + "\n\n\n",
        HEADER + "\ninvalid",
        "x" * 131073,
        listing([row().replace("private-fixture", "private\x1b-fixture")]),
    ],
)
def test_unknown_unproved_shapes(text):
    with pytest.raises(ValueError):
        catalog.parse("bridges", text)


@pytest.mark.parametrize(
    "text",
    [
        tech().replace(" No", " Yes", 1),
        tech() + "\nextra",
        tech().replace("Native", "Unknown"),
        TH,
    ],
)
def test_unknown_technology_shapes(text):
    with pytest.raises(ValueError):
        catalog.parse("bridge_technologies", text)


@pytest.mark.parametrize(
    "previous", [settings.WORKLOAD_GROUPS, settings.APPLICATION_GROUPS]
)
def test_bounds_and_full_prior_policy(previous):
    assert settings.defaults()["enabled"]["bridge_inventory"] is False
    prev = previous
    flags = {k: i % 2 == 0 for i, k in enumerate(prev)}
    db = sqlite3.connect(":memory:")
    settings.create_tables(db)
    db.execute(
        "UPDATE pbx_catalog_settings SET document=?", (json.dumps({"enabled": flags}),)
    )
    assert settings.read_in(db)["enabled"] == {
        **settings.defaults()["enabled"],
        **flags,
    }
    assert (
        catalog.parse("bridges", listing([row(i) for i in range(500)]))[
            "observed_bridges"
        ]
        == 500
    )
    with pytest.raises(ValueError):
        catalog.parse("bridges", listing([row(i) for i in range(501)]))
    for key, data in [
        ("bridges", {**DATA, "inventory_complete": True}),
        ("bridges", {**DATA, "observed_bridges": True}),
        ("bridge_technologies", {**TD, "observed_suspended_technologies": 1}),
    ]:
        with pytest.raises(ValueError):
            pbx_catalog.validate(key, data)


@pytest.fixture
def site(tmp_path, monkeypatch):
    import auth
    from services.accounts import AccountStore
    from services import account_audit

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setattr(account_audit, "deliver_after_write", lambda _: None)
    store = AccountStore()
    a = store.create("operator", "synthetic-password", "admin")
    p = Principal("user", a.id, a.username, a.capabilities, True)
    monkeypatch.setattr(pbx_catalog, "_pending", None)
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_local", AsyncMock(return_value=True)
    )
    monkeypatch.setattr(
        pbx_catalog.pbx_commands, "_probe_identity", AsyncMock(return_value=object())
    )
    monkeypatch.setattr(
        ctl,
        "run",
        lambda c, *args, **kw: (
            tech() if c.value == "bridge technology show" else listing([row()])
        ),
    )

    async def helper(req, **kw):
        return {"ok": True, "result": ops.dispatch(req)}

    monkeypatch.setattr(pbx_catalog.pbx_launcher, "run_helper", helper)
    return store, a, p


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["disable", "password"])
async def test_real_api_assistant_and_disclosure_recheck(site, monkeypatch, change):
    import auth
    from api.pbx_catalog import router
    from assistant.dispatcher import call_tool, ToolError
    from services.route_policy import enforce

    store, a, p = site
    assert (await pbx_catalog.read(p, "bridges"))["reason"] == "disabled"
    settings.configure(
        {"enabled": {**settings.defaults()["enabled"], "bridge_inventory": True}},
        expected=1,
        actor=p,
    )
    token = auth.create_access_token(
        {"sub": "u:" + a.id, "tv": a.token_version, "ag": a.session_generation}
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/pbx", dependencies=[Depends(enforce)])
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://local"
    ) as client:
        r = await client.post(
            "/api/pbx/catalog/read",
            json={"command": "bridge show all"},
            headers={"Authorization": "Bearer " + token},
        )
        assert r.status_code == 200 and r.json()["data"] == DATA
    assert (
        await call_tool(p, "pbx_curated_read", {"command": "bridge technology show"})
    )["data"] == TD
    for person in [
        Principal("service", a.id, a.username, a.capabilities, True),
        Principal("user", a.id, a.username, frozenset({"config.read"}), False),
    ]:
        with pytest.raises(ToolError):
            await call_tool(person, "pbx_curated_read", {"command": "bridge show all"})
    original = pbx_catalog._observe

    async def disable(*args, **kw):
        result = await original(*args, **kw)
        if change == "disable":
            store.set_disabled(a.id, True)
        else:
            store.set_password(a.id, "replacement-password")
        return result

    monkeypatch.setattr(pbx_catalog, "_observe", disable)
    with pytest.raises(ToolError):
        await call_tool(p, "pbx_curated_read", {"command": "bridge show all"})


@pytest.mark.asyncio
async def test_counts_group_and_unlinked_service_never_execute_bridge_read(
    site, monkeypatch
):
    from services import chat_authority
    from services.chat_authority import ChatPrincipal
    from assistant.dispatcher import call_tool, ToolError

    _, _, person = site
    monkeypatch.setattr(chat_authority, "current", lambda _: True)
    forbidden = AsyncMock(side_effect=AssertionError("must not read"))
    monkeypatch.setattr(pbx_catalog, "read", forbidden)
    actor = ChatPrincipal(
        "service",
        "gateway",
        "gateway",
        person.capabilities,
        False,
        person,
        audience="counts",
    )
    for command in ("bridge show all", "bridge technology show"):
        with pytest.raises(ToolError):
            await call_tool(actor, "pbx_curated_read", {"command": command})
    forbidden.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("rotate", [False, True])
async def test_exact_recovery_alias_and_current_password_recheck(
    site, monkeypatch, rotate
):
    import auth
    from fastapi import HTTPException
    from services.accounts import recovery_account

    users = {
        name: {
            "username": name,
            "hashed_password": auth.get_password_hash("synthetic-recovery"),
        }
        for name in ("admin", "other-admin")
    }
    auth.save_users(users)
    account = recovery_account("other-admin")
    person = Principal("user", account.id, account.username, account.capabilities, True)
    monkeypatch.setattr(pbx_catalog, "enabled", lambda key: True)

    async def observe(key):
        if rotate:
            users["other-admin"]["hashed_password"] = auth.get_password_hash(
                "replacement-recovery"
            )
            auth.save_users(users)
        return {"coverage": "known", "data": DATA, "observed_at": 1, "reason": None}

    monkeypatch.setattr(pbx_catalog, "_observe", observe)
    if rotate:
        with pytest.raises(HTTPException):
            await pbx_catalog.read(person, "bridges")
    else:
        assert (await pbx_catalog.read(person, "bridges"))["data"] == DATA
