"""Exercise the protected configuration archive with disposable local credentials."""
from contextlib import closing
from dataclasses import dataclass
import io
import json
from pathlib import Path
import secrets
import zipfile

from fastapi import Depends, FastAPI
from services.route_policy import enforce
from fastapi.testclient import TestClient
import pytest

import auth
from api import config
from services import api_tokens, service_identities
from services.accounts import AccountStore

MEMBER = "operator/accounts.json"


@dataclass
class Site:
    client: TestClient
    store: AccountStore
    password: str
    named_password: str
    account: object
    issued: dict

    def archive(self, include=True):
        response = self.client.post("/api/config/export", params={"include_secrets": include},
                                    json={"password": self.password})
        assert response.status_code == 200
        with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
            return {name: archive.read(name) for name in archive.namelist()}

    def restore(self, members):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for name, content in members.items():
                archive.writestr(name, content)
        return self.client.post("/api/config/import", files={"file": ("snapshot.zip", buffer.getvalue())},data={"password":self.password})

    def login(self):
        response = self.client.post("/api/auth/login", data={"username":"desk", "password":self.named_password})
        assert response.status_code == 200
        return response.json()["access_token"]


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(tmp_path / "private"))
    (tmp_path / "private").mkdir(mode=0o700)
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    monkeypatch.setenv("AGENTS_DB_PATH", str(tmp_path / "agents.db"))
    for key, name in (("CONFIG_PATH","base.yaml"),("LOCAL_CONFIG_PATH","local.yaml"),("ENV_PATH",".env")):
        monkeypatch.setattr(config.settings, key, str(tmp_path / name))
    (tmp_path / "base.yaml").write_text("voice: fixture\n")
    monkeypatch.setattr(auth, "_export_throttle", auth.LoginThrottle())
    password, named_password = secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    auth.save_users({"admin":{"username":"admin","hashed_password": auth.get_password_hash(password)}})
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(auth.router,prefix="/api/auth")
    app.include_router(config.router,prefix="/api/config")
    client = TestClient(app)
    client.headers["Authorization"] = "Bearer " + auth.create_access_token({"sub":"admin"})
    store = AccountStore()
    account = store.create("desk", named_password, "viewer", ["calls.content"])
    issued = api_tokens.issue(store, name="reporting", scopes=["calls.read"], expires_at=None,
                              actor="admin", creator_id="recovery")
    return Site(client, store, password, named_password, account, issued)


def test_backup_opt_in_exports_only_account_and_scoped_token_hashes(site):
    service = service_identities.issue_service_token("assistant")
    unrelated = secrets.token_hex(24)
    with site.store.transaction() as db:
        db.execute("CREATE TABLE unrelated(value TEXT)")
        db.execute("INSERT INTO unrelated VALUES (?)", (unrelated,))
        db.execute("UPDATE service_tokens SET pending_hash=? WHERE name='assistant'", (unrelated,))
        service_hash = db.execute("SELECT token_hash FROM service_tokens").fetchone()[0]
    minimal = site.archive(False)
    assert MEMBER not in minimal and b"account" in minimal["EXPORT_README.txt"].lower()
    members = site.archive()
    assert MEMBER in members
    snapshot = json.loads(members[MEMBER])
    assert set(snapshot) == {"format","accounts","api_tokens"}
    assert snapshot["accounts"][0]["id"] == site.account.id
    assert snapshot["accounts"][0]["password_hash"].startswith("$pbkdf2-sha256$")
    assert len(snapshot["api_tokens"][0]["token_hash"]) == 64
    for value in (service, service_hash, site.password, site.named_password, site.issued["token"], unrelated):
        assert all(value.encode() not in body for body in members.values())
    assert b"re-issued" in members["EXPORT_README.txt"]
    assert not any(n.endswith((".token","accounts.db","-wal","-shm")) for n in members)


