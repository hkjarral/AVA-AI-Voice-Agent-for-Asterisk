"""Dialplan target validation must fail closed before ARI channel continuation."""

from unittest.mock import AsyncMock

import pytest

from src.ari_client import ARIClient


def _client(response):
    client = ARIClient.__new__(ARIClient)
    client.send_command = AsyncMock(return_value=response)
    return client


@pytest.mark.asyncio
async def test_dialplan_target_exists_reads_asterisk_function():
    client = _client({"value": "1"})

    exists = await client.dialplan_target_exists(
        "chan-1", context="aava-provider-failure", extension="s", priority=1
    )

    assert exists is True
    client.send_command.assert_awaited_once_with(
        "GET",
        "channels/chan-1/variable",
        params={"variable": "DIALPLAN_EXISTS(aava-provider-failure,s,1)"},
        tolerate_statuses=[404],
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ({"value": "0"}, False),
        ({"value": "false"}, False),
        ({"status": 404}, None),
        ({}, None),
        (None, None),
    ],
)
async def test_dialplan_target_exists_distinguishes_missing_from_unavailable(response, expected):
    client = _client(response)

    assert await client.dialplan_target_exists(
        "chan-1", context="missing", extension="s", priority=1
    ) is expected


@pytest.mark.asyncio
async def test_dialplan_target_exists_rejects_function_argument_injection():
    client = _client({"value": "1"})

    assert not await client.dialplan_target_exists(
        "chan-1", context="safe),SHELL(id", extension="s", priority=1
    )
    client.send_command.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ({"status": 200}, True),
        ({"status": 204}, True),
        ({"status": 302}, None),
        ({"status": 400}, False),
        ({"status": 404}, False),
        ({"status": 500}, None),
        ({"status": 503}, None),
        ({"status": 503, "request_started": False}, False),
        ({"request_started": False}, False),
        ({"status": "invalid"}, None),
        ({}, None),
        (None, None),
    ],
)
async def test_continue_in_dialplan_returns_tri_state_status(response, expected):
    client = _client(response)

    assert await client.continue_in_dialplan(
        "chan-1", context="ext-queues", extension="1000", priority=1
    ) is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [({}, True), ({"status": 204}, True), ({"status": 500}, False), (None, False)],
)
async def test_set_channel_var_checks_ari_response_status(response, expected):
    client = _client(response)

    assert await client.set_channel_var("chan-1", "AI_AGENT", "demo") is expected


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [
        ({"status": 200}, (True, 200)),
        ({"status": 204}, (True, 204)),
        ({}, (True, None)),
        ({"status": 400}, (False, 400)),
        ({"status": 404}, (False, 404)),
        ({"status": 409}, (False, 409)),
        ({"status": 503, "request_started": False}, (False, 503)),
        ({"request_started": False}, (False, None)),
        ({"status": 302}, (None, 302)),
        ({"status": 500}, (None, 500)),
        ({"status": 503}, (None, 503)),
        ({"status": "invalid"}, (None, None)),
        ({"status": True}, (None, None)),
        ({"unexpected": "payload"}, (None, None)),
        (None, (None, None)),
    ],
)
async def test_set_channel_var_result_returns_tri_state_outcome_and_status(response, expected):
    client = _client(response)

    assert await client.set_channel_var_result("chan-1", "AAVA_OUTBOUND", "1") == expected
    client.send_command.assert_awaited_once_with(
        "POST",
        "channels/chan-1/variable",
        data={"variable": "AAVA_OUTBOUND", "value": "1"},
        allow_redirects=False,
        response_status_only=True,
        private=True,
    )


@pytest.mark.asyncio
async def test_set_channel_var_result_returns_indeterminate_on_transport_exception():
    client = _client({})
    client.send_command.side_effect = RuntimeError("connection reset")

    assert await client.set_channel_var_result("chan-1", "AAVA_OUTBOUND", "1") == (None, None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("response", "expected"),
    [({"status": 204}, True), ({"status": 404}, True), ({"status": 500}, False)],
)
async def test_hangup_channel_checks_ari_response_status(response, expected):
    client = _client(response)

    assert await client.hangup_channel("chan-1") is expected


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["payload", "unicode", "lookup", "timeout"])
async def test_set_channel_var_result_preserves_known_rejection_when_body_fails(failure):
    import asyncio
    import aiohttp
    from unittest.mock import Mock

    errors = {
        "payload": aiohttp.ClientPayloadError("truncated response"),
        "unicode": UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid"),
        "lookup": LookupError("base64 is not a text encoding"),
        "timeout": asyncio.TimeoutError(),
    }
    response = AsyncMock()
    response.status = 409
    response.text.side_effect = errors[failure]
    response.__aenter__.return_value = response
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    client.http_session = Mock()
    client.http_session.request.return_value = response

    assert await client.set_channel_var_result("chan-1", "AAVA_OUTBOUND", "1") == (False, 409)


@pytest.mark.asyncio
async def test_set_channel_var_result_does_not_suppress_body_read_cancellation():
    import asyncio
    from unittest.mock import Mock

    response = AsyncMock()
    response.status = 409
    response.text.side_effect = asyncio.CancelledError()
    response.__aenter__.return_value = response
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    client.http_session = Mock()
    client.http_session.request.return_value = response

    with pytest.raises(asyncio.CancelledError):
        await client.set_channel_var_result("chan-1", "AAVA_OUTBOUND", "1")


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"ok": True}, {"status": 404}])
async def test_status_aware_write_uses_http_success_without_decoding_body(body):
    from unittest.mock import Mock
    response = AsyncMock()
    response.status = 200
    response.json.return_value = body
    response.__aenter__.return_value = response
    client = ARIClient.__new__(ARIClient)
    client.http_url = "http://asterisk.invalid/ari"
    client.http_session = Mock()
    client.http_session.request.return_value = response

    assert await client.set_channel_var_result("chan-1", "AAVA_OUTBOUND", "1") == (True, 200)
    response.json.assert_not_awaited()
    # Existing callers retain the decoded-body shape and boolean API contract.
    assert await client.send_command("POST", "channels/chan-1/variable") == body
    assert await client.set_channel_var("chan-1", "AAVA_OUTBOUND", "1") is ("status" not in body)
