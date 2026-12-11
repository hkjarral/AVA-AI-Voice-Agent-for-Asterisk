"""Actual ARI HTTP envelope controls for outbound variable reconciliation."""
import asyncio
from contextlib import asynccontextmanager
import json
from types import SimpleNamespace

import pytest

from src.ari_client import ARIClient, ARICommandResponse
from src.engine import Engine
from tests.test_outbound_safety_net import _make_engine


class Response:
    def __init__(self, status, payload, json_error=None):
        self.status, self.payload, self.json_error = status, payload, json_error

    async def json(self):
        if self.json_error is not None:
            raise self.json_error
        return self.payload

    async def text(self):
        return json.dumps(self.payload)


def http_client(response, post=None):
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"

    @asynccontextmanager
    async def request(method, *_args, **_kwargs):
        yield post if method == "POST" and post is not None else response

    client.http_session = SimpleNamespace(request=request)
    return client


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "payload", "expected"), [
    (200, {"status": 404, "reason": "Channel not found"}, ("indeterminate", "")),
    (200, {"status": 404, "message": "Channel not found"}, ("indeterminate", "")),
    (200, {"status": 404, "reason": "Channel not found", "value": "fixture"}, ("present", "fixture")),
    (404, {"message": "Channel not found"}, ("channel_missing", "")),
    (404, {"message": "Provided variable was not found"}, ("missing_var", "")),
    (404, {"message": "proxy route missing"}, ("indeterminate", "")),
    (200, {"value": "fixture"}, ("present", "fixture")),
    (200, {"value": ""}, ("present", "")),
    (200, {"value": None}, ("indeterminate", "")),
    (200, {"value": 1}, ("indeterminate", "")),
    (200, {"value": True}, ("indeterminate", "")),
    (200, {"value": []}, ("indeterminate", "")),
    (200, ["fixture"], ("indeterminate", "")),
    (204, None, ("indeterminate", "")),
    (500, {"value": "fixture"}, ("indeterminate", "")),
])
async def test_readback_http_status_is_separate_from_payload_fields(status, payload, expected):
    client = http_client(Response(status, payload))
    receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
    assert isinstance(receipt, ARICommandResponse)
    assert receipt.http_status == status
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_LEAD_NAME") == expected


@pytest.mark.asyncio
async def test_get_envelope_preserves_legacy_decoded_response_shape():
    payload = {"status": 404, "reason": "Channel not found"}
    client = http_client(Response(200, payload))
    assert await client.send_command("GET", "channels/channel-1/variable") is payload
    receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
    assert receipt.http_status == 200 and receipt.payload is payload
    assert receipt.reason == ""


@pytest.mark.asyncio
async def test_malformed_json_read_is_indeterminate_without_losing_http_status():
    client = http_client(Response(200, None, json.JSONDecodeError("bad", "x", 0)))
    receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
    assert receipt.http_status == 200 and receipt.payload is None
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_LEAD_NAME") == ("indeterminate", "")


@pytest.mark.asyncio
@pytest.mark.parametrize("required", [False, True])
@pytest.mark.parametrize("get_status", [200, 404])
async def test_post404_proof_uses_get_http_status_and_preserves_required_rejection(required, get_status):
    engine = _make_engine()
    target = "AAVA_OUTBOUND" if required else "AAVA_LEAD_NAME"
    payload = {"status": 404, "reason": "Channel not found"}
    client = http_client(Response(get_status, payload), Response(404, {"message": "proxy POST route missing"}))
    original_write = engine.ari_client.set_channel_var_result

    async def write(channel, variable, value):
        if variable == target:
            return await client.set_channel_var_result(channel, variable, value)
        return await original_write(channel, variable, value)

    engine.ari_client.set_channel_var_result = write
    original_read = engine.ari_client.get_channel_var_response

    async def read(channel, variable):
        if variable == target:
            return await client.get_channel_var_response(channel, variable)
        return await original_read(channel, variable)

    engine.ari_client.get_channel_var_response = read
    await engine._handle_outbound_answered("channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"])
    rejects = required or get_status == 404
    assert engine.ari_client.continue_in_dialplan.await_count == int(not rejects)
    assert engine.ari_client.hangup_channel.await_count == int(rejects)