def test_restore_keeps_recovery_and_rotates_services_and_named_sessions(site):
    old_session = site.login()
    old_services = {"assistant": service_identities.issue_service_token("assistant")}
    archive = site.archive()
    old_recovery = Path(auth.USERS_PATH).read_bytes()
    site.store.delete(site.account.id)
    assert site.restore(archive).status_code == 200
    assert Path(auth.USERS_PATH).read_bytes() == old_recovery
    restored = site.store.get(site.account.id)
    assert restored and restored.capabilities == site.account.capabilities
    assert api_tokens.verify_token(site.issued["token"]).scopes == frozenset({"calls.read"})
    assert site.client.get("/api/auth/me", headers={"Authorization":"Bearer " + old_session}).status_code == 401
    new_session = site.login()
    assert site.client.get("/api/auth/me", headers={"Authorization":"Bearer " + new_session}).status_code == 200
    for name, previous in old_services.items():
        fresh = service_identities.service_token_path(name).read_text().strip()
        assert fresh != previous and service_identities.verify_service_token(previous) is None
        assert service_identities.verify_service_token(fresh) == name
    assert site.store.path.stat().st_mode & 0o777 == 0o600


def test_legacy_archive_leaves_only_current_identities_and_services(site):
    session = site.login()
    service = service_identities.issue_service_token("assistant")
    assert site.restore({"ai-agent.yaml":"voice: previous-format\n"}).status_code == 200
    assert site.client.get("/api/auth/me", headers={"Authorization":"Bearer " + session}).status_code == 200
    assert service_identities.verify_service_token(service) == "assistant"


@pytest.mark.parametrize("bad", ["scope","owner","recovery","hash","duplicate","unknown_field"])
def test_invalid_identity_member_rejects_before_configuration_changes(site, bad):
    archive = site.archive()
    data = json.loads(archive[MEMBER])
    if bad == "scope": data["api_tokens"][0]["scopes"] = ["not-a-scope"]
    if bad == "owner": data["api_tokens"][0]["created_by"] = "not-an-id"
    if bad == "recovery": data["accounts"][0]["username"] = "Admin"
    if bad == "hash": data["accounts"][0]["password_hash"] = "synthetic-invalid-hash"
    if bad == "duplicate": data["accounts"].append(dict(data["accounts"][0]))
    if bad == "unknown_field": data["service_tokens"] = ["synthetic-private-label"]
    archive[MEMBER] = json.dumps(data)
    archive["ai-agent.local.yaml"] = "voice: must-not-change\n"
    response = site.restore(archive)
    assert response.status_code == 400
    assert "synthetic" not in response.text
    assert not Path(config.settings.LOCAL_CONFIG_PATH).exists()
    assert site.store.verify("desk",site.named_password)


def test_restore_preserves_local_revocation_of_same_archived_api_token(site):
    snapshot = site.archive()
    api_tokens.revoke(site.store, site.issued["id"], "admin")
    assert site.restore(snapshot).status_code == 200
    assert api_tokens.verify_token(site.issued["token"]) is None


def test_identity_restore_groups_one_hash_free_revision_per_changed_account(site):
    from services.revisions import RevisionStore
    second = site.store.create("night", secrets.token_urlsafe(), "viewer")
    archive = site.archive()
    site.store.set_password(site.account.id, secrets.token_urlsafe())
    previous = site.store.get(site.account.id).token_version
    removed = site.store.create("temporary", secrets.token_urlsafe(), "viewer")
    assert site.restore(archive).status_code == 200
    assert site.store.get(site.account.id).token_version > previous
    assert site.store.get(second.id).token_version > second.token_version
    journal = RevisionStore()
    grouped = [r for r in journal.list(limit=100) if r.summary == "Backup imported"]
    assert len({r.group_id for r in grouped}) == 1
    assert sorted(r.target for r in grouped) == sorted(["yaml", *("user:"+a.id for a in (site.account,second,removed))])
    assert "pbkdf2" not in repr(grouped)
    assert site.store.get(removed.id) is None


def test_include_credentials_reauthenticates_before_reading_any_identity(site):
    response = site.client.post("/api/config/export?include_secrets=true", json={"password":"incorrect-fixture"})
    assert response.status_code == 401 and response.headers["x-ava-reauthentication"] == "required"
    assert response.headers["content-type"].startswith("application/json")


