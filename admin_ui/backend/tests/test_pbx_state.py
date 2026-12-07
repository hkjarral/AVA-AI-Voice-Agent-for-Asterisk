"""Offline signed-client boundary tests; HTTPX MockTransport prevents real I/O."""

import copy
import importlib.util
import json
from pathlib import Path
import sys

import httpx
import pytest

spec = importlib.util.spec_from_file_location(
    "staged_pbx_state", Path(__file__).parents[1] / "services/pbx_state.py"
)
state = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = state
spec.loader.exec_module(state)


def payload():
    return {
        "schema_version": 1,
        "observed_at": 1000,
        "coverage": {"state": "known", "age_seconds": 2},
        "live_channels": 2,
        "queued_callers": 1,
        "endpoints": [
            {
                "technology": "PJSIP",
                "resource": "desk",
                "state": "offline",
                "since_seconds": 10,
            }
        ],
        "queues": [
            {
                "channel_id": "queue-leg",
                "queue": "support",
                "state": "known",
                "wait_seconds": 5,
            }
        ],
        "trunk_registration": "unknown",
    }


@pytest.fixture
def site(monkeypatch):
    clock = [1000.0]
    calls = []
    signed = []
    options = []
    reply = {"status": 200, "body": payload(), "headers": {}}
    real_client = httpx.AsyncClient

    def sign(method, target, data):
        signed.append((method, target, data))
        return b"", {"X-AVA-Signature": "synthetic-only"}

    async def transport(request):
        calls.append(request)
        if "error" in reply:
            raise reply["error"]
        return httpx.Response(
            reply["status"],
            headers=reply["headers"],
            stream=httpx.ByteStream(
                reply.get("raw", json.dumps(reply["body"]).encode())
            ),
        )

    def client(**kwargs):
        options.append(kwargs)
        return real_client(**kwargs, transport=httpx.MockTransport(transport))

    monkeypatch.setattr(
        state,
        "model_loopback_targets",
        lambda path: ["http://127.0.0.1:15000" + path, "http://127.0.0.1:16000" + path],
    )
    monkeypatch.setattr(state, "signed_json_request", sign)
    monkeypatch.setattr(state.httpx, "AsyncClient", client)
    return (
        state.PBXStateClient(clock=lambda: clock[0]),
        clock,
        calls,
        signed,
        options,
        reply,
    )


@pytest.mark.asyncio
async def test_typed_signed_read_fixed_path_and_no_retry(site):
    client, _, calls, signed, options, _ = site
    result = (await client.read()).model_dump()
    assert signed == [("GET", "http://127.0.0.1:15000/pbx/state", None)]
    assert len(calls) == 1 and calls[0].content == b""
    assert calls[0].headers["X-AVA-Signature"] == "synthetic-only"
    assert calls[0].headers["accept-encoding"] == "identity"
    assert options[0]["trust_env"] is False and options[0]["follow_redirects"] is False
    assert result["coverage"] == {"state": "known", "since": 998}
    assert result["endpoints"][0]["since"] == 990
    assert result["queues"][0]["wait_seconds"] == 5


@pytest.mark.asyncio
async def test_unavailable_since_first_local_detection_stable_then_recovers(site):
    client, clock, calls, _, _, reply = site
    reply["status"] = 503
    assert (await client.read()).coverage.since == 1000
    clock[0] = 1005
    result = await client.read()
    assert result.coverage.state == "unknown" and result.coverage.since == 1000
    assert (
        result.live_channels is None and result.endpoints == [] and result.queues == []
    )
    reply["status"] = 200
    assert (await client.read()).coverage.state == "known"
    clock[0] = 1006
    reply["status"] = 503
    assert (await client.read()).coverage.since == 1006
    assert len(calls) == 4


@pytest.mark.asyncio
async def test_valid_engine_unknown_since_is_preserved(site):
    client, _, _, _, _, reply = site
    reply["body"].update(live_channels=None, queued_callers=None)
    reply["body"]["coverage"] = {"state": "unknown", "age_seconds": 50}
    reply["body"]["endpoints"][0].update(state="unknown", since_seconds=50)
    reply["body"]["queues"][0].update(state="unknown", wait_seconds=None)
    result = await client.read()
    assert result.coverage.since == 950 and result.coverage.state == "unknown"
    assert result.endpoints[0].state == "unknown" and result.endpoints[0].since == 950


