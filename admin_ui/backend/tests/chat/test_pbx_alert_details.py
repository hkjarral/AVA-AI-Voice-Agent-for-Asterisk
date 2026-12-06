import json
import pytest
from services import chat_pbx_alert_details as details


def test_effective_routes_are_agent_scoped_and_only_enabled_tools(monkeypatch):
    cfg = {
        "tools": {
            "transfer": {
                "technology": "PJSIP",
                "destinations": {
                    "sales": {"type": "extension", "target": "100"},
                    "support": {"type": "extension", "target": "200"},
                },
            }
        }
    }
    rows = [
        {
            "slug": "sales",
            "tools_json": '["blind_transfer"]',
            "tool_configs_json": json.dumps(
                {
                    "transfer": {
                        "destination_policy": "selected",
                        "destination_keys": ["sales"],
                    }
                }
            ),
        },
        {
            "slug": "support",
            "tools_json": '["attended_transfer"]',
            "tool_configs_json": json.dumps(
                {
                    "transfer": {
                        "destination_policy": "selected",
                        "destination_keys": ["support"],
                    }
                }
            ),
        },
        {"slug": "disabled", "tools_json": "[]", "tool_configs_json": "{}"},
    ]
    monkeypatch.setattr(details.sources, "_config", lambda: cfg)
    monkeypatch.setattr(details, "roster", lambda: rows)
    assert details.routes("PJSIP/100") == ("sales",)
    assert details.routes("PJSIP/200") == ("support",)
    assert details.routes("SIP/100") == ()


def test_automatic_monitoring_uses_reachable_transfer_phones(monkeypatch):
    config = {"tools": {
        "transfer": {"technology": "PJSIP", "destinations": {
            "other": {"type": "extension", "target": "200"},
        }},
        "extensions": {"internal": {"100": {"device_state_id": "SIP/100", "transfer": True}}},
    }}
    rows = [{"slug": "desk", "tools_json": '["live_agent_transfer"]', "tool_configs_json": "{}"}]
    monkeypatch.setattr(details.sources, "_config", lambda: config)
    assert details.sources._extension_targets(rows) == {("SIP", "100")}


def test_routes_refuse_ambiguous_or_oversized_policy(monkeypatch):
    monkeypatch.setattr(details, "roster", lambda: None)
    assert details.routes("PJSIP/100") is None
    monkeypatch.setattr(details, "roster", lambda: [{}] * 501)
    assert details.routes("PJSIP/100") is None


def test_status_text_never_invents_missed_calls():
    for status in ("registered", "rejected", "unregistered", "stopped"):
        text = details.line_text(status)
        assert "does not establish whether calls were missed" in text
        assert "provider credentials" in text
    assert details.line_text("unknown") is None


from unittest.mock import AsyncMock
from .test_call_feed_settings import site, link
from .test_apply import signed
from .test_call_feed_actions import stage, payload


def episode(actor, kind, value):
    from services import (
        alerts,
        chat_alert_evaluator,
        chat_operator_notices as notices,
        chat_call_feed,
    )

    stamp = int(chat_call_feed.settings(actor).started_at) + 2
    with alerts._db() as db:
        chat_alert_evaluator._tables(db)
        key = db.execute(
            "SELECT value FROM chat_alert_meta WHERE name='private_key'"
        ).fetchone()[0]
        subject = details.sources.reference(
            key, "trunk" if kind == "phone_line_down" else "extension", value
        )
        alerts._episode(db, kind, subject, True, stamp)
        aid = db.execute(
            "SELECT id FROM alerts WHERE subject=?", (subject,)
        ).fetchone()[0]
        db.execute(
            "INSERT INTO chat_alert_transitions(alert_id,phase,at) VALUES(?,'opened',?)",
            (aid, stamp),
        )
    notices.stage(stamp + 5)
    with details.chat_links._store().transaction() as db:
        row = db.execute(
            "SELECT source_id,seq,anchor FROM chat_operator_notice_cursor WHERE link_id=? AND kind=?",
            (actor.link_id, kind),
        ).fetchone()
    # Advance cursor through the actual report claim/attempt in signed tests below.
    return stamp