def test_misconfigured_agent_database_cannot_copy_the_account_store(site, monkeypatch):
    import hashlib
    token = service_identities.issue_service_token("assistant")
    digest = hashlib.sha256(token.encode()).hexdigest().encode()
    monkeypatch.setenv("AGENTS_DB_PATH", str(site.store.path))
    for include in (False, True):
        response = site.client.post('/api/config/export', params={'include_secrets': include}, json={'password':site.password})
        assert response.status_code == 503
        assert response.headers['x-ava-agents-snapshot'] == 'failed'
        assert digest.decode() not in response.text and token not in response.text
        assert response.headers['content-type'].startswith('application/json')


@pytest.mark.parametrize("point", ["before_account_commit", "after_account_commit", "during_service_rotation"])
def test_real_process_exit_resolves_the_same_group_before_the_next_edit(site, tmp_path, point):
    import os
    import subprocess
    import sys
    from services import config_writers

    original = site.store.get(site.account.id)
    service = service_identities.issue_service_token("assistant")
    member = tmp_path / "fixture-member"
    member.write_bytes(site.archive()[MEMBER])
    os.chmod(member, 0o600)
    override = Path(config.settings.LOCAL_CONFIG_PATH)
    override.write_text("voice: before\n")
    script = """
import os, sys
from pathlib import Path
import auth, settings
from services import account_backup, config_writers as writers, service_identities
from services.config_actor import SYSTEM
root, point = Path(sys.argv[1]), sys.argv[2]
auth.USERS_PATH = str(root / "users.json")
settings.CONFIG_PATH, settings.LOCAL_CONFIG_PATH, settings.ENV_PATH = [str(root / n) for n in ("base.yaml","local.yaml",".env")]
apply = account_backup.restore
rotate = service_identities.ensure_service_token
def interrupt_restore(*args):
    if point == "before_account_commit":
        os._exit(79)
    apply(*args)
    if point == "after_account_commit":
        os._exit(79)
def interrupt_rotation(name):
    rotate(name)
    if point == "during_service_rotation":
        os._exit(79)
account_backup.restore = interrupt_restore
service_identities.ensure_service_token = interrupt_rotation
writers.import_backup("voice: after\\n", None, actor=SYSTEM, accounts=account_backup.parse((root/"fixture-member").read_bytes()))
"""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))}
    result = subprocess.run([sys.executable, "-c", script, str(tmp_path), point], env=env,
                            cwd=tmp_path, capture_output=True, timeout=20)
    assert result.returncode == 79
    source = json.loads(member.read_bytes())
    sensitive = (source["accounts"][0]["password_hash"], source["api_tokens"][0]["token_hash"], service)
    ledgers = list((tmp_path/"private").glob(".backup-import-*.db"))
    assert len(ledgers) == 1 and not list(tmp_path.glob(".backup-import-*"))
    assert all(value.encode() not in ledgers[0].read_bytes() for value in sensitive)
    config_writers.refresh_history(startup=True)
    # Repeated observation cannot roll back a completed replacement or reissue twice.
    after = service_identities.service_token_path("assistant").read_text().strip()
    config_writers.refresh_history(startup=True)
    recovered = site.store.get(original.id)
    if point == "before_account_commit":
        assert override.read_text() == "voice: before\n"
        assert recovered.token_version == original.token_version
        assert after == service
    else:
        assert override.read_text() == "voice: after\n"
        assert recovered.token_version == original.token_version + 1
        assert after != service
        assert service_identities.verify_service_token(service) is None
    assert service_identities.service_token_path("assistant").read_text().strip() == after
    assert service_identities.verify_service_token(after) == "assistant"
    from services.revisions import RevisionStore
    rows = [row for row in RevisionStore().list() if row.summary == "Backup imported"]
    assert {row.state for row in rows} == ({"failed"} if point == "before_account_commit" else {"committed"})
    assert len({row.group_id for row in rows}) == 1
    assert [row.target for row in rows].count("user:"+original.id) == (0 if point == "before_account_commit" else 1)


def test_token_revocation_survives_intervening_empty_snapshot(site):
    archive = site.archive()
    empty = dict(archive)
    data = json.loads(empty[MEMBER])
    data["api_tokens"] = []
    empty[MEMBER] = json.dumps(data)
    api_tokens.revoke(site.store, site.issued["id"], "admin")
    assert site.restore(empty).status_code == site.restore(archive).status_code == 200
    assert api_tokens.verify_token(site.issued["token"]) is None


