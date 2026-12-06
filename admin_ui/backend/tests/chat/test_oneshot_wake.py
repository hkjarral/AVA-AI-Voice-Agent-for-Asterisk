"""Only an empty, narrowly signed hint crosses the private service boundary."""

import httpx
import pytest

from services import engine_pairing as pairing
from src.core.admin_request_auth import signature_input
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


@pytest.fixture
def hint_site(tmp_path, monkeypatch):
    from services import oneshot_wake

    private, trust = tmp_path / "state", tmp_path / "trust"
    private.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(private))
    monkeypatch.setattr(pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert pairing.ensure_pairing() == "paired"
    key = Ed25519PublicKey.from_public_bytes((trust / "admin.pub").read_bytes())
    calls, options = [], []
    reply = {"status": 202}
    real = httpx.Client

    def handler(request):
        calls.append(request)
        key.verify(
            bytes.fromhex(request.headers["X-AVA-Signature"]),
            signature_input(
                "POST",
                "/calling/wake",
                request.content,
                request.headers["X-AVA-Timestamp"],
                request.headers["X-AVA-Nonce"],
            ),
        )
        if "error" in reply:
            raise reply["error"]
        return httpx.Response(reply["status"])

    def client(**kwargs):
        options.append(kwargs)
        return real(**kwargs, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(
        oneshot_wake,
        "model_loopback_targets",
        lambda path: ["http://127.0.0.1:15000" + path, "http://127.0.0.1:16000" + path],
    )
    monkeypatch.setattr(oneshot_wake.httpx, "Client", client)
    return oneshot_wake, calls, options, reply


def test_real_signer_sends_only_empty_fixed_hint(hint_site):
    module, calls, options, _ = hint_site
    assert module.hint()
    assert len(calls) == 1
    assert calls[0].method == "POST"
    assert str(calls[0].url) == "http://127.0.0.1:15000/calling/wake"
    assert calls[0].content == b""
    assert options[0]["trust_env"] is False
    assert options[0]["follow_redirects"] is False
    with pytest.raises(pairing.PairingUnavailable):
        pairing.signed_json_request(
            "POST", "http://127.0.0.1:15000/calling/wake/job", None
        )


@pytest.mark.parametrize("status", [301, 401, 404, 503])
def test_unavailable_hint_does_not_retry_second_address(hint_site, status):
    module, calls, _, reply = hint_site
    reply["status"] = status
    assert not module.hint()
    assert len(calls) == 1


def test_timeout_is_only_a_lost_hint_not_a_dispatch_retry(hint_site):
    module, calls, _, reply = hint_site
    reply["error"] = httpx.ReadTimeout("synthetic")
    assert not module.hint()
    assert len(calls) == 1


def test_missing_pair_or_destination_sends_nothing(hint_site, monkeypatch):
    module, calls, _, _ = hint_site
    monkeypatch.setattr(module, "model_loopback_targets", lambda path: [])
    assert not module.hint()
    assert not calls
