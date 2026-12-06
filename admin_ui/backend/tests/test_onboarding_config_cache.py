"""Metadata cache isolation, concurrent readers and changing-file observations."""
import copy
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event, Lock

import pytest
import yaml

from api import config
from services import onboarding
from test_onboarding_effective_config_reads import documents, write_documents


@pytest.fixture(autouse=True)
def cold_cache(monkeypatch):
    monkeypatch.setattr(onboarding, "_effective_config_cache", None, raising=False)


def test_unchanged_documents_are_not_reparsed_and_results_are_independent(documents, monkeypatch):
    write_documents(documents, "nested: {answer: 1}\n", "other: true\n")
    original = config._safe_load_no_duplicates
    calls = []

    def observed(content):
        calls.append(content)
        return original(content)

    monkeypatch.setattr(config, "_safe_load_no_duplicates", observed)
    first = onboarding.effective_config()
    first["nested"]["answer"] = 99
    assert onboarding.effective_config() == {"nested": {"answer": 1}, "other": True}
    assert len(calls) == 2


def test_changed_invalid_override_never_returns_prior_cached_config(documents):
    base, local = documents
    write_documents(documents, "answer: 1\n", "answer: 2\n")
    assert onboarding.effective_config() == {"answer": 2}
    local.write_text("answer: [\n")
    for _ in range(2):
        with pytest.raises(yaml.YAMLError):
            onboarding.effective_config()
    local.write_text("answer: 3\n")
    assert onboarding.effective_config() == {"answer": 3}
    base.unlink()
    assert onboarding.effective_config() == {}
    local.write_text("answer: first\nanswer: second\n")
    with pytest.raises(yaml.YAMLError):
        onboarding.effective_config()


def test_changed_unreadable_document_cannot_use_the_old_cache(documents, monkeypatch):
    base, _ = documents
    write_documents(documents, "answer: 1\n", None)
    assert onboarding.effective_config() == {"answer": 1}
    base.write_text("answer: 2\n")
    original = Path.open

    def unreadable(path, *args, **kwargs):
        if path == base:
            raise PermissionError("synthetic changed file")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", unreadable)
    with pytest.raises(PermissionError):
        onboarding.effective_config()


def test_concurrent_cold_callers_share_one_parse_and_receive_independent_copies(documents, monkeypatch):
    write_documents(documents, "nested: {answer: 1}\n", "other: true\n")
    original = config._safe_load_no_duplicates
    entered, release = Event(), Event()
    lock = Lock()
    calls = []

    def observed(content):
        with lock:
            calls.append(content)
        entered.set()
        assert release.wait(5)
        return original(content)

    monkeypatch.setattr(config, "_safe_load_no_duplicates", observed)
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(onboarding.effective_config) for _ in range(8)]
        assert entered.wait(5)
        release.set()
        values = [future.result(timeout=5) for future in futures]
    assert len(calls) == 2
    assert len({id(value) for value in values}) == 8
    values[0]["nested"]["answer"] = 99
    assert all(value["nested"]["answer"] == 1 for value in values[1:])
    assert onboarding.effective_config()["nested"]["answer"] == 1


def test_cache_hit_is_rechecked_after_copy_before_return(documents, monkeypatch):
    base, _ = documents
    write_documents(documents, "answer: 1\n", None)
    assert onboarding.effective_config() == {"answer": 1}
    changed = False

    def changed_during_copy(value):
        nonlocal changed
        result = copy.deepcopy(value)
        if not changed:
            changed = True
            base.write_text("answer: 2\n")
        return result

    monkeypatch.setattr(onboarding, "deepcopy", changed_during_copy, raising=False)
    assert onboarding.effective_config() == {"answer": 2}


@pytest.mark.parametrize("initial", ["answer: 1\n", "answer: [\n"])
def test_edit_during_validation_is_retried_without_publishing_old_config(documents, monkeypatch, initial):
    base, _ = documents
    write_documents(documents, initial, None)
    original = config._safe_load_no_duplicates
    changed = False

    def edited(content):
        nonlocal changed
        if not changed:
            changed = True
            base.write_text("answer: 2\n")
        return original(content)

    monkeypatch.setattr(config, "_safe_load_no_duplicates", edited)
    assert onboarding.effective_config() == {"answer": 2}
    assert onboarding.effective_config() == {"answer": 2}


@pytest.mark.parametrize("continuous", [False, True])
def test_symlink_aba_cannot_cache_a_different_open_file(documents, monkeypatch, continuous):
    base, _ = documents
    original_file, alternate_file = base.with_name("original.yaml"), base.with_name("alternate.yaml")
    original_file.write_text("answer: original\n")
    alternate_file.write_text("answer: alternate\n")
    base.symlink_to(original_file)
    original_open = Path.open
    swaps = 0

    def swapped_open(path, *args, **kwargs):
        nonlocal swaps
        if path == base and (continuous or swaps == 0):
            swaps += 1
            base.unlink()
            base.symlink_to(alternate_file)
            try:
                stream = original_open(path, *args, **kwargs)
            finally:
                base.unlink()
                base.symlink_to(original_file)
            return stream
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", swapped_open)
    if continuous:
        with pytest.raises(OSError, match="changed"):
            onboarding.effective_config()
        assert swaps == 3
    else:
        assert onboarding.effective_config() == {"answer": "original"}
        assert onboarding.effective_config() == {"answer": "original"}