def test_local_password_and_issuance_retry_receipts_survive_restore(site):
    from uuid import uuid4
    reset_key, issue_key = uuid4(), uuid4()
    snapshot = site.archive()
    site.store.set_password(site.account.id, secrets.token_urlsafe(18), actor="admin", request_id=reset_key)
    api_tokens.issue(site.store,name="late",scopes=["calls.read"],expires_at=None,actor="admin",
                     creator_id="recovery",request_id=issue_key)
    assert site.restore(snapshot).status_code == 200
    restored = site.store.get(site.account.id)
    site.store.set_password(site.account.id, secrets.token_urlsafe(18), actor="admin", request_id=reset_key)
    assert site.store.verify(site.account.username,site.named_password)
    assert site.store.get(site.account.id).token_version == restored.token_version
    with pytest.raises(api_tokens.AlreadyIssued):
        api_tokens.issue(site.store,name="late",scopes=["calls.read"],expires_at=None,actor="admin",
                         creator_id="recovery",request_id=issue_key)


def test_cannot_rebind_existing_token_hash_or_escalate_its_scopes_on_restore(site):
    archive = site.archive()
    data = json.loads(archive[MEMBER])
    data["api_tokens"][0]["scopes"].append("config.read")
    archive[MEMBER] = json.dumps(data)
    archive["ai-agent.local.yaml"] = "voice: other\n"
    response = site.restore(archive)
    assert response.status_code == 400
    assert api_tokens.verify_token(site.issued["token"]).scopes == frozenset({"calls.read"})
    assert not Path(config.settings.LOCAL_CONFIG_PATH).exists()


def test_account_restore_has_no_shared_directory_recovery_fallback(site, monkeypatch, tmp_path):
    from services import backup_import
    archive = site.archive()
    original_open = backup_import.os.open
    def refuse_primary(path, *args, **kwargs):
        path = Path(path)
        if path.name.startswith(".backup-import-") and path.parent == tmp_path / "private":
            raise PermissionError
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(backup_import.os, "open", refuse_primary)
    assert site.restore(archive).status_code == 500
    assert not Path(config.settings.LOCAL_CONFIG_PATH).exists()
    assert not list(tmp_path.glob(".backup-import-*"))
    assert site.restore({"ai-agent.yaml":"voice: config-only\n"}).status_code == 200


def test_account_only_snapshot_restores_orphaned_tokens_as_revoked_and_uses_same_ids(site):
    orphan_owner = site.store.create("former-owner", secrets.token_urlsafe(), "admin")
    orphan = api_tokens.issue(site.store,name="past access",scopes=["config.read"],expires_at=None,
                              actor="former-owner",creator_id=orphan_owner.id)
    site.store.delete(orphan_owner.id)
    site.store.set_disabled(site.account.id,True)
    snapshot = site.archive()[MEMBER]
    site.store.set_disabled(site.account.id,False)
    assert site.restore({MEMBER:snapshot}).status_code == 200
    assert site.store.get(site.account.id).disabled
    assert api_tokens.verify_token(orphan["token"]) is None
    assert not Path(config.settings.LOCAL_CONFIG_PATH).exists()


def test_named_viewer_cannot_export_or_install_operator_access(site):
    archive = site.archive()
    site.client.headers["Authorization"] = "Bearer " + site.login()
    denied_export = site.client.post("/api/config/export?include_secrets=true",json={"password":site.named_password})
    assert denied_export.status_code == 403
    assert site.restore(archive).status_code == 403
    assert site.store.get(site.account.id).token_version == site.account.token_version