@pytest.mark.asyncio
async def test_unknown_with_no_onset_uses_detection_time_not_invented_boot(site):
    client, _, _, _, _, reply = site
    reply["body"].update(
        coverage={"state": "unknown", "age_seconds": None},
        live_channels=None,
        queued_callers=None,
        endpoints=[],
        queues=[],
    )
    assert (await client.read()).coverage.since == 1000


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [301, 401, 403, 404, 409, 500])
async def test_http_failure_returns_no_raw_response_or_cached_health(site, status):
    client, _, calls, _, _, reply = site
    reply.update(status=status, raw=b"private-number private-password")
    result = await client.read()
    assert result.coverage.state == "unknown" and result.observed_at is None
    assert "private" not in repr(result) and len(calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": 2},
        {"observed_at": 984},
        {"observed_at": 1006},
        {"observed_at": float("nan")},
        {"live_channels": True},
        {"live_channels": 501},
        {"queued_callers": 2},
        {"trunk_registration": "registered"},
        {
            "endpoints": [
                {
                    "technology": "PJSIP",
                    "resource": "desk",
                    "state": "Registered",
                    "since_seconds": 1,
                }
            ]
        },
        {
            "endpoints": [
                {
                    "technology": "PJSIP",
                    "resource": "desk\nsecret",
                    "state": "online",
                    "since_seconds": 1,
                }
            ]
        },
        {
            "queues": [
                {
                    "channel_id": "x",
                    "queue": "support",
                    "state": "known",
                    "wait_seconds": -1,
                }
            ]
        },
        {"coverage": {"state": "known", "age_seconds": None}},
        {"coverage": {"state": "known", "age_seconds": 1001}},
    ],
)
async def test_invalid_or_stale_payload_fails_closed(site, change):
    client, _, _, _, _, reply = site
    reply["body"].update(change)
    result = await client.read()
    assert result.coverage.state == "unknown" and result.coverage.since == 1000
    assert result.endpoints == [] and result.queues == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw,headers",
    [
        (b"not JSON", {}),
        (b"[]", {}),
        (b"x" * (1024 * 1024 + 1), {}),
        (b"{}", {"Content-Encoding": "gzip"}),
    ],
)
async def test_bounded_identity_response_only(site, raw, headers):
    client, _, _, _, _, reply = site
    reply.update(raw=raw, headers=headers)
    assert (await client.read()).coverage.state == "unknown"


@pytest.mark.asyncio
async def test_500_endpoints_accepted_501_refused_and_duplicates_refused(site):
    client, _, _, _, _, reply = site
    template = reply["body"]["endpoints"][0]
    reply["body"]["endpoints"] = [{**template, "resource": str(n)} for n in range(500)]
    assert len((await client.read()).endpoints) == 500
    reply["body"]["endpoints"].append({**template, "resource": "extra"})
    assert (await client.read()).coverage.state == "unknown"
    reply["body"]["endpoints"] = [template, copy.deepcopy(template)]
    assert (await client.read()).coverage.state == "unknown"


@pytest.mark.asyncio
async def test_private_extra_fields_are_discarded_and_not_retained(site):
    client, _, _, _, _, reply = site
    reply["body"]["caller"] = "private-number"
    reply["body"]["endpoints"][0]["password"] = "private-password"
    reply["body"]["queues"][0]["event"] = {"prompt": "private-prompt"}
    result = await client.read()
    assert "private" not in repr(result) + repr(vars(client))


@pytest.mark.asyncio
async def test_pairing_failure_and_no_target_do_not_open_transport(site, monkeypatch):
    client, _, calls, _, _, _ = site
    monkeypatch.setattr(state, "model_loopback_targets", lambda path: [])
    assert (await client.read()).coverage.state == "unknown"
    assert calls == []


@pytest.mark.asyncio
async def test_http_timeout_no_second_address_attempt(site):
    client, _, calls, _, _, reply = site
    reply["error"] = httpx.ReadTimeout("private-host")
    assert (await client.read()).coverage.state == "unknown"
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_delivery_age_and_snapshot_age_together_cannot_assert_known(site):
    client, _, _, _, _, reply = site
    reply["body"].update(
        observed_at=986, coverage={"state": "known", "age_seconds": 59}
    )
    assert (await client.read()).coverage.state == "unknown"


