"""Local generated keys and silent HTTP fixtures only."""

import hashlib
import os
from pathlib import Path
import stat
import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from src.core import phone_pairing as phone
from src.core.admin_request_auth import signature_input_for_digest


@pytest.fixture
def pair(tmp_path, monkeypatch):
    private, trust = tmp_path / "engine-private", tmp_path / "phone-trust"
    private.mkdir(mode=0o700)
    trust.mkdir(mode=0o755)
    monkeypatch.setattr(phone, "PRIVATE_DIR", private)
    monkeypatch.setattr(phone, "PUBLIC_KEY", trust / "engine-phone.pub")
    return private, trust


def test_start_restarts_repair_and_canonical_fixed_scope(pair):
    private, trust = pair
    assert phone.ensure_phone_pairing() == "paired"
    key = next(private.glob("*.key"))
    pub = phone.PUBLIC_KEY.read_bytes()
    assert (
        stat.S_IMODE(key.stat().st_mode) == 0o600
        and stat.S_IMODE(phone.PUBLIC_KEY.stat().st_mode) == 0o644
    )
    assert phone.ensure_phone_pairing() == "paired" and phone.PUBLIC_KEY.read_bytes() == pub
    path = "/internal/call-ava/verify"
    body, headers = phone.signed_phone_json(
        "POST", "http://127.0.0.1:3003" + path, {"digits": "004202"}
    )
    digest = hashlib.sha256(body).hexdigest()
    Ed25519PublicKey.from_public_bytes(pub).verify(
        bytes.fromhex(headers["X-AVA-Signature"]),
        signature_input_for_digest(
            "POST", path, digest, headers["X-AVA-Timestamp"], headers["X-AVA-Nonce"]
        ),
    )
    for url in [
        "http://[::1]extra:80" + path,
        "http://localhost/" + path.lstrip("/"),
        "http://192.0.2.1" + path,
        "http://127.0.0.1/api/v1/health",
        "http://127.0.0.1" + path + "?digits=1",
    ]:
        with pytest.raises(phone.PairingUnavailable):
            phone.signed_phone_json("POST", url, {})
    phone.PUBLIC_KEY.unlink()
    assert phone.phone_pairing_status() == "not_paired"
    assert phone.ensure_phone_pairing() == "paired" and phone.PUBLIC_KEY.read_bytes() == pub
    assert phone.repair_phone_pairing() == "paired" and phone.PUBLIC_KEY.read_bytes() != pub
    key.chmod(0o644)
    assert phone.phone_pairing_status() == "not_paired"


def test_phone_material_has_exact_complementary_compose_mounts():
    root = Path(__file__).resolve().parents[1]
    compose = yaml.safe_load((root / "docker-compose.yml").read_text())
    mounts = [
        (name, entry)
        for name, service in compose["services"].items()
        for entry in service.get("volumes", [])
        if isinstance(entry, str) and entry.startswith(("engine_phone_", "phone_trust:"))
    ]
    assert set(mounts) == {
        ("ai_engine", "engine_phone_private:/var/lib/ava-engine-private:rw"),
        ("ai_engine", "phone_trust:/var/lib/ava-phone-trust:rw"),
        ("admin_ui", "phone_trust:/var/lib/ava-phone-trust:ro"),
    }
    assert {"engine_phone_private", "phone_trust"} <= set(compose["volumes"])
    assert (
        "install -d -m 0700 -o appuser -g appuser /var/lib/ava-engine-private"
        in (root / "Dockerfile").read_text()
    )


@pytest.mark.asyncio
async def test_fixed_repair_endpoint_requires_valid_admin_signature_and_empty_body(pair):
    from src.core import phone_pairing_control as control
    from src.core.admin_request_auth import Refused

    class Guard:
        async def read(self, request):
            raise Refused()

    class Engine:
        _admin_request_verifier = Guard()

    engine = Engine()
    handler = control.control_handler(engine, rotate=True)
    assert (await handler(None)).status == 401 and not phone.PUBLIC_KEY.exists()

    async def nonempty(_):
        return b'{"extra":1}'

    engine._admin_request_verifier.read = nonempty
    assert (await handler(None)).status == 400 and not phone.PUBLIC_KEY.exists()

    async def empty(_):
        return b"{}"

    engine._admin_request_verifier.read = empty
    response = await handler(None)
    assert response.status == 200 and phone.PUBLIC_KEY.exists()
    assert hashlib.sha256(phone.PUBLIC_KEY.read_bytes()).hexdigest() in response.text


def test_fixed_admin_phone_verifier_requires_readonly_volume_even_outside_container(
    tmp_path, monkeypatch
):
    from src.core import admin_request_auth as auth

    path = tmp_path / "phone.pub"
    path.write_bytes(b"q" * 32)
    monkeypatch.setattr(auth, "PHONE_PUBLIC_KEY", path)
    monkeypatch.setattr(auth, "has_trust_mount", lambda *_: False)
    with pytest.raises(auth.Refused, match="not_paired"):
        auth.AdminRequestVerifier(path).public_fingerprint()