@pytest.mark.asyncio
async def test_get_receipt_cancellation_propagates_through_bounded_readback():
    client = http_client(Response(200, None, asyncio.CancelledError()), Response(404, {"message": "proxy POST route missing"}))
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    with pytest.raises(asyncio.CancelledError):
        await engine._apply_outbound_safety_net_var("channel-1", "AAVA_LEAD_NAME", "fixture", required=False)


@pytest.mark.asyncio
@pytest.mark.parametrize("required", [False, True])
async def test_retry404_proof_does_not_accept_payload_status_as_http_metadata(required):
    steps = iter([
        ("POST", Response(500, {"message": "first write uncertain"})),
        ("GET", Response(404, {"message": "Provided variable was not found"})),
        ("POST", Response(404, {"message": "proxy POST route missing"})),
        ("GET", Response(200, {"status": 404, "reason": "Channel not found"})),
    ])
    observed = []
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    @asynccontextmanager
    async def request(method, url, **options):
        _, response = next(steps)
        observed.append((method, url, options))
        yield response
    client.http_session = SimpleNamespace(request=request)
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    assert await engine._apply_outbound_safety_net_var(
        "channel-1", "AAVA_LEAD_NAME", "fixture", required=required
    ) == "rejected"
    url = "http://asterisk.invalid/ari/channels/channel-1/variable"
    post_options = {"json": {"variable": "AAVA_LEAD_NAME", "value": "fixture"},
                    "params": None, "allow_redirects": False}
    get_options = {"json": None, "params": {"variable": "AAVA_LEAD_NAME"},
                   "allow_redirects": False}
    # Check outside the fixture: a caught request exception cannot hide a
    # wrong channel, variable or write value in either reconciliation round.
    assert observed == [
        ("POST", url, post_options), ("GET", url, get_options),
        ("POST", url, post_options), ("GET", url, get_options),
    ]


@pytest.mark.asyncio
async def test_no_content_get_receipt_does_not_attempt_json_decoding():
    client = http_client(Response(204, None, AssertionError("empty response was decoded")))
    receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
    assert receipt.http_status == 204 and receipt.payload is None


@pytest.mark.asyncio
async def test_receipt_read_preserves_retired_owner_after_await():
    from unittest.mock import AsyncMock
    client = http_client(Response(200, {"value": "fixture"}), Response(404, {"message": "proxy POST route missing"}))
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    retired = AsyncMock(side_effect=[False, True])
    assert await engine._apply_outbound_safety_net_var(
        "channel-1", "AAVA_LEAD_NAME", "fixture", required=False,
        owner_retired=retired,
    ) == "retired"
    assert retired.await_count == 2


# These controls inspect synthetic ARI/Engine logs and outcomes, not SQLite rows.
def capture_ari_logs(monkeypatch):
    import traceback
    import src.ari_client as module
    import src.engine as engine_module
    from src.logging_config import sanitize_secrets
    records = []
    def capture(event, **fields):
        if fields.get("exc_info"):
            fields["exception"] = traceback.format_exc()
        records.append(sanitize_secrets(None, "error", {"event": event, **fields}))
    logger = SimpleNamespace(error=capture, warning=capture, info=capture, debug=capture)
    monkeypatch.setattr(module, "logger", logger)
    monkeypatch.setattr(engine_module, "logger", logger)
    return records