def deliver(signer, response, kind):
    fields = {k: v for k, v in payload("").items() if k not in {"text", "want_receipt"}}
    return signer(
        "/internal/chat/message",
        {**fields, "kind": kind, "receipt": response["receipt"]},
    ).json()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "kind,value", [("phone_line_down", "a" * 24), ("extension_offline", "PJSIP/100")]
)
async def test_real_report_source_recipient_and_legacy_fallback(
    site, monkeypatch, kind, value
):
    from services import chat_subscriptions, chat_operator_notices as notices
    from .test_operator_alert_delivery import exchange

    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    monkeypatch.setattr(notices, "enabled", lambda db, k: True)
    stamp = episode(actor, kind, value)
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    monkeypatch.setattr(details, "_clock", lambda: stamp + 5)
    listing = await exchange("list")
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    result = await exchange("attempt", receipt=claim["receipt"])
    assert "Open AVA privately" in result["text"] and "/pbxdetails " in result["text"]
    token = result["text"].split("/pbxdetails ")[1].split(".")[0]
    assert details.current(actor, token)["alert_kind"] == kind
    other = link(admin, "telegram", "second")
    assert details.current(other, token) is None
    with details.chat_links._store().transaction() as db:
        db.execute(
            "UPDATE chat_operator_notice_cursor SET muted=1 WHERE link_id=?",
            (actor.link_id,),
        )
    assert details.current(actor, token) is None


def setup_proof(site, monkeypatch, kind):
    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    # Real signed receipt and current authority; source fixture kept independent of report path.
    proof = {
        "alert_kind": kind,
        "source_id": "fixture",
        "seq": 1,
        "anchor": "anchor",
        "phase": "opened",
    }
    token = details.reference(actor, proof)
    monkeypatch.setattr(details, "source", lambda *a: ("trunk:" + "a" * 64, b"x" * 32))
    monkeypatch.setattr(
        details,
        "current_in",
        lambda db, a, t: (
            proof
            if a.link_id == actor.link_id
            and t == token
            and details.notices.recipient(a)
            else None
        ),
    )
    return store, actor, proof, token


def test_signed_routing_disclosure_does_not_grant_caller_content(
    site, signed, monkeypatch
):
    from services import call_feed_actions as feed

    store, actor, proof, token = setup_proof(site, monkeypatch, "extension_offline")
    response = stage(signed, "/pbxdetails " + token).json()
    assert "can store agent routing identifiers" in response["text"]
    assert "caller identity" in response["text"]
    assert not details.disclosed(actor, token)
    assert deliver(signed, response, "check_delivery") == {"accepted": True}
    assert deliver(signed, response, "delivered") == {"accepted": True}
    assert details.disclosed(actor, token)
    assert not feed._disclosed(actor)
    evidence = AsyncMock(
        return_value=(
            "Current active agents: safe-sales. Configuration risk, not failed outcomes.",
            "a" * 64,
        )
    )
    monkeypatch.setattr(details, "evidence", evidence)
    private = stage(signed, "/pbxdetails " + token).json()
    assert "safe-sales" in private["text"]
    assert deliver(signed, private, "check_delivery") == {"accepted": True}
    assert evidence.await_count == 2
    with store.transaction() as db:
        dump = "\n".join(db.iterdump())
        assert "safe-sales" not in dump