@pytest.mark.parametrize("category", ["service_bearer", "service_hash", "pending_hash", "scoped_bearer"])
def test_zip_denies_an_internal_credential_copied_into_existing_configuration(site, category):
    import hashlib
    from retired_gateway import legacy_token
    token = legacy_token()
    pending = hashlib.sha256(secrets.token_bytes(32)).hexdigest()
    with site.store.transaction() as db:
        db.execute("UPDATE service_tokens SET pending_hash=? WHERE name='gateway'",(pending,))
    value = {"service_bearer": token, "service_hash": hashlib.sha256(token.encode()).hexdigest(),
             "pending_hash": pending, "scoped_bearer": site.issued["token"]}[category]
    # Cross a read-chunk boundary in a member that predated account snapshots.
    Path(config.settings.CONFIG_PATH).write_text("# " + ("x" * 65522) + value)
    response = site.client.post("/api/config/export?include_secrets=true",json={"password":site.password})
    assert response.status_code == 409
    assert response.headers["content-type"].startswith("application/json") and value not in response.text


def test_external_credential_with_similar_spelling_still_exports(site):
    external = "avs_" + secrets.token_urlsafe(32)
    Path(config.settings.ENV_PATH).write_text("EXTERNAL_CREDENTIAL=" + external + "\n")
    assert external.encode() in site.archive()[".env"]


def test_api_token_only_replacement_and_empty_service_reissue_both_leave_group_audit(site):
    from services.account_audit import flush_pending
    from services.revisions import RevisionStore
    site.store.delete(site.account.id)
    flush_pending(site.store)
    snapshot = json.loads(site.archive()[MEMBER])
    snapshot["api_tokens"] = []
    empty = {MEMBER: json.dumps(snapshot)}
    for target in ("api_token:" + site.issued["id"], "service identities"):
        assert site.restore(empty).status_code == 200
        row = RevisionStore().list()[0]
        assert (row.summary, row.target, row.state) == ("Backup imported", target, "committed")
        assert len(row.group_id) == 32 and site.issued["token"] not in str(row)
    assert api_tokens.verify_token(site.issued["token"]) is None


def test_longest_supported_operator_name_roundtrips(site):
    name = 'a' * 64
    extra = site.store.create(name, secrets.token_urlsafe(24), 'viewer')
    archive = site.archive()
    site.store.delete(extra.id)
    assert site.restore(archive).status_code == 200
    assert site.store.get(extra.id).username == name


def test_access_import_needs_current_password_before_any_write(site):
    members=site.archive();before=site.store.get(site.account.id)
    buffer=io.BytesIO()
    with zipfile.ZipFile(buffer,'w') as z:
        for name,data in members.items():z.writestr(name,data)
    for password in (None,'incorrect-reentry'):
        result=site.client.post('/api/config/import',files={'file':('backup.zip',buffer.getvalue())},data={'password':password} if password else {})
        assert result.status_code==401 and result.headers['x-ava-reauthentication']=='required'
        assert site.store.get(site.account.id)==before


def test_import_enforces_current_username_and_hash_policy(site):
    from services.account_backup import parse,InvalidSnapshot
    snapshot=json.loads(site.archive()[MEMBER]);saved=snapshot['accounts'][0].copy()
    for field,value in [('username','reserved name'),('username','Admin'),('username','A'*65),('password_hash', __import__('passlib.hash',fromlist=['pbkdf2_sha256']).pbkdf2_sha256.using(rounds=1000).hash('synthetic fixture'))]:
        snapshot['accounts'][0]={**saved,field:value}
        with pytest.raises(InvalidSnapshot):parse(json.dumps(snapshot).encode())


def test_archives_exclude_engine_pairing_keys_even_with_credentials(site, tmp_path, monkeypatch):
    from services import engine_pairing as pairing

    trust = tmp_path / "trust"
    trust.mkdir(mode=0o755)
    monkeypatch.setattr(pairing, "PUBLIC_KEY", trust / "admin.pub")
    assert pairing.ensure_pairing() == "paired"
    secret = (tmp_path / "private" / "admin-engine.key").read_bytes()
    for include in (False, True):
        members = site.archive(include=include)
        assert all("admin-engine" not in name and "admin.pub" not in name for name in members)
        assert all(secret not in payload for payload in members.values())


def test_copied_scoped_bearer_in_archive_member_name_refuses_download(site):
    from services import account_backup
    entry = site.issued["token"] + ".md"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf,"w") as archive:
        archive.writestr("knowledge/vault/"+entry,"ordinary note content")
    with zipfile.ZipFile(buf) as archive:
        assert account_backup.archive_contains_issued_secret(archive)
