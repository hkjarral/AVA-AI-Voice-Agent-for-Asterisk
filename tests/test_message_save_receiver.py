"""Reference #996 receiver: dedup (stable key, lookup, explicit ack) and nonidempotent (uncertain path)."""

import http.client
import json
import threading

import pytest

from tests.qualification.message_save_receiver import make_server

MSG = {"caller_name": "Alex", "for_person": "Sam", "body": "Please call back about Friday.", "callback": "0400000000"}


@pytest.fixture
def receiver():
    servers = []

    def start(mode, **kwargs):
        server = make_server(mode, **kwargs)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        servers.append(server)
        return server

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _request(server, method, path, body=None):
    conn = http.client.HTTPConnection(*server.server_address, timeout=5)
    try:
        conn.request(method, path, body=None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, json.loads(resp.read())
    finally:
        conn.close()


def _records(server):
    return _request(server, "GET", "/_records")[1]["records"]


def test_dedup_same_key_returns_the_same_saved_result_once(receiver):
    server = receiver("dedup")
    first = _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    again = _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    assert first == (200, {"status": "saved", "receiver_ref": "msg-0001", "receiver_key": "op-1:r1", "duplicate": False})
    assert again[1] == {**first[1], "duplicate": True}
    assert len(_records(server)) == 1
    assert _request(server, "GET", "/messages/op-1:r1") == (200, {"status": "saved", "receiver_ref": "msg-0001", "receiver_key": "op-1:r1"})
    assert _request(server, "GET", "/messages/op-2:r1") == (404, {"status": "unknown"})


def test_dedup_key_cannot_carry_changed_content(receiver):
    server = receiver("dedup")
    _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    status, body = _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": {**MSG, "body": "Changed"}})
    assert (status, body["reason"]) == (409, "receiver_key_conflict")
    assert len(_records(server)) == 1


def test_dedup_accepted_ack_is_never_reported_as_saved(receiver):
    server = receiver("dedup", ack="accepted")
    status, body = _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    assert (status, body["status"]) == (202, "accepted")
    assert _request(server, "GET", "/messages/op-1:r1")[1]["status"] == "accepted"


def test_dedup_dropped_reply_is_safe_to_retry_then_look_up(receiver):
    server = receiver("dedup", drop_responses=1)
    with pytest.raises((http.client.RemoteDisconnected, ConnectionError)):
        _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    assert _request(server, "GET", "/messages/op-1:r1")[1]["status"] == "saved"  # lookup resolves it
    status, body = _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    assert status == 200 and body["duplicate"] is True
    assert len(_records(server)) == 1


def test_nonidempotent_dropped_reply_is_applied_and_a_resend_duplicates_it(receiver):
    server = receiver("nonidempotent", drop_responses=1)
    with pytest.raises((http.client.RemoteDisconnected, ConnectionError)):
        _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    assert len(_records(server)) == 1  # applied although the sender saw no reply: outcome is uncertain
    assert _request(server, "GET", "/messages/op-1:r1") == (501, {"status": "lookup_unsupported"})
    _request(server, "POST", "/messages", {"receiver_key": "op-1:r1", "message": MSG})
    assert len(_records(server)) == 2  # why the contract forbids an automatic resend here


@pytest.mark.parametrize(
    "body, reason",
    [
        ({"message": MSG}, "receiver_key_required"),
        ({"receiver_key": "k" * 129, "message": MSG}, "receiver_key_required"),
        ({"receiver_key": "op-1:r1", "message": "text"}, "message_required"),
    ],
)
def test_dedup_rejects_bad_requests_without_saving(receiver, body, reason):
    server = receiver("dedup")
    status, reply = _request(server, "POST", "/messages", body)
    assert (status, reply["reason"]) == (400, reason)
    assert _records(server) == []


def test_oversized_body_is_refused(receiver):
    server = receiver("nonidempotent")
    status, reply = _request(server, "POST", "/messages", {"message": {"body": "x" * (64 * 1024)}})
    assert (status, reply["reason"]) == (413, "body_size")
    assert _records(server) == []


def test_lookup_keys_are_url_decoded(receiver):
    server = receiver("dedup")
    _request(server, "POST", "/messages", {"receiver_key": "op 1/r1", "message": MSG})
    assert _request(server, "GET", "/messages/op%201%2Fr1")[1]["receiver_key"] == "op 1/r1"


def test_malformed_content_length_is_a_bad_request(receiver):
    server = receiver("dedup")
    conn = http.client.HTTPConnection(*server.server_address, timeout=5)
    try:
        conn.putrequest("POST", "/messages")
        conn.putheader("Content-Length", "abc")
        conn.endheaders()
        resp = conn.getresponse()
        assert (resp.status, json.loads(resp.read())["reason"]) == (400, "body_size")
    finally:
        conn.close()
    assert _records(server) == []