def test_signed_delivery_refuses_changed_routes_and_link_revocation(
    site, signed, monkeypatch
):
    store, actor, proof, token = setup_proof(site, monkeypatch, "phone_line_down")
    result = AsyncMock(return_value=("Current registration state: rejected.", "a" * 64))
    monkeypatch.setattr(details, "evidence", result)
    offered = stage(signed, "/pbxdetails " + token).json()
    result.return_value = ("Current registration state: registered.", "b" * 64)
    assert deliver(signed, offered, "check_delivery") == {"accepted": False}
    assert details.chat_links.remove_link(actor.link_id, owner=actor.on_behalf_of.id)
    assert deliver(signed, offered, "check_delivery") == {"accepted": False}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status", ["rejected", "unregistered", "stopped", "registered"]
)
async def test_exact_registration_evidence_never_substitutes_other_line(
    site, monkeypatch, status
):
    from services import pbx_commands

    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    key = b"x" * 32
    proof = {"alert_kind": "phone_line_down"}
    identifier = "a" * 24
    monkeypatch.setattr(
        details,
        "source",
        lambda *a: (details.sources.reference(key, "trunk", identifier), key),
    )
    monkeypatch.setattr(
        details.chat_alert_settings,
        "read",
        lambda: {"enabled": {"phone_line_down": True}},
    )
    monkeypatch.setattr(pbx_commands, "registration_reads_enabled", lambda: True)

    def sample(rows, stamp=None):
        return pbx_commands.RegistrationObservation(
            observed_at=stamp or details._clock(), coverage="known", registrations=rows
        )

    monkeypatch.setattr(
        details,
        "cached_registrations",
        lambda now: sample(
            [
                {"registration_id": identifier, "status": status},
                {"registration_id": "b" * 24, "status": "registered"},
            ]
        ),
    )
    result = await details.evidence(actor, proof)
    assert "state: " + status in result[0] and identifier not in result[0]
    monkeypatch.setattr(details, "cached_registrations", lambda now: None)
    read = AsyncMock(
        return_value=sample([{"registration_id": "b" * 24, "status": "registered"}])
    )
    monkeypatch.setattr(pbx_commands, "read_registrations", read)
    assert await details.evidence(actor, proof) is None
    assert read.await_args.args == (actor.on_behalf_of,)
    read.return_value = sample(
        [{"registration_id": identifier, "status": "rejected"}], details._clock() - 76
    )
    assert await details.evidence(actor, proof) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "state,age,selected,expected",
    [
        ("offline", 0, True, True),
        ("online", 0, True, False),
        ("unknown", 0, True, False),
        ("offline", 6, True, False),
        ("offline", 0, False, False),
    ],
)
async def test_endpoint_evidence_requires_exact_selected_fresh_offline(
    site, monkeypatch, state, age, selected, expected
):
    from types import SimpleNamespace as Obj

    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    key = b"x" * 32
    monkeypatch.setattr(
        details,
        "source",
        lambda *a: (details.sources.reference(key, "extension", "PJSIP/100"), key),
    )
    monkeypatch.setattr(
        details.chat_alert_settings,
        "read",
        lambda: {
            "enabled": {"extension_offline": True},
            "selected_extensions": ["PJSIP/100"] if selected else ["PJSIP/200"],
        },
    )
    monkeypatch.setattr(details, "routes", lambda target, actor=None: ("sales",))
    sample = Obj(
        coverage=Obj(state="known"),
        observed_at=details._clock() - age,
        endpoints=[Obj(technology="PJSIP", resource="100", state=state)],
    )
    monkeypatch.setattr(
        details, "PBXStateClient", lambda: Obj(read=AsyncMock(return_value=sample))
    )
    result = await details.evidence(actor, {"alert_kind": "extension_offline"})
    assert bool(result) == expected
    if expected:
        assert (
            "sales" in result[0]
            and "not evidence that any transfer or call failed" in result[0]
        )


def test_live_agent_inventory_scope_override_and_disabled_transfer(monkeypatch):
    cfg = {
        "tools": {
            "transfer": {
                "technology": "PJSIP",
                "destinations": {"sales": {"type": "extension", "target": "100"}},
            },
            "extensions": {
                "internal": {"100": {"transfer": True}, "200": {"transfer": True}}
            },
        }
    }
    row = {
        "slug": "live-agent",
        "tools_json": '["live_agent_transfer"]',
        "tool_configs_json": json.dumps(
            {
                "transfer": {
                    "destination_policy": "selected",
                    "destination_keys": ["sales"],
                }
            }
        ),
    }
    monkeypatch.setattr(details.sources, "_config", lambda: cfg)
    monkeypatch.setattr(details, "roster", lambda: [row])
    assert details.routes("PJSIP/100") == ("live-agent",)
    assert details.routes("PJSIP/200") == ()
    cfg["tools"]["extensions"]["internal"]["100"]["dial_string"] = "Local/100@private"
    assert details.routes("PJSIP/100") is None
    cfg["tools"]["transfer"]["enabled"] = False
    assert details.routes("PJSIP/100") == ()


