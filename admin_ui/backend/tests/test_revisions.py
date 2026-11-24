from concurrent.futures import ThreadPoolExecutor

import pytest

from services.revisions import Actor, RevisionStore


ACTOR = Actor("fixture-user", "user")
SECRET = {"secret": True}
MISSING = {"missing": True}
CHANGE = {"path": "providers.demo.api_key", "before": MISSING, "after": SECRET}
INVERSE = {"path": CHANGE["path"], "before": SECRET, "after": MISSING}


def begin(store, target="yaml", **extra):
    fields = dict(target=target, actor=ACTOR, summary="Updated configuration", changes=[CHANGE],
                  inverse=[INVERSE], base_hash="old", new_hash="new", has_secret_change=True)
    return store.begin(**{**fields, **extra})


def test_pending_then_committed_revision_is_immutable_and_redacted(tmp_path):
    store = RevisionStore(tmp_path / "history.db")
    rev = begin(store)
    row = store.get(rev)
    assert row.state == "pending" and row.actor_id == ACTOR.id
    assert store.last_committed("yaml") is None
    store.commit(rev)
    assert store.last_committed("yaml").changes == [CHANGE]
    assert store.get(rev).inverse == [INVERSE]
    store.commit(rev)
    with pytest.raises(ValueError):
        store.fail(rev, "late failure")
    assert store.get(rev).state == "committed"


@pytest.mark.parametrize("field", ["changes", "inverse"])
def test_unredacted_inputs_fail_before_persistence(tmp_path, field):
    store = RevisionStore(tmp_path / "history.db")
    with pytest.raises(ValueError, match="unredacted secret"):
        begin(store, **{field: [{**CHANGE, "after": "generated-private-value"}]})
    assert store.list() == []
    assert b"generated-private-value" not in (tmp_path / "history.db").read_bytes()


def test_newest_first_pagination_target_and_committed_filter(tmp_path):
    store = RevisionStore(tmp_path / "history.db")
    first = begin(store)
    store.commit(first)
    other = begin(store, "env")
    last = begin(store)
    store.fail(last, "write failed")
    assert [r.rev for r in store.list(target="yaml")] == [last, first]
    assert [r.rev for r in store.list(limit=1, before=last)] == [other]
    assert [r.rev for r in store.list(limit=1, state="committed")] == [first]
    assert store.last_committed("yaml").rev == first
    assert store.get(last).fail_reason == "write failed"


@pytest.mark.parametrize(("observed", "state", "reason"), [
    ("new", "committed", None), ("old", "failed", "write did not take effect"),
    ("unrelated", "failed", "unknown file state"), (None, "failed", "unknown file state"),
])
def test_restart_reconciles_pending_from_target_hash(tmp_path, observed, state, reason):
    path = tmp_path / "history.db"
    rev = begin(RevisionStore(path))
    restarted = RevisionStore(path)
    assert restarted.reconcile_pending(lambda target: observed) == [rev]
    assert (restarted.get(rev).state, restarted.get(rev).fail_reason) == (state, reason)
    assert restarted.reconcile_pending(lambda _: observed) == []


def test_concurrent_initialization_and_begin_allocate_distinct_revisions(tmp_path):
    path = tmp_path / "history.db"
    with ThreadPoolExecutor(max_workers=2) as pool:
        revisions = list(pool.map(lambda target: begin(RevisionStore(path), target), ["yaml", "env"]))
    assert sorted(revisions) == [1, 2]


def test_revision_database_is_private_on_creation_and_reopen(tmp_path):
    path = tmp_path / "history.db"
    RevisionStore(path)
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    RevisionStore(path)
    assert path.stat().st_mode & 0o777 == 0o600


def test_first_key_published_between_stat_and_private_state_check_is_reused(tmp_path, monkeypatch):
    from services import journal_rekey
    from src.core.revision_privacy import _installation_key_and_identity
    store=RevisionStore(tmp_path/'journal.db')
    published=[]
    def other_worker_committed(path):
        published.append(_installation_key_and_identity(path)[0])
        return True
    monkeypatch.setattr(journal_rekey, 'contains_private_state', other_worker_committed)
    assert store.privacy_key == published[0]