@pytest.mark.asyncio
async def test_actual_pairing_signer_fixed_get_request(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from services import engine_pairing as pairing
    from src.core.admin_request_auth import signature_input

    private = tmp_path / "private"
    trust = tmp_path / "trust"
    private.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert pairing.ensure_pairing() == "paired"
    key = Ed25519PublicKey.from_public_bytes((trust / "admin.pub").read_bytes())
    real_client = httpx.AsyncClient
    calls = []

    async def handler(request):
        calls.append(request)
        assert request.method == "GET" and request.url.path == "/pbx/state"
        key.verify(
            bytes.fromhex(request.headers["X-AVA-Signature"]),
            signature_input(
                "GET",
                "/pbx/state",
                request.content,
                request.headers["X-AVA-Timestamp"],
                request.headers["X-AVA-Nonce"],
            ),
        )
        return httpx.Response(
            200, stream=httpx.ByteStream(json.dumps(payload()).encode())
        )

    monkeypatch.setattr(
        state, "model_loopback_targets", lambda path: ["http://127.0.0.1:15000" + path]
    )
    monkeypatch.setattr(
        state.httpx,
        "AsyncClient",
        lambda **kwargs: real_client(**kwargs, transport=httpx.MockTransport(handler)),
    )
    assert (
        await state.PBXStateClient(clock=lambda: 1000).read()
    ).coverage.state == "known"
    assert len(calls) == 1
    with pytest.raises(pairing.PairingUnavailable):
        pairing.signed_json_request(
            "GET", "http://127.0.0.1:15000/pbx/state/private", None
        )
    with pytest.raises(pairing.PairingUnavailable):
        pairing.signed_json_request("GET", "http://external.invalid/pbx/state", None)

@pytest.mark.asyncio
@pytest.mark.parametrize('reason,seconds',[('ringing',60.),('awaiting_acceptance',60.),('awaiting_handoff',60.),('destination_busy',None),('destination_offline',None),('no_destination_configured',None),('ended',None)])
async def test_safe_waiter_projection_has_no_private_mapping(site,reason,seconds):
    client,_,_,_,_,reply=site
    reply['body']['waiters']=[{'subject':'wait:'+'a'*64,'state':'known','reason':reason,'wait_seconds':seconds,'caller_name':'PRIVATE','caller_number':'+15551234567'}]
    result=await client.read()
    assert result.coverage.state=='known' and result.waiters[0].reason==reason
    assert 'PRIVATE' not in result.model_dump_json() and '15551234567' not in result.model_dump_json()

@pytest.mark.asyncio
@pytest.mark.parametrize('patch',[
    {'subject':'private-channel-15551234567'}, {'state':'unknown'},
    {'reason':'all_people_unavailable'}, {'wait_seconds':None}, {'wait_seconds':-1.},
])
async def test_invalid_or_ambiguous_waiter_fails_closed(site,patch):
    client,_,_,_,_,reply=site
    reply['body']['waiters']=[{'subject':'wait:'+'a'*64,'state':'known','reason':'ringing','wait_seconds':60.,**patch}]
    result=await client.read()
    assert result.coverage.state=='unknown' and result.waiters==[]

@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [-5.0, 0.05, 5.0])
async def test_bounded_future_clock_uses_local_receive_anchor_without_gaining_duration(
    site, offset
):
    client, clock, _, _, _, reply = site
    reply["body"]["observed_at"] = clock[0] + offset
    result = await client.read()
    anchor = min(clock[0], clock[0] + offset)
    assert result.coverage.state == "known"
    assert result.observed_at == anchor
    assert result.coverage.since == anchor - 2
    assert result.endpoints[0].since == anchor - 10
    assert result.queues[0].wait_seconds == 5


@pytest.mark.asyncio
async def test_future_normalization_does_not_hide_out_of_order_or_old_snapshot(site):
    client, clock, _, _, _, reply = site
    reply["body"]["observed_at"] = 1005.0
    assert (await client.read()).coverage.state == "known"
    clock[0] = 1001.0
    reply["body"]["observed_at"] = 1004.0
    assert (await client.read()).coverage.state == "unknown"
    reply["body"]["observed_at"] = 1006.0
    assert (await client.read()).coverage.state == "known"
    clock[0] = 1022.0
    assert (await client.read()).coverage.state == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("offset", [-15.001, 5.001])
async def test_clock_outside_existing_signed_bounds_remains_unknown(site, offset):
    client, clock, _, _, _, reply = site
    reply["body"]["observed_at"] = clock[0] + offset
    assert (await client.read()).coverage.state == "unknown"


@pytest.mark.asyncio
async def test_repeated_future_sample_keeps_first_local_anchor(site):
    client, clock, _, _, _, reply = site
    reply["body"]["observed_at"] = 1005.0
    first = await client.read()
    clock[0] = 1003.0
    again = await client.read()
    assert again.observed_at == first.observed_at == 1000.0
    assert again.endpoints[0].since == first.endpoints[0].since
    clock[0] = 1020.0
    assert (await client.read()).coverage.state == "unknown"