def test_operator_identifier_matches_secret_is_redacted(site, monkeypatch):
    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    cfg = {
        "api_key": "sales-secret",
        "tools": {
            "transfer": {
                "technology": "PJSIP",
                "destinations": {"sales": {"type": "extension", "target": "100"}},
            }
        },
    }
    monkeypatch.setattr(details.sources, "_config", lambda: cfg)
    monkeypatch.setattr(
        details,
        "roster",
        lambda: [
            {
                "slug": "sales-secret",
                "tools_json": '["blind_transfer"]',
                "tool_configs_json": "{}",
            }
        ],
    )
    assert "sales-secret" not in repr(details.routes("PJSIP/100", actor))


@pytest.mark.asyncio
async def test_new_core_accepts_absent_v1_or_v2_capabilities_and_rejects_others(site):
    from api.chat_gateway import Message
    from services.chat_subscriptions import Attempt
    from .native_bot_bridge import run_native_bot

    versions = [await run_native_bot({"mode": "buttons", "version": version}) for version in (1, 2)]
    for values in (None, *versions):
        supplied = {} if values is None else {"operator_buttons": values}
        assert Message.model_validate(
            {**payload("hello"), **supplied}
        ).operator_buttons == (values or [])
    with pytest.raises(ValueError):
        Message.model_validate(
            {**payload("hello"), "operator_buttons": ["arbitrary_action"]}
        )
    with pytest.raises(ValueError):
        Message.model_validate(
            {**payload("hello"), "operator_buttons": ["pbx_alert_details"] * 2}
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capabilities",
    [
        [],
        ["alert_switch", "alert_restart", "wait_details", "call_alert_details"],
        ["pbx_alert_details"],
    ],
)
async def test_signed_line_from_real_episode_and_report_to_current_native_reply(
    site, signed, monkeypatch, capabilities
):
    from services import (
        chat_subscriptions,
        chat_operator_notices as notices,
        pbx_commands,
        pbx_registration_monitor as monitor,
    )
    from .test_operator_alert_delivery import exchange

    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    monkeypatch.setattr(notices, "enabled", lambda db, k: True)
    stamp = episode(actor, "phone_line_down", "a" * 24)
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    monkeypatch.setattr(details, "_clock", lambda: stamp + 5)
    monkeypatch.setattr(
        details.chat_alert_settings,
        "read",
        lambda: {"enabled": {"phone_line_down": True}, "registration_reads": True},
    )
    holder = monitor.claim(stamp)
    sample = pbx_commands.RegistrationObservation(
        observed_at=stamp + 5,
        coverage="known",
        registrations=[{"registration_id": "a" * 24, "status": "rejected"}],
    )
    assert monitor.publish(holder, sample, stamp + 5)
    listing = await exchange("list")
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    result = await exchange(
        "attempt", receipt=claim["receipt"], operator_buttons=capabilities
    )
    if "pbx_alert_details" in capabilities:
        token = result["card"]["buttons"][0]["item_id"]
        assert result["card"]["buttons"][0]["label"] == "Line status and next steps"
    else:
        assert "card" not in result
        token = result["text"].split("/pbxdetails ")[1].split(".")[0]
    response = stage(signed, "/pbxdetails " + token).json()
    assert "Current registration state: rejected" in response["text"]
    assert "does not establish whether calls were missed" in response["text"]
    assert deliver(signed, response, "check_delivery") == {"accepted": True}
    assert deliver(signed, response, "delivered") == {"accepted": True}
    with store.transaction() as db:
        assert db.execute("SELECT count(*) FROM chat_action_intents").fetchone()[0] == 0
        db.execute(
            "UPDATE chat_operator_notice_cursor SET muted=1 WHERE link_id=?",
            (actor.link_id,),
        )
    assert details.UNAVAILABLE in stage(signed, "/pbxdetails " + token).json()["text"]


@pytest.mark.asyncio
async def test_no_reads_for_groups_or_missing_config_and_call_grants(site, monkeypatch):
    from dataclasses import replace

    _, admin, _ = site
    actor = link(admin, "telegram", "1234")
    monkeypatch.setattr(
        details, "source", lambda *args: pytest.fail("unauthorized evidence read")
    )
    for who in (
        replace(actor, audience="counts"),
        replace(actor, capabilities=actor.capabilities - {"config.read"}),
        replace(actor, capabilities=actor.capabilities - {"calls.read"}),
    ):
        assert await details.evidence(who, {"alert_kind": "phone_line_down"}) is None
        assert details.card(who, {}, "generic") is None


