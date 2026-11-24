"""Authentication state stays out of the shared engine tree, Git and image archives."""
from pathlib import Path
import shutil
import subprocess
import tarfile

import pytest
import yaml
from docker.utils.build import tar

import auth
from services import account_audit, api_tokens, service_identities
from services.accounts import AccountStore
from services.revisions import RevisionStore

ROOT = Path(__file__).resolve().parents[3]
PRIVATE_ARTIFACTS = (
    "accounts.db", "accounts.db-journal", "accounts.db-wal", "accounts.db-shm",
    "alerts.db", "alerts.db-journal", "alerts.db-wal", "alerts.db-shm",
    "assistant-usage.db", "assistant-usage.db-journal", "assistant-usage.db-wal", "assistant-usage.db-shm",
    "service-credentials/assistant/credential.token", "service-credentials/gateway/credential.next",
)
COMPAT_PATHS = tuple("config/"+name for name in PRIVATE_ARTIFACTS)
HOST_PATHS = tuple("admin-state/"+name for name in PRIVATE_ARTIFACTS)
PAIRING_PATHS = tuple("custom-state/"+name for name in ("admin-engine.key", "admin-engine.next", ".admin-engine.next.tmp"))
RECOVERY_PATHS = ("config/users.json", "config/login_origins.db-wal", "config/.first-run-password",
                  "data/operator/config_revisions.db-wal", "data/operator/revision-state.key",
                  "config/config_revisions.db-shm", "config/revision-state.key")
PUBLIC_CONFIG = "config/ai-agent.yaml"


def test_docker_context_archive_excludes_operational_authentication_files(tmp_path):
    for name in (*COMPAT_PATHS, *HOST_PATHS, *RECOVERY_PATHS, *PAIRING_PATHS, PUBLIC_CONFIG):
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("synthetic packaging fixture")
    patterns = [line for line in (ROOT/".dockerignore").read_text().splitlines() if line and not line.startswith("#")]
    with tar(str(tmp_path), exclude=patterns) as archive, tarfile.open(fileobj=archive) as reader:
        names = set(reader.getnames())
    assert PUBLIC_CONFIG in names
    assert names.isdisjoint((*COMPAT_PATHS, *HOST_PATHS, *RECOVERY_PATHS, *PAIRING_PATHS))


def test_git_excludes_operator_files_and_preserves_runtime_yaml(tmp_path):
    if not shutil.which("git"):
        pytest.skip("Git is needed to check its ignore semantics")
    subprocess.run(["git","init","-q",str(tmp_path)], check=True)
    shutil.copyfile(ROOT/".gitignore",tmp_path/".gitignore")
    paths = (*COMPAT_PATHS, *HOST_PATHS, *RECOVERY_PATHS, *PAIRING_PATHS, PUBLIC_CONFIG)
    p = subprocess.run(["git","-c","core.excludesFile=/dev/null","check-ignore","--stdin"],input="\n".join(paths),
                       cwd=tmp_path,text=True,capture_output=True)
    assert p.returncode in (0,1) and set(p.stdout.splitlines()) == set(paths)-{PUBLIC_CONFIG}


def test_compose_state_volume_is_persistent_and_private_to_admin():
    compose = yaml.safe_load((ROOT/"docker-compose.yml").read_text())
    admin = compose["services"]["admin_ui"]
    setting, = [v for v in admin["environment"] if v.startswith("AAVA_ADMIN_STATE_DIR=")]
    target = setting.partition("=")[2]
    volume, = [v.split(":")[0] for v in admin["volumes"] if v.endswith(":"+target)]
    assert volume in compose["volumes"]
    for name, service in compose["services"].items():
        if name != "admin_ui":
            assert all(mount.split(":")[0] != volume for mount in service.get("volumes", []))
    assert f"install -d -m 0700 -o appuser -g appuser {target}" in (ROOT/"admin_ui/Dockerfile").read_text()


@pytest.mark.parametrize("configured", [True,False])
def test_state_location_is_shared_by_provision_verify_and_audit(tmp_path,monkeypatch,configured):
    config=tmp_path/"config"
    config.mkdir()
    monkeypatch.setattr(auth,"USERS_PATH",str(config/"users.json"))
    monkeypatch.setenv("AGENTS_DB_PATH",str(tmp_path/"data"/"agents.db"))
    private=tmp_path/"private" if configured else config
    if configured:
        private.mkdir(mode=0o700)
        monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(private))
    else:
        monkeypatch.delenv("AAVA_ADMIN_STATE_DIR",raising=False)
    auth.save_users({"admin":{"username":"admin","hashed_password":auth.get_password_hash("synthetic")}})
    legacy=(config/"users.json").read_bytes()
    store=AccountStore()
    assert store.path == private/"accounts.db"
    account=store.create("test-user","fixture-password","viewer")
    token=api_tokens.issue(store,name="test",scopes=["calls.read"],expires_at=None,actor="test",creator_id=account.id)
    credential=service_identities.issue_service_token("assistant")
    assert service_identities.service_token_path("assistant") == private/"service-credentials/assistant/credential.token"
    assert api_tokens.verify_token(token["token"]).id == token["id"]
    assert service_identities.verify_service_token(credential) == "assistant"
    assert all(service_identities.is_issued_bearer(text) for text in (credential,token["token"]))
    assert store.path.stat().st_mode & 0o777 == 0o600
    if configured:
        assert private.stat().st_mode & 0o777 == 0o700
        assert list(config.iterdir()) == [config/"users.json"]
    account_audit.flush_pending()
    assert len(RevisionStore().list(target="user:"+account.id)) == 1
    assert (config/"users.json").read_bytes() == legacy

def test_invalid_state_never_uses_compatibility_directory(tmp_path, monkeypatch):
    from services.admin_state import AdminStateError, validate_admin_state, connection_check
    from unittest.mock import patch
    config = tmp_path / "config"
    config.mkdir()
    monkeypatch.setattr(auth, "USERS_PATH", str(config/"users.json"))
    state = tmp_path / "admin-state"
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", str(state))
    with pytest.raises(AdminStateError, match="AAVA_ADMIN_STATE_DIR"):
        validate_admin_state()
    assert connection_check()["status"] == "error" and not state.exists()
    state.mkdir(mode=0o755)
    with pytest.raises(AdminStateError):
        validate_admin_state()
    state.chmod(0o700)
    assert validate_admin_state() == state and connection_check()["status"] == "ok"
    with patch("services.admin_state.tempfile.TemporaryFile",side_effect=OSError("fixture read-only mount")):
        assert connection_check()["status"] == "error"
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR", "relative")
    with pytest.raises(AdminStateError):
        validate_admin_state()
    assert not (config/"accounts.db").exists()


def test_image_start_rejects_missing_volume_before_other_work():
    script = (ROOT/"admin_ui/entrypoint.sh").read_text()
    assert script.index("/proc/self/mountinfo") < script.index('exec "$@"')
    assert "AAVA_ADMIN_STATE_DIR requires the persistent Admin volume" in script


def test_shared_connection_check_is_used_by_platform_preflight_and_cli():
    assert "checks.append(connection_check())" in (ROOT/"admin_ui/backend/api/system.py").read_text()
    assert "docker exec -u appuser admin_ui python -m services.admin_state" in (ROOT/"preflight.sh").read_text()
