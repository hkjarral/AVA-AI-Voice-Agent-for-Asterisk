"""Strict effective-config semantics and bounded per-call document work."""
import builtins
from collections import Counter
import io
import json
import os
from pathlib import Path

import pytest
import yaml

import settings
from api import config as config_api
from services import onboarding


@pytest.fixture
def documents(tmp_path, monkeypatch):
    base = tmp_path / "ai-agent.yaml"
    local = tmp_path / "ai-agent.local.yaml"
    monkeypatch.setattr(settings, "CONFIG_PATH", str(base))
    monkeypatch.setattr(settings, "LOCAL_CONFIG_PATH", str(local))
    return base, local


def write_documents(paths, base, local):
    for path, content in zip(paths, (base, local)):
        if content is not None:
            path.write_text(content)


@pytest.mark.parametrize("base,local,expected", [
    (None, None, {}),
    ("", None, {}),
    ("null\n", None, {}),
    ("answer: 1\n", None, {"answer": 1}),
    (None, "orphan: true\n", {}),
    ("", "answer: 2\n", {"answer": 2}),
    ("answer: 1\n", "", {"answer": 1}),
    ("answer: 1\n", "null\n", {"answer": 1}),
    ("nested: {keep: true, remove: old, values: [1, 2]}\n",
     "nested: {remove: null, values: [3], added: new}\n",
     {"nested": {"keep": True, "values": [3], "added": "new"}}),
])
def test_existing_merge_and_missing_document_semantics(documents, base, local, expected):
    write_documents(documents, base, local)
    assert onboarding.effective_config() == expected
    assert onboarding.effective_config() == config_api._read_merged_config_dict()


@pytest.mark.parametrize("content", ["[]\n", "- list\n", "scalar\n", "false\n", "123\n"])
@pytest.mark.parametrize("target", ["base", "local", "orphan"])
def test_nonmapping_documents_fail_closed(documents, content, target):
    base, local = documents
    if target != "orphan":
        base.write_text("answer: 1\n")
    (base if target == "base" else local).write_text(content)
    with pytest.raises(ValueError, match="Configuration must be a YAML mapping"):
        onboarding.effective_config()


@pytest.mark.parametrize("content", [
    "mapping: [\n",
    "answer: first\nanswer: second\n",
    "nested:\n  duplicate: first\n  duplicate: second\n",
    "recursive: &recursive\n  self: *recursive\n",
])
@pytest.mark.parametrize("target", ["base", "local", "orphan"])
def test_malformed_duplicate_and_recursive_documents_are_rejected(documents, content, target):
    base, local = documents
    if target != "orphan":
        base.write_text("answer: 1\n")
    (base if target == "base" else local).write_text(content)
    with pytest.raises(yaml.YAMLError):
        onboarding.effective_config()


@pytest.mark.parametrize("failure", [PermissionError, FileNotFoundError])
def test_override_read_failure_cannot_fall_back_to_base(documents, monkeypatch, failure):
    base, local = documents
    write_documents(documents, "answer: 1\n", "answer: 2\n")
    original = io.open

    def fail_local(path, *args, **kwargs):
        if Path(path) == local:
            raise failure("synthetic unreadable override")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(io, "open", fail_local)
    with pytest.raises(failure):
        onboarding.effective_config()


def test_edits_replacements_deletions_and_return_mutation_are_immediate(documents):
    base, local = documents
    write_documents(documents, "nested: {answer: 1}\n", "nested: {answer: 2}\n")
    first = onboarding.effective_config()
    first["nested"]["answer"] = 99
    assert onboarding.effective_config()["nested"]["answer"] == 2
    before = local.stat()
    local.write_text("nested: {answer: 3}\n")
    os.utime(local, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert onboarding.effective_config()["nested"]["answer"] == 3
    replacement = local.with_suffix(".replacement")
    replacement.write_text("nested: {answer: 4}\n")
    replacement.replace(local)
    assert onboarding.effective_config()["nested"]["answer"] == 4
    local.unlink()
    assert onboarding.effective_config()["nested"]["answer"] == 1
    base.unlink()
    local.write_text("nested: {answer: 5}\n")
    assert onboarding.effective_config() == {}


def test_environment_placeholders_remain_unexpanded(documents, monkeypatch):
    write_documents(documents, "key: ${S11_SYNTHETIC_KEY}\n", "other: $S11_SYNTHETIC_KEY\n")
    monkeypatch.setenv("S11_SYNTHETIC_KEY", "synthetic-value-must-not-be-substituted")
    assert onboarding.effective_config() == {
        "key": "${S11_SYNTHETIC_KEY}", "other": "$S11_SYNTHETIC_KEY"}


CONFIG_ROOT = Path(__file__).resolve().parents[3] / "config"
PUBLIC_CONFIGS = sorted(CONFIG_ROOT.glob("ai-agent.golden-*.yaml")) + [CONFIG_ROOT / "ai-agent.example.yaml"]


@pytest.mark.parametrize("path", PUBLIC_CONFIGS, ids=lambda path: path.name)
def test_public_config_and_catalog_payloads_match_canonical_merge(documents, monkeypatch, path):
    from services import dashboard

    original = path.read_bytes()
    base, local = documents
    base.write_bytes(original)
    local.write_text("asterisk: {app_name: s11-synthetic}\n")
    reference = config_api._read_merged_config_dict()
    actual = onboarding.effective_config()
    assert actual == reference
    roster = [{"slug": "synthetic", "display_name": "Synthetic", "is_active": 1,
               "provider": reference.get("default_provider"),
               "extra_json": json.dumps({"pipeline": reference["active_pipeline"]})
               if reference.get("active_pipeline") else None}]
    monkeypatch.setattr(dashboard, "_roster", lambda: roster)
    monkeypatch.setattr(dashboard, "effective_config", lambda: reference)
    expected_catalog = dashboard.topology_catalog()
    monkeypatch.setattr(dashboard, "effective_config", lambda: actual)
    actual_catalog = dashboard.topology_catalog()
    expected_catalog.pop("observed_at")
    actual_catalog.pop("observed_at")
    assert actual_catalog["state"] == "ready"
    assert actual_catalog == expected_catalog
    assert path.read_bytes() == original


@pytest.mark.parametrize("has_local", [False, True])
def test_existing_documents_are_read_and_validated_once(documents, monkeypatch, has_local):
    base, local = documents
    write_documents(documents, "answer: 1\n", "answer: 2\n" if has_local else None)
    paths = {base, local}
    reads = Counter()
    original_builtin, original_io = builtins.open, io.open

    def count_open(original):
        def opened(path, *args, **kwargs):
            if isinstance(path, (str, os.PathLike)) and Path(path) in paths:
                mode = args[0] if args else kwargs.get("mode", "r")
                if "r" in mode:
                    reads[Path(path)] += 1
            return original(path, *args, **kwargs)
        return opened

    monkeypatch.setattr(builtins, "open", count_open(original_builtin))
    monkeypatch.setattr(io, "open", count_open(original_io))
    original_load = config_api._safe_load_no_duplicates
    validations = []

    def validated(content):
        validations.append(content)
        return original_load(content)

    monkeypatch.setattr(config_api, "_safe_load_no_duplicates", validated)
    assert onboarding.effective_config() == {"answer": 2 if has_local else 1}
    assert reads == Counter({base: 1, **({local: 1} if has_local else {})})
    assert len(validations) == (2 if has_local else 1)