@pytest.mark.asyncio
async def test_native_route_offer_signed_disclosure_exact_saved_scope_and_delivery(
    site, signed, tmp_path, monkeypatch
):
    """One real episode/offer, saved agent/config, signed sharing and send check."""
    from types import SimpleNamespace as Obj
    from agents_store import AgentsStore
    from services import (
        chat_subscriptions,
        chat_operator_notices as notices,
        call_feed_actions,
    )
    from .test_operator_alert_delivery import exchange

    store, admin, _ = site
    actor = link(admin, "telegram", "1234")
    monkeypatch.setattr(notices, "enabled", lambda db, k: True)
    stamp = episode(actor, "extension_offline", "PJSIP/100")
    monkeypatch.setattr(chat_subscriptions, "_now", lambda: stamp + 5)
    monkeypatch.setattr(details, "_clock", lambda: stamp + 5)
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    agents = AgentsStore()
    for slug, target, active in [
        ("sales", "sales", 1),
        ("support", "support", 1),
        ("retired", "sales", 0),
    ]:
        agents._create(
            slug=slug,
            display_name=slug,
            prompt="Synthetic",
            tools_json='["blind_transfer"]',
            tool_configs_json=json.dumps(
                {
                    "transfer": {
                        "destination_policy": "selected",
                        "destination_keys": [target],
                    }
                }
            ),
            is_active=active,
        )
    agents.conn.commit()
    cfg = {
        "tools": {
            "transfer": {
                "technology": "PJSIP",
                "destinations": {
                    "sales": {"type": "extension", "target": "100"},
                    "support": {"type": "extension", "target": "200"},
                },
            }
        }
    }
    monkeypatch.setattr(details.sources, "_config", lambda: cfg)
    policy = {
        "enabled": {"extension_offline": True},
        "selected_extensions": ["PJSIP/100"],
    }
    monkeypatch.setattr(details.chat_alert_settings, "read", lambda: policy)
    sample = Obj(
        coverage=Obj(state="known"),
        observed_at=stamp + 5,
        endpoints=[Obj(technology="PJSIP", resource="100", state="offline")],
    )
    monkeypatch.setattr(
        details, "PBXStateClient", lambda: Obj(read=AsyncMock(return_value=sample))
    )
    listing = await exchange("list")
    assert len(listing["items"]) == 1
    claim = await exchange("claim", handle=listing["items"][0]["handle"])
    offered = await exchange(
        "attempt", receipt=claim["receipt"], operator_buttons=["pbx_alert_details"]
    )
    assert len(offered["card"]["buttons"]) == 1
    token = offered["card"]["buttons"][0]["item_id"]
    notice = stage(signed, "/pbxdetails " + token).json()
    assert (
        "can store agent routing identifiers" in notice["text"]
        and "sales" not in notice["text"]
    )
    for phase in ("check_delivery", "delivered"):
        assert deliver(signed, notice, phase) == {"accepted": True}
    assert not call_feed_actions._disclosed(actor)
    result = stage(signed, "/pbxdetails " + token).json()
    assert (
        "sales" in result["text"]
        and "support" not in result["text"]
        and "retired" not in result["text"]
    )
    assert "configuration risk" in result["text"] and "not evidence" in result["text"]
    for phase in ("check_delivery", "delivered"):
        assert deliver(signed, result, phase) == {"accepted": True}
    pending = stage(signed, "/pbxdetails " + token).json()
    agents.conn.execute(
        "UPDATE agents SET tool_configs_json=? WHERE slug='sales'",
        (
            json.dumps(
                {"transfer": {"destination_policy": "none", "destination_keys": []}}
            ),
        ),
    )
    agents.conn.commit()
    assert deliver(signed, pending, "check_delivery") == {"accepted": False}
    policy["selected_extensions"] = []
    assert details.UNAVAILABLE in stage(signed, "/pbxdetails " + token).json()["text"]
    agents.conn.close()
