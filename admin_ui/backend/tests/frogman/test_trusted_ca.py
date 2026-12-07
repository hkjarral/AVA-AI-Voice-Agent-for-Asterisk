"""Private per-connector CA trust, exercised against a real local TLS server."""
import asyncio
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import ipaddress
import json
import logging
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from services import frogman, frogman_groups as groups, frogman_settings as settings
from services.principal import Principal

TOKEN = "SYNTHETIC_G1_PRIVATE_TOKEN"


@pytest.fixture
def private(tmp_path, monkeypatch):
    import auth
    from services.accounts import AccountStore
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    auth.save_users({})
    store = AccountStore()
    account = store.create("TrustedCAAdmin", "synthetic-password", "admin")
    actor = Principal("user", account.id, account.username, account.capabilities, True)
    monkeypatch.setattr(settings.account_audit, "deliver_after_write", lambda store: None)
    return tmp_path, store, actor


def save(actor, origin="https://localhost", **fields):
    return settings.configure(settings.Update(
        expected=settings.public()["version"], enabled=True, origin=origin, **fields
    ), actor=actor)


def make_ca(name):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(True, False, False, False, False, True, True, False, False), critical=True)
            .sign(key, hashes.SHA256()))
    return key, cert


def pem(cert):
    return cert.public_bytes(serialization.Encoding.PEM).decode("ascii")


@pytest.fixture(scope="module")
def authorities():
    return make_ca("Synthetic G1 CA"), make_ca("Synthetic G1 rotated CA")


