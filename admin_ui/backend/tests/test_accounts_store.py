from concurrent.futures import ThreadPoolExecutor
import json

import pytest

import auth
from services.accounts import AccountStore, CAPABILITIES, recovery_account


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(auth, "USERS_PATH", str(tmp_path / "users.json"))
    auth.save_users({"admin": {"username": "admin", "hashed_password": auth.get_password_hash("fixture-recovery")}})
    return AccountStore()


def test_verify_role_and_store_only_hashes(local):
    account = local.create("Reception", "fixture-private-password", "viewer")
    assert account.capabilities == {"calls.read", "config.read"}
    assert account.role == "viewer" and not account.disabled and not account.is_recovery
    assert local.get(account.id) == local.get_by_username("reception") == account
    assert local.verify("RECEPTION", "fixture-private-password") == account
    assert local.verify("Reception", "wrong") is None
    assert local.verify("missing", "wrong") is None
    assert b"fixture-private-password" not in local.path.read_bytes()
    assert local.path.stat().st_mode & 0o777 == 0o600


def test_recovery_stays_in_legacy_file_and_reserves_its_names(local):
    from pathlib import Path
    legacy = Path(auth.USERS_PATH).read_bytes()
    owner = recovery_account()
    assert owner.is_recovery and owner.id == "recovery" and owner.username == "admin"
    assert local.get("recovery") == owner and owner in local.list()
    assert owner.capabilities == set(CAPABILITIES) - {"outbound.call"}
    with pytest.raises(ValueError, match="reserved"):
        local.create("Admin", "fixture-password", "admin")
    for operation in (lambda: local.update("recovery", role="viewer"),
                      lambda: local.set_password("recovery", "fixture-password"),
                      lambda: local.set_disabled("recovery", True), lambda: local.delete("recovery")):
        with pytest.raises(ValueError):
            operation()
    assert Path(auth.USERS_PATH).read_bytes() == legacy


def test_unique_case_insensitive_usernames_and_invalid_create_leave_store_unchanged(local):
    account = local.create("Resume", "fixture-password", "viewer")
    assert local.get_by_username("RESUME") == account
    for name,role,extras in [("resume","viewer",()), ("other","operator",()), ("other","admin",("invented",))]:
        with pytest.raises(ValueError):
            local.create(name,"fixture-password",role, extras)
    assert [a.id for a in local.list() if not a.is_recovery] == [account.id]


def test_roles_grants_and_session_invalidation(local):
    account = local.create("operator", "old-fixture", "viewer", {"outbound.call"})
    assert account.capabilities == {"calls.read", "config.read", "outbound.call"}
    promoted = local.update(account.id, role="admin", extra_capabilities=())
    assert promoted.capabilities == set(CAPABILITIES) - {"outbound.call"}
    assert promoted.token_version == account.token_version
    granted = local.update(account.id, extra_capabilities={"outbound.call"})
    assert granted.capabilities == set(CAPABILITIES)
    with pytest.raises(ValueError):
        local.update(account.id, extra_capabilities={"invented"})
    reset = local.set_password(account.id, "new-fixture")
    assert reset.token_version == account.token_version + 1
    assert local.verify("operator","old-fixture") is None
    disabled = local.set_disabled(account.id, True)
    assert disabled.token_version == reset.token_version + 1 and local.verify("operator","new-fixture") is None
    enabled = local.set_disabled(account.id, False)
    assert enabled.token_version > disabled.token_version and local.verify("operator","new-fixture") == enabled
    local.delete(account.id)
    assert local.get(account.id) is None


@pytest.mark.parametrize("operation", ["demote", "disable", "delete"])
def test_last_available_admin_is_preserved_during_concurrent_edits(local, operation):
    from pathlib import Path
    Path(auth.USERS_PATH).write_text(json.dumps({"admin":{"username":"admin","hashed_password":""}}))
    accounts = [local.create(name, "fixture-password", "admin") for name in ("first","second")]
    def change(account):
        try:
            if operation == "demote":
                local.update(account.id, role="viewer")
            elif operation == "disable":
                local.set_disabled(account.id, True)
            else:
                local.delete(account.id)
        except ValueError:
            return False
        return True
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(change, accounts)) == [False, True]
    assert sum(a.role=="admin" and not a.disabled and not a.is_recovery for a in local.list()) == 1


def test_initialized_account_reads_do_not_open_write_transactions(local, monkeypatch):
    account = local.create("staff", "fixture-password", "viewer")
    def reject_write(_):
        pytest.fail("Read-only authentication requested a write transaction")
    monkeypatch.setattr(AccountStore, "transaction", reject_write)
    assert AccountStore().get(account.id) == account


def test_legacy_shadow_added_after_named_account_refuses_login(local):
    local.create("staff", "fixture-password", "viewer")
    users = auth.load_users()
    users["Staff"] = {"username":"Staff", "hashed_password":auth.get_password_hash("legacy-password")}
    auth.save_users(users)
    assert local.verify("staff", "fixture-password") is None


@pytest.mark.parametrize("mutation", ["disable", "demote", "delete"])
def test_shadowed_named_admin_cannot_keep_last_usable_admin_guard_open(local, mutation):
    current = local.create("current", "fixture-password", "admin")
    shadowed = local.create("backup", "fixture-password", "admin")
    # The host disabled its recovery login and reserved the other named login.
    users = auth.load_users()
    users["admin"]["disabled"] = True
    users["BACKUP"] = {"username":"BACKUP", "hashed_password":auth.get_password_hash("retired"), "disabled":True}
    auth.save_users(users)
    assert local.verify(shadowed.username, "fixture-password") is None
    operation = {"disable":lambda: local.set_disabled(current.id, True),
                 "demote":lambda: local.update(current.id, role="viewer"),
                 "delete":lambda: local.delete(current.id)}[mutation]
    with pytest.raises(ValueError, match="Keep at least one enabled administrator"):
        operation()
    assert local.verify(current.username, "fixture-password") == current


@pytest.mark.parametrize("entry", [None, {"username":"admin", "hashed_password":""},
    {"username":"admin", "disabled": True, "hashed_password":"existing-hash"}])
def test_recovery_row_reports_unavailable_host_login(local, entry):
    auth.save_users({"admin":entry} if entry else {})
    assert local.get("recovery").disabled
    assert local.list()[0].disabled


@pytest.mark.parametrize('name',['admin','rEcOvErY','system','assistant','gateway','external','migration','u:one','aa','1agent','A'*65,'Résumé','team member'])
def test_new_account_names_have_a_bounded_unambiguous_format(local,name):
    from pathlib import Path
    Path(auth.USERS_PATH).unlink()
    with pytest.raises(ValueError):local.create(name,'long-fixture-password','viewer')


def test_password_policy_applies_to_create_and_reset_but_not_existing_login(local):
    account=local.create('desk-1','long-fixture-password','viewer')
    with pytest.raises(ValueError):local.set_password(account.id,'short')
    with pytest.raises(ValueError):local.create('desk-2','short','viewer')
    with local.transaction() as db:db.execute('UPDATE accounts SET password_hash=? WHERE id=?',(auth.get_password_hash('old'),account.id))
    assert local.verify('desk-1','old').id==account.id