@pytest.mark.asyncio
async def test_actual_retry_logs_do_not_echo_synthetic_name(monkeypatch):
    from tests.test_outbound_safety_net import _make_meta
    secret = "Riverton Canary Name"
    records = capture_ari_logs(monkeypatch)
    engine = _make_engine(meta=_make_meta(lead_name=secret))
    values, target_requests = {}, []
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    @asynccontextmanager
    async def request(method, url, **options):
        variable = (options.get("json") or options.get("params") or {}).get("variable")
        if variable == "AAVA_LEAD_NAME":
            target_requests.append(method)
            if method == "GET":
                response = Response(404, {"message": "Provided variable was not found", "echo": secret})
            elif target_requests == ["POST"]:
                response = Response(500, {"message": "temporary write failure"})
            else:
                response = Response(400, {"message": "invalid " + secret})
        elif method == "POST":
            values[variable] = options["json"]["value"]
            response = Response(204, None)
        else:
            response = Response(200, {"value": values.get(variable, "")})
        yield response
    client.http_session = SimpleNamespace(request=request)
    engine.ari_client.set_channel_var = client.set_channel_var
    engine.ari_client.set_channel_var_result = client.set_channel_var_result
    engine.ari_client.get_channel_var_response = client.get_channel_var_response
    await engine._handle_outbound_answered("channel-1", {"id": "channel-1"}, ["outbound", "attempt-1"])
    assert target_requests == ["POST", "GET", "POST"]
    assert secret not in json.dumps(records, default=str)
    assert {400, 404, 500} <= {r.get("status") for r in records if "status" in r}
    engine.ari_client.continue_in_dialplan.assert_awaited_once()
    engine.ari_client.hangup_channel.assert_not_awaited()
    engine.outbound_store.finish_attempt.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "message", "expected"), [
    (404, "Channel not found", "channel_missing"),
    (404, "Provided variable was not found", "missing_var"),
    (404, "proxy route missing", "indeterminate"),
    (500, "upstream read failure", "indeterminate"),
])
async def test_envelope_read_logs_omit_body_but_preserve_classification(monkeypatch, status, message, expected):
    secret = "Riverton Canary Name"
    records = capture_ari_logs(monkeypatch)
    client = http_client(Response(status, {"message": message, "echo": secret}))
    receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
    assert receipt.http_status == status and secret in receipt.reason
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_LEAD_NAME") == (expected, "")
    assert secret not in json.dumps(records, default=str)
    assert any(record.get("status") == status for record in records)


@pytest.mark.asyncio
async def test_envelope_redirect_never_decodes_body_and_legacy_shape_stays(monkeypatch):
    from unittest.mock import AsyncMock
    response = Response(302, None)
    response.text = AsyncMock(return_value="synthetic redirect body")
    client = http_client(response)
    receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
    assert receipt.http_status == 302 and receipt.reason == "" and receipt.payload is None
    response.text.assert_not_awaited()
    assert await client.send_command("GET", "channels/channel-1/variable") == {"status": 302, "reason": "synthetic redirect body"}
    response.text.assert_awaited_once()


@pytest.mark.asyncio
async def test_envelope_client_error_logs_omit_exception_details(monkeypatch):
    import aiohttp
    secret = "Riverton Canary Name"
    records = capture_ari_logs(monkeypatch)
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    @asynccontextmanager
    async def request(*args, **kwargs):
        raise aiohttp.ClientError(secret)
        yield
    client.http_session = SimpleNamespace(request=request)
    receipt = await client.get_channel_var_response("channel-1", "AAVA_LEAD_NAME")
    assert receipt.http_status is None
    assert secret not in json.dumps(records, default=str)
    assert records and all(not r.get("exc_info") for r in records)


@pytest.mark.asyncio
async def test_classified_write_exception_logs_omit_submitted_name(monkeypatch):
    secret = "Riverton Canary Name"
    records = capture_ari_logs(monkeypatch)
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    @asynccontextmanager
    async def request(*args, **kwargs):
        raise asyncio.TimeoutError(secret)
        yield
    client.http_session = SimpleNamespace(request=request)
    assert await client.set_channel_var_result("channel-1", "AAVA_LEAD_NAME", secret) == (None, None)
    assert secret not in json.dumps(records, default=str)
    assert records and all(not r.get("exc_info") for r in records)


@pytest.mark.asyncio
async def test_envelope_native_timeout_has_no_body_traceback_and_legacy_reraises(monkeypatch):
    secret = "Riverton Canary Name"
    records = capture_ari_logs(monkeypatch)
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    @asynccontextmanager
    async def request(*args, **kwargs):
        raise asyncio.TimeoutError(secret)
        yield
    client.http_session = SimpleNamespace(request=request)
    engine = Engine.__new__(Engine)
    engine.ari_client = client
    assert await engine._read_outbound_channel_var_state("channel-1", "AAVA_LEAD_NAME") == ("indeterminate", "")
    assert secret not in json.dumps(records, default=str)
    assert records and all(not r.get("exc_info") for r in records)
    with pytest.raises(asyncio.TimeoutError):
        await client.send_command("GET", "channels/channel-1/variable")