@contextmanager
def server(root, authority, *, wrong_host=False):
    ca_key, ca = authority
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Synthetic G1 leaf")]))
            .issuer_name(ca.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now-timedelta(minutes=1)).not_valid_after(now+timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([
                x509.DNSName("wrong.invalid" if wrong_host else "localhost"),
                *([] if wrong_host else [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
            ]), critical=False).sign(ca_key, hashes.SHA256()))
    cert_path, key_path = root / "loopback-cert.pem", root / "loopback-key.pem"
    cert_path.write_text(pem(cert))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    seen = []
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass
        def do_GET(self):
            seen.append(dict(self.headers))
            raw = json.dumps({"status":"success", "module":"frogman", "version":"2.9.2", "tool_count":1,
                "tools":[{"name":"fm_count_extensions", "description":"synthetic", "permission":None}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        def do_POST(self):
            seen.append(dict(self.headers))
            self.rfile.read(int(self.headers.get("Content-Length", "0")))
            raw = b'{"status":"success","data":{"total":4}}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    httpd.socket = context.wrap_socket(httpd.socket, server_side=True)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{httpd.server_port}", seen
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=2)


def test_default_presence_only_and_strict_bounds(private, authorities):
    _, store, actor = private
    assert settings.public()["trusted_ca_set"] is False
    certificate = pem(authorities[0][1])
    result = save(actor, token=TOKEN, trusted_ca_pem=certificate)
    assert result["trusted_ca_set"] is True
    assert certificate not in repr(result)
    assert certificate not in repr(frogman._configuration())
    assert settings.read_private()["trusted_ca_pem"] == certificate
    for bad in ("", "junk"+certificate, certificate+"junk", "-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----", certificate*9, certificate+"\x00"):
        with pytest.raises((settings.Invalid, ValueError)):
            save(actor, trusted_ca_pem=bad)
    assert settings.public()["version"] == 2
    with store.transaction() as db:
        audit = repr(db.execute("SELECT changes,summary FROM account_audit WHERE target='frogman'").fetchall())
    assert certificate not in audit and TOKEN not in audit
    context = frogman._tls_context(frogman._configuration())
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.cert_store_stats()["x509_ca"] > 1
    save(actor)  # omitted preserves
    assert settings.public()["version"] == 2
    save(actor, trusted_ca_pem=None)
    assert settings.public()["trusted_ca_set"] is False
    assert settings.public()["version"] == 3


@pytest.mark.asyncio
async def test_real_tls_unknown_trusted_wrong_host_and_rotation(private, authorities, caplog):
    root, _, actor = private
    caplog.set_level(logging.DEBUG)
    old_ca, new_ca = authorities
    with server(root, old_ca) as (origin, seen):
        save(actor, origin, token=TOKEN)
        unknown = await frogman.discover(actor)
        assert unknown["state"] == "certificate_untrusted"
        assert seen == []  # TLS must finish before the token reaches HTTP.
        save(actor, origin, trusted_ca_pem=pem(old_ca[1]))
        config = frogman._configuration()
        groups.save(groups.Update(expected=1, connection_version=config.version,
            enabled={key: key=="inventory_counts" for key in groups.GROUPS}), actor=actor)
        assert any(row["enabled"] for row in groups.public()["groups"])
        assert (await frogman.discover(actor))["state"] == "catalog_verified"
        assert len(seen) == 1 and seen[0]["X-Frogman-Token"] == TOKEN
        save(actor, origin, trusted_ca_pem=pem(new_ca[1]))
        assert frogman._configuration() != config
        assert not any(row["enabled"] for row in groups.public()["groups"])
        assert (await frogman.discover(actor))["state"] == "certificate_untrusted"
        assert len(seen) == 1
        save(actor, origin, trusted_ca_pem=None)
        assert (await frogman.discover(actor))["state"] == "certificate_untrusted"
        assert len(seen) == 1
    with server(root, new_ca) as (origin, seen):
        save(actor, origin, token="ROTATED_SYNTHETIC_G1_TOKEN", trusted_ca_pem=pem(new_ca[1]))
        assert (await frogman.discover(actor))["state"] == "catalog_verified"
        assert len(seen) == 1
    with server(root, new_ca, wrong_host=True) as (origin, seen):
        save(actor, origin, token="NEW_SYNTHETIC_G1_TOKEN", trusted_ca_pem=pem(new_ca[1]))
        assert (await frogman.discover(actor))["state"] == "certificate_untrusted"
        assert seen == []
    assert TOKEN not in caplog.text and pem(old_ca[1]) not in caplog.text


@pytest.mark.asyncio
async def test_wrapped_verification_error_is_distinct(private, authorities):
    _, _, actor = private
    save(actor, token=TOKEN)
    def fail(request):
        try:
            raise ssl.SSLCertVerificationError(1, "synthetic private error")
        except ssl.SSLCertVerificationError as error:
            raise httpx.ConnectError("private wrapper") from error
    result = await frogman.discover(actor, transport=httpx.MockTransport(fail))
    assert result["state"] == "certificate_untrusted"
    assert "private wrapper" not in repr(result) and "synthetic private error" not in repr(result)


@pytest.mark.asyncio
async def test_real_passive_tls_uses_saved_trust(private, authorities):
    root, _, actor = private
    async def recheck():
        return None
    with server(root, authorities[0]) as (origin, seen):
        save(actor, origin, token=TOKEN)
        with pytest.raises(frogman.CatalogFailure, match="^certificate_untrusted$"):
            await frogman.passive_read(frogman._configuration(), "fm_count_extensions", {}, recheck=recheck)
        assert seen == []
        save(actor, origin, trusted_ca_pem=pem(authorities[0][1]))
        payload = await frogman.passive_read(frogman._configuration(), "fm_count_extensions", {}, recheck=recheck)
        assert payload["data"] == {"total":4}
        assert len(seen) == 2
        assert all(row["X-Frogman-Token"] == TOKEN for row in seen)


def test_old_schema_read_migration_cas_and_corrupt_certificate_fail_closed(private, authorities):
    _, store, actor = private
    with store.transaction() as db:
        db.execute("CREATE TABLE frogman_connection(id INTEGER PRIMARY KEY,version INTEGER,enabled INTEGER,origin TEXT,token TEXT)")
        db.execute("INSERT INTO frogman_connection VALUES(1,7,1,'https://localhost',?)", (TOKEN,))
    assert settings.public()["trusted_ca_set"] is False
    assert settings.public()["version"] == 7
    save(actor, trusted_ca_pem=pem(authorities[0][1]))
    assert settings.public()["version"] == 8
    assert settings.read_private()["token"] == TOKEN
    with pytest.raises(settings.Stale):
        settings.configure(settings.Update(expected=7, enabled=True, origin="https://localhost", trusted_ca_pem=None), actor=actor)
    assert settings.public()["trusted_ca_set"] is True
    with store.transaction() as db:
        db.execute("UPDATE frogman_connection SET trusted_ca_pem='invalid' WHERE id=1")
    assert not frogman._configuration().valid
    with pytest.raises(settings.Unavailable):
        settings.public()


def test_bundle_and_no_global_or_environment_trust_mutation(private, authorities, monkeypatch):
    _, _, actor = private
    before = ssl.create_default_context().cert_store_stats()
    monkeypatch.setenv("SSL_CERT_FILE", "/missing/synthetic/root.pem")
    monkeypatch.setenv("SSL_CERT_DIR", "/missing/synthetic/roots")
    save(actor, token=TOKEN, trusted_ca_pem=pem(authorities[0][1])+pem(authorities[1][1]))
    context = frogman._tls_context(frogman._configuration())
    assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
    assert context.cert_store_stats()["x509_ca"] > 2
    monkeypatch.delenv("SSL_CERT_FILE")
    monkeypatch.delenv("SSL_CERT_DIR")
    assert ssl.create_default_context().cert_store_stats() == before


def test_named_admin_only_and_private_key_bundle_refused(private, authorities):
    _, _, actor = private
    from dataclasses import replace
    with pytest.raises(settings.Forbidden):
        save(replace(actor, id="legacy:admin"), token=TOKEN, trusted_ca_pem=pem(authorities[0][1]))
    private_key = authorities[0][0].private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    with pytest.raises(settings.Invalid):
        save(actor, token=TOKEN, trusted_ca_pem=pem(authorities[0][1])+private_key)
    assert settings.public()["version"] == 1


@pytest.mark.asyncio
async def test_persisted_ca_rotation_during_tls_discovery_invalidates_result(private, authorities, monkeypatch):
    root, _, actor = private
    with server(root, authorities[0]) as (origin, seen):
        save(actor, origin, token=TOKEN, trusted_ca_pem=pem(authorities[0][1]))
        original = frogman._catalog
        def rotate(raw):
            result = original(raw)
            save(actor, origin, trusted_ca_pem=pem(authorities[1][1]))
            return result
        monkeypatch.setattr(frogman, "_catalog", rotate)
        result = await frogman.discover(actor)
        assert result["state"] == "configuration_changed"
        assert result["enabled_tool_count"] == 0
        assert len(seen) == 1


def test_api_certificate_validation_never_reflects_secret(
    private, authorities, monkeypatch
):
    import auth
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from api import frogman as api
    from services.route_policy import enforce

    _, store, actor = private
    account = store.get(actor.id)
    monkeypatch.setattr(auth, "SECRET_KEY", "synthetic-certificate-session-key")
    token = auth.create_access_token(
        {
            "sub": "u:" + account.id,
            "tv": account.token_version,
            "ag": account.session_generation,
        }
    )
    headers = {"Authorization": "Bearer " + token}
    app = FastAPI()
    app.include_router(
        api.router, prefix="/api/frogman", dependencies=[Depends(enforce)]
    )
    certificate = pem(authorities[0][1])
    body = {
        "expected": 1,
        "enabled": True,
        "origin": "https://localhost",
        "token": TOKEN,
        "trusted_ca_pem": certificate,
    }
    with TestClient(app) as client:
        # Exercise real session resolution, refresh and transaction-level authority.
        assert client.put("/api/frogman/settings", json=body).status_code == 401
        assert settings.public()["version"] == 1
        for bad, code in (
            (certificate + "PRIVATE_SENTINEL", 400),
            ("PRIVATE_SENTINEL" * 5000, 422),
            ({"PRIVATE_SENTINEL": certificate}, 422),
        ):
            response = client.put(
                "/api/frogman/settings",
                headers=headers,
                json={**body, "trusted_ca_pem": bad},
            )
            assert response.status_code == code
            assert "PRIVATE_SENTINEL" not in response.text
            assert certificate not in response.text and TOKEN not in response.text
            assert settings.public()["version"] == 1
        response = client.put("/api/frogman/settings", headers=headers, json=body)
        assert response.status_code == 200
        assert response.json()["trusted_ca_set"] is True
        assert certificate not in response.text and TOKEN not in response.text
        response = client.get("/api/frogman/settings", headers=headers)
        assert response.status_code == 200
        assert response.json()["trusted_ca_set"] is True
        assert certificate not in response.text and TOKEN not in response.text


def test_saved_trust_does_not_follow_a_new_origin(private, authorities):
    _, _, actor = private
    certificate = pem(authorities[0][1])
    save(actor, token=TOKEN, trusted_ca_pem=certificate)
    assert save(actor, "https://next.invalid", token="another-test-token")["trusted_ca_set"] is False
    assert settings.read_private()["trusted_ca_pem"] is None
    assert save(actor, "https://third.invalid", token=TOKEN, trusted_ca_pem=certificate)["trusted_ca_set"]


def test_connection_save_refuses_a_session_revoked_after_refresh(private, monkeypatch):
    import auth
    from fastapi.testclient import TestClient
    from test_api import app

    _, store, actor = private
    account = store.get(actor.id)
    token = auth.create_access_token({"sub": "u:" + account.id, "tv": account.token_version,
                                      "ag": account.session_generation})
    configure = settings.configure

    def revoke_then_save(*args, **kwargs):
        store.set_password(actor.id, "synthetic-fresh-passphrase")
        return configure(*args, **kwargs)

    monkeypatch.setattr(settings, "configure", revoke_then_save)
    body = {"expected": 1, "enabled": True, "origin": "https://new.invalid", "token": TOKEN}
    with TestClient(app()) as client:
        result = client.put("/api/frogman/settings", json=body, headers={"Authorization": "Bearer " + token})
    assert result.status_code == 403
    assert settings.public()["version"] == 1


@pytest.mark.parametrize("prefix", ["", "subject=SYNTHETIC_UNTRUSTED_TEXT\n", "Bag Attributes\n"])
def test_invalid_pem_has_typed_fixed_api_error_without_mutation(private, authorities, monkeypatch, caplog, prefix):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from api import frogman as api
    from services.principal import get_principal
    from services.route_policy import enforce
    _, store, actor = private
    account = store.get(actor.id)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/frogman", dependencies=[Depends(enforce)])
    app.dependency_overrides[get_principal] = lambda: actor
    monkeypatch.setattr(api, "_refresh", AsyncMock(return_value=SimpleNamespace(
        token_version=account.token_version, session_generation=account.session_generation)))
    bad = prefix + (pem(authorities[0][1]) if prefix else "-----BEGIN CERTIFICATE-----\nBADBASE64\n-----END CERTIFICATE-----")
    before = settings.public()
    with TestClient(app) as client:
        response = client.put("/api/frogman/settings", json={
            "expected": before["version"], "enabled": True, "origin": "https://localhost",
            "token": TOKEN, "trusted_ca_pem": bad})
    assert response.status_code == 400
    assert response.json() == {"detail": {
        "code": "invalid_certificate",
        "message": "This is not a certificate AVA can read. Copy only the lines from BEGIN CERTIFICATE to END CERTIFICATE."}}
    assert settings.public() == before
    assert TOKEN not in response.text + caplog.text and bad not in response.text + caplog.text
    assert "SYNTHETIC_UNTRUSTED_TEXT" not in response.text + caplog.text
    with pytest.raises(settings.InvalidCertificate):
        settings.validate_trusted_ca(bad)


def test_invalid_non_certificate_settings_keep_their_distinct_response(private, monkeypatch):
    from fastapi import Depends, FastAPI
    from fastapi.testclient import TestClient
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from api import frogman as api
    from services.principal import get_principal
    from services.route_policy import enforce
    _, store, actor = private
    account = store.get(actor.id)
    app = FastAPI()
    app.include_router(api.router, prefix="/api/frogman", dependencies=[Depends(enforce)])
    app.dependency_overrides[get_principal] = lambda: actor
    monkeypatch.setattr(api, "_refresh", AsyncMock(return_value=SimpleNamespace(
        token_version=account.token_version, session_generation=account.session_generation)))
    with TestClient(app) as client:
        response = client.put("/api/frogman/settings", json={
            "expected": 1, "enabled": True, "origin": "http://invalid.example", "token": TOKEN})
    assert response.status_code == 400
    assert isinstance(response.json()["detail"], str)
    assert "invalid_certificate" not in response.text and TOKEN not in response.text
