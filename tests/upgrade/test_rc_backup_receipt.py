"""Host completion records: synthetic files and existing offline backup adapter only."""
import hashlib
import importlib
import io
import json
import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from scripts.upgrade_recovery import backup, common
from test_rc_backup import Runtime, installation


def receipt_module():
    return importlib.import_module("scripts.upgrade_recovery.backup_receipt")


def _publish(module, root, value):
    data = (root / "data").stat()
    return module.publish(root, value, data_witness={
        "uid": data.st_uid, "gid": data.st_gid, "mode": stat.S_IMODE(data.st_mode)})


def test_completion_publication_follows_final_verification_and_resumption(tmp_path, monkeypatch):
    install = installation(tmp_path)
    runtime = Runtime(install)
    events = []
    original = common.verify_snapshot

    def verify(target):
        assert runtime.calls[-1] == "verify_resumed"
        result = original(target)
        events.append("verified")
        return result

    def publish(root, target, result, **facts):
        assert root == install and target == tmp_path / "copy"
        assert result["complete"] is True and runtime.running == {"admin_ui", "ai_engine"}
        assert facts["runtime"] is runtime and facts["inventory"]
        assert facts["resumed_at"] <= facts["verified_at"]
        events.append("published")

    monkeypatch.setattr(common, "verify_snapshot", verify)
    monkeypatch.setattr(backup, "publish_completion_receipt", publish, raising=False)
    answers = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    backup.run(str(install), str(tmp_path / "copy"), apply=True, runtime=runtime,
               interactive=True, prompt=lambda _: next(answers))
    assert events == ["verified", "published"]


@pytest.mark.parametrize("failure", ["dry_run", "copy", "resume", "verification"])
def test_no_completion_record_for_non_success(tmp_path, monkeypatch, failure):
    install = installation(tmp_path)
    runtime = Runtime(install, fail_copy=failure == "copy")
    calls = []
    monkeypatch.setattr(backup, "publish_completion_receipt", lambda *a, **k: calls.append(1), raising=False)
    if failure == "resume":
        monkeypatch.setattr(runtime, "verify_resumed", lambda _: (_ for _ in ()).throw(OSError("synthetic resume refusal")))
    if failure == "verification":
        monkeypatch.setattr(common, "verify_snapshot", lambda _: (_ for _ in ()).throw(common.Refused("synthetic verification refusal")))
    answers = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    if failure == "dry_run":
        backup.run(str(install), str(tmp_path / "copy"), runtime=runtime)
    else:
        with pytest.raises(common.Refused):
            backup.run(str(install), str(tmp_path / "copy"), apply=True, runtime=runtime,
                       interactive=True, prompt=lambda _: next(answers))
    assert calls == []
    assert not (install / "data/upgrade-prep/backup-receipts").exists()


def test_publication_failure_preserves_verified_copy_and_never_retries(tmp_path, monkeypatch, capsys):
    install = installation(tmp_path)
    runtime = Runtime(install)
    calls = []

    def unavailable(*args, **kwargs):
        calls.append(1)
        raise OSError("synthetic record failure")

    monkeypatch.setattr(backup, "publish_completion_receipt", unavailable, raising=False)
    answers = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    target = tmp_path / "copy"
    result = backup.run(str(install), str(target), apply=True, runtime=runtime,
                        interactive=True, prompt=lambda _: next(answers))
    assert calls == [1] and result["complete"] is True
    assert runtime.calls.count("stop") == runtime.calls.count("resume") == 1
    assert common.verify_snapshot(target)["complete"] is True
    assert "backup was verified" in capsys.readouterr().err.lower()
    assert runtime.running == {"admin_ui", "ai_engine"}


def sample_receipt(root):
    module = receipt_module()
    return {
        "schema_version": 1, "kind": "ava_backup_completion", "backup_id": "a" * 32,
        "install_path": str(root), "backup_path": str(root.parent / "private-copy"),
        "source_commit": "b" * 40,
        "tool": {"release": "v8.0.0-rc.1", "commit": "c" * 40,
                 "modules_sha256": {name: "d" * 64 for name in module.TOOL_FILES}},
        "completed_at": "2026-01-02T03:04:07+00:00", "verified_at": "2026-01-02T03:04:06+00:00",
        "resumed_at": "2026-01-02T03:04:05+00:00",
        "hashes": {"manifest": "e" * 64, "inventory": "f" * 64, "image_archive": "1" * 64,
                   "operator_summary": "2" * 64, "volumes": {}},
        "selection": {"daemon_id": "fixture", "project": "fixture", "ordered_compose_files": ["docker-compose.yml"],
                      "ordered_environment_files": [".env"], "selection_sha256": "3" * 64,
                      "prior_runtime_sha256": "4" * 64},
        "configuration": {"profile": "prep_config_generation_v1", "files_count": 2, "sha256": "5" * 64},
        "issuer": {"host_uid": os.geteuid(), "host_gid": os.getegid(), "reader_namespace_uid": 1000,
                   "profile": "qualified_distinct_uid"},
        "verification": "succeeded", "resumption": "succeeded",
    }


@pytest.mark.parametrize("mask", [0o077, 0o022])
def test_receipt_modes_ignore_umask_without_changing_private_backup(tmp_path, mask):
    module = receipt_module()
    root = tmp_path / "install"
    (root / "data/upgrade-prep").mkdir(parents=True)
    private = tmp_path / "private-copy"
    private.mkdir(mode=0o700)
    protected = private / "private"
    protected.write_bytes(b"synthetic private bytes")
    protected.chmod(0o600)
    before = (private.stat().st_mode, protected.stat().st_mode, protected.read_bytes())
    previous = os.umask(mask)
    try:
        path = _publish(module, root, sample_receipt(root))
        actual = os.umask(mask)
        assert actual == mask
    finally:
        os.umask(previous)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert path.stat().st_uid == os.geteuid() and path.stat().st_nlink == 1
    assert before == (private.stat().st_mode, protected.stat().st_mode, protected.read_bytes())


def test_existing_unsafe_directory_and_receipt_are_never_repaired_or_overwritten(tmp_path):
    module = receipt_module()
    root = tmp_path / "install"
    directory = root / "data/upgrade-prep/backup-receipts"
    directory.mkdir(parents=True)
    directory.chmod(0o777)
    with pytest.raises(module.Unavailable):
        _publish(module, root, sample_receipt(root))
    assert stat.S_IMODE(directory.stat().st_mode) == 0o777
    directory.chmod(0o755)
    path = _publish(module, root, sample_receipt(root))
    before = path.read_bytes(), path.stat().st_ino
    with pytest.raises(module.Unavailable):
        _publish(module, root, sample_receipt(root))
    assert before == (path.read_bytes(), path.stat().st_ino)


@pytest.mark.parametrize("shared", ["data", "upgrade-prep"])
def test_standard_shared_ancestor_permissions_remain_unchanged(tmp_path, shared):
    module = receipt_module()
    root = tmp_path / "install"
    parent = root / "data"
    if shared == "upgrade-prep": parent = parent / shared
    parent.mkdir(parents=True)
    parent.chmod(0o2775)
    (root / "data/upgrade-prep").mkdir(exist_ok=True)
    before = (parent.stat().st_ino, parent.stat().st_mode, parent.stat().st_uid, parent.stat().st_gid)
    path = _publish(module, root, sample_receipt(root))
    assert before == (parent.stat().st_ino, parent.stat().st_mode, parent.stat().st_uid, parent.stat().st_gid)
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o755
    assert stat.S_IMODE(path.stat().st_mode) == 0o644


@pytest.mark.parametrize("change", ["unknown", "large", "false_result", "dates", "future", "extra_module"])
def test_receipt_shape_bounds_and_success_claims_are_closed(tmp_path, change):
    module = receipt_module()
    root = tmp_path / "install"
    (root / "data/upgrade-prep").mkdir(parents=True)
    payload = sample_receipt(root)
    if change == "unknown": payload["unexpected"] = "synthetic"
    elif change == "large": payload["backup_path"] = "/" + "x" * 16384
    elif change == "false_result": payload["verification"] = "failed"
    elif change == "dates": payload["resumed_at"] = "2027-01-02T03:04:05+00:00"
    elif change == "future":
        for name in ("resumed_at", "verified_at", "completed_at"):
            payload[name] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    else: payload["tool"]["modules_sha256"]["unexpected.py"] = "0" * 64
    with pytest.raises(module.Unavailable): _publish(module, root, payload)
    assert not (root / "data/upgrade-prep/backup-receipts").exists()


def test_tool_identity_binds_both_launchers_and_complete_executing_closure(tmp_path):
    module = receipt_module()
    hashes = {}
    for name in module.TOOL_FILES:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("synthetic " + name).encode())
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    value = {"schema_version": 1, "release": "v8.0.0-rc.1", "commit": "a" * 40, "modules_sha256": hashes}
    (tmp_path / "tool-identity.json").write_text(json.dumps(value))
    assert module.load_tool_identity(tmp_path) == {k: v for k, v in value.items() if k != "schema_version"}
    (tmp_path / "scripts/ava-restore-7x.sh").write_bytes(b"changed synthetic launcher")
    with pytest.raises(module.Unavailable): module.load_tool_identity(tmp_path)


def test_real_success_publishes_closed_nonsecret_receipt_from_actual_saved_proof(tmp_path, monkeypatch):
    module = receipt_module()
    install = installation(tmp_path)
    (install / "data/upgrade-prep").mkdir()
    runtime = Runtime(install)
    tool = sample_receipt(install)["tool"]
    monkeypatch.setattr(module, "load_tool_identity", lambda _: tool)
    runtime.receipt_issuer = lambda _: sample_receipt(install)["issuer"]
    answers = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    target = tmp_path / "copy"
    result = backup.run(str(install), str(target), apply=True, runtime=runtime,
                        interactive=True, prompt=lambda _: next(answers))
    files = list((install / "data/upgrade-prep/backup-receipts").glob("*.json"))
    assert len(files) == 1
    raw = files[0].read_bytes()
    value = json.loads(raw)
    assert module.validate(value) == raw and len(raw) <= 16384
    assert value["hashes"]["manifest"] == common.digest(target / "recovery.json")
    assert value["hashes"]["inventory"] == result["inventory_sha256"]
    assert value["hashes"]["image_archive"] == result["image_archive_sha256"]
    assert value["resumed_at"] <= value["verified_at"] <= value["completed_at"]
    assert value["backup_id"] == files[0].stem and value["source_commit"] == result["installation"]["source_sha"]
    assert "SYNTHETIC_ONLY=yes" not in raw.decode() and "sqlite" not in value
    assert common.verify_snapshot(target)["complete"] is True
    assert runtime.calls.count("stop") == runtime.calls.count("resume") == 1


def test_configuration_generation_changes_only_for_relevant_files_and_absence(tmp_path):
    module = receipt_module()
    root = tmp_path / "install"
    (root / "config").mkdir(parents=True)
    (root / "config/ai-agent.yaml").write_text("default_provider: local\n")
    (root / "data").mkdir()
    (root / "data/history.db").write_bytes(b"synthetic history")
    selection = {"ordered_compose_files": ["docker-compose.yml"], "ordered_environment_files": []}
    read = lambda: module.configuration_binding(common.tree_inventory(root), selection)
    before = read()
    (root / "data/history.db").write_bytes(b"ordinary history growth")
    assert read() == before
    (root / "config/ai-agent.local.yaml").write_text("{}\n")
    assert read() != before
    with_local = read()
    (root / "config/ai-agent.yaml").write_text("default_provider: other\n")
    assert read() != with_local
    (root / "config/link").symlink_to("ai-agent.yaml")
    with pytest.raises(module.Unavailable): read()


def test_partial_publication_removes_only_its_new_record(tmp_path, monkeypatch):
    module = receipt_module()
    root = tmp_path / "install"
    (root / "data/upgrade-prep").mkdir(parents=True)
    original = module.os.write
    calls = []
    def broken(fd, raw):
        calls.append(1)
        if len(calls) == 1: return original(fd, raw[:10])
        raise OSError("synthetic write refusal")
    monkeypatch.setattr(module.os, "write", broken)
    with pytest.raises(module.Unavailable): _publish(module, root, sample_receipt(root))
    assert len(calls) == 2
    assert list((root / "data/upgrade-prep/backup-receipts").iterdir()) == []


def test_interrupted_publication_removes_its_partial_record(tmp_path, monkeypatch):
    module = receipt_module()
    root = tmp_path / "install"
    (root / "data/upgrade-prep").mkdir(parents=True)
    def interrupt(fd, raw):
        raise KeyboardInterrupt
    monkeypatch.setattr(module.os, "write", interrupt)
    with pytest.raises(KeyboardInterrupt): _publish(module, root, sample_receipt(root))
    assert list((root / "data/upgrade-prep/backup-receipts").iterdir()) == []


@pytest.mark.parametrize("stage", ["file_fsync", "mode", "directory_fsync"])
def test_finalization_failure_cleans_only_fresh_file_and_preserves_backup(tmp_path, monkeypatch, stage):
    module = receipt_module()
    root = tmp_path / "install"
    (root / "data/upgrade-prep").mkdir(parents=True)
    private = tmp_path / "private-copy"
    private.mkdir(mode=0o700)
    (private / "keep").write_bytes(b"synthetic private copy")
    record = root / "data/upgrade-prep/backup-receipts" / ("a" * 32 + ".json")
    sync, mode = module.os.fsync, module.os.fchmod
    def fail_sync(fd):
        info = module.os.fstat(fd)
        if stage == "file_fsync" and stat.S_ISREG(info.st_mode) and info.st_size:
            raise OSError("synthetic file sync failure")
        if (stage == "directory_fsync" and stat.S_ISDIR(info.st_mode) and record.exists()
                and stat.S_IMODE(record.stat().st_mode) == 0o644):
            raise OSError("synthetic directory sync failure")
        return sync(fd)
    def fail_mode(fd, value):
        if stage == "mode" and value == 0o644: raise OSError("synthetic mode failure")
        return mode(fd, value)
    monkeypatch.setattr(module.os, "fsync", fail_sync)
    monkeypatch.setattr(module.os, "fchmod", fail_mode)
    with pytest.raises(module.Unavailable): _publish(module, root, sample_receipt(root))
    assert not record.exists()
    assert stat.S_IMODE(private.stat().st_mode) == 0o700
    assert (private / "keep").read_bytes() == b"synthetic private copy"


@pytest.mark.parametrize("link", ["directory", "file", "hardlink"])
def test_linked_record_paths_never_touch_external_or_existing_files(tmp_path, link):
    module = receipt_module()
    root = tmp_path / "install"
    records = root / "data/upgrade-prep/backup-receipts"
    outside = tmp_path / "outside"
    outside.mkdir()
    target = outside / ("a" * 32 + ".json")
    target.write_bytes(b"synthetic existing content")
    if link == "directory":
        records.parent.mkdir(parents=True)
        records.symlink_to(outside, target_is_directory=True)
    else:
        records.mkdir(parents=True)
        if link == "file": (records / target.name).symlink_to(target)
        else: os.link(target, records / target.name)
    before = target.read_bytes(), target.stat().st_ino, target.stat().st_mode
    with pytest.raises(module.Unavailable): _publish(module, root, sample_receipt(root))
    assert before == (target.read_bytes(), target.stat().st_ino, target.stat().st_mode)


@pytest.mark.parametrize("ancestor", ["data", "upgrade-prep"])
def test_shared_ancestor_replacement_does_not_redirect_or_certify_publication(tmp_path, monkeypatch, ancestor):
    module = receipt_module()
    root = tmp_path / "install"
    parent = root / "data"
    if ancestor == "upgrade-prep": parent = parent / ancestor
    parent.mkdir(parents=True)
    parent.chmod(0o2775)
    (root / "data/upgrade-prep").mkdir(exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_bytes(b"synthetic existing file")
    moved = tmp_path / "moved"
    write = module.os.write
    changed = []
    def replace(fd, raw):
        if not changed:
            parent.rename(moved)
            parent.symlink_to(outside, target_is_directory=True)
            changed.append(True)
        return write(fd, raw)
    monkeypatch.setattr(module.os, "write", replace)
    with pytest.raises(module.Unavailable): _publish(module, root, sample_receipt(root))
    assert parent.is_symlink() and (outside / "keep").read_bytes() == b"synthetic existing file"
    assert list(outside.iterdir()) == [outside / "keep"]
    records = moved / ("upgrade-prep/backup-receipts" if ancestor == "data" else "backup-receipts")
    assert list(records.iterdir()) == []


def test_receipt_publication_rechecks_verified_source_data_metadata(tmp_path, monkeypatch, capsys):
    module = receipt_module()
    install = installation(tmp_path)
    runtime = Runtime(install)
    monkeypatch.setattr(module, "load_tool_identity", lambda _: sample_receipt(install)["tool"])
    runtime.receipt_issuer = lambda _: sample_receipt(install)["issuer"]
    verify = common.verify_snapshot
    def changed(target):
        result = verify(target)
        (install / "data").chmod(0o700)
        return result
    monkeypatch.setattr(common, "verify_snapshot", changed)
    answers = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    result = backup.run(str(install), str(tmp_path / "copy"), apply=True, runtime=runtime,
                        interactive=True, prompt=lambda _: next(answers))
    assert result["complete"] is True and runtime.calls.count("resume") == 1
    assert not (install / "data/upgrade-prep/backup-receipts").exists()
    assert "verification record is unavailable" in capsys.readouterr().err


@pytest.mark.parametrize("mapping,host,admin,expected", [
    ("0 0 4294967295\n", 0, 1000, "qualified_distinct_uid"),
    ("0 501 1\n1 524288 65536\n", 501, 525287, "qualified_distinct_uid"),
    ("0 524288 1000\n1000 501 1\n1001 525288 64535\n", 501, 501, "operator_trusted_same_uid"),
])
def test_actual_numeric_mapping_not_rootless_label_controls_provenance(mapping, host, admin, expected):
    module = receipt_module()
    result = module.issuer_from_maps(host, host, admin, admin, mapping, mapping)
    assert result == {"host_uid": host, "host_gid": host, "reader_namespace_uid": 1000, "profile": expected}


@pytest.mark.parametrize("mapping", ["", "0 0 0\n", "0 0 4294967297\n", "0 0 1001\n1001 1000 1\n", "invalid"])
def test_unproved_uid_map_never_guesses_a_provenance_profile(mapping):
    module = receipt_module()
    with pytest.raises(module.Unavailable): module.issuer_from_maps(0, 0, 1000, 1000, mapping, mapping)


@pytest.mark.parametrize("change", [None, "mount", "restart", "daemon", "pid_namespace"])
def test_actual_runtime_uid_proof_uses_fixed_proc_and_rechecks_selection(tmp_path, monkeypatch, change):
    install = installation(tmp_path)
    fixture = Runtime(install)
    plan = fixture.observe(install)
    row = next(item for item in plan["services"] if item["name"] == "admin_ui")
    inspected = {"Id": row["container_id"], "Image": row["image_id"], "RestartCount": 0,
        "State": {"Running": True, "Pid": 4242, "StartedAt": "synthetic-start"},
        "Config": {"Labels": {"com.docker.compose.service": "admin_ui",
                              "com.docker.compose.project": plan["installation"]["project"]}},
        "Mounts": [{"Type": "bind", "Source": str(install), "Destination": "/app/project"}]}
    if change == "mount": inspected["Mounts"][0]["Source"] = str(tmp_path)
    calls = []
    def docker(*args):
        calls.append(args)
        if args == ("info", "--format", "{{json .}}"):
            return {"ID": "different" if change == "daemon" else plan["installation"]["daemon_id"]}
        assert args == ("inspect", row["container_id"])
        value = json.loads(json.dumps(inspected))
        if len(calls) > 1 and change == "restart": value["State"]["Pid"] += 1
        return [value]
    reads = []
    def proc(path, *args, **kwargs):
        reads.append(path)
        assert path in ("/proc/4242/status", "/proc/4242/uid_map", "/proc/4242/gid_map")
        return io.StringIO("Uid:\t1000 1000 1000 1000\nGid:\t1000 1000 1000 1000\n" if path.endswith("status") else "0 0 4294967295\n")
    runtime = backup.Runtime()
    runtime._daemon_pid = 4241
    original_readlink = backup.os.readlink
    def readlink(path, *args, **kwargs):
        if path == "/proc/self/ns/pid": return "pid:[1]"
        if path == "/proc/4241/ns/pid": return "pid:[2]" if change == "pid_namespace" else "pid:[1]"
        return original_readlink(path, *args, **kwargs)
    monkeypatch.setattr(runtime, "docker_json", docker)
    monkeypatch.setattr(backup.os, "readlink", readlink)
    monkeypatch.setattr(backup, "open", proc, raising=False)
    monkeypatch.setattr(backup.sys, "platform", "linux")
    if change:
        with pytest.raises(receipt_module().Unavailable): runtime.receipt_issuer(plan)
        if change in ("mount", "pid_namespace"): assert reads == []
    else:
        assert runtime.receipt_issuer(plan)["reader_namespace_uid"] == 1000
        assert len(reads) == 3 and calls[-1] == ("info", "--format", "{{json .}}")


@pytest.mark.parametrize("group_writer", [False, True])
def test_missing_prepare_parent_is_never_created(tmp_path, monkeypatch, group_writer):
    module = receipt_module()
    root = tmp_path / "install"
    (root / "data").mkdir(parents=True)
    (root / "data").chmod(0o2775)
    original = module._directory
    chowns = []
    if group_writer:
        # Model a data-group writer that cannot chown a new ancestor to the
        # shared data owner's UID. The missing parent must stay absent.
        def directory(parent, name, uid, gid, device, **options):
            if name == "upgrade-prep":
                uid = os.geteuid() + 1
            return original(parent, name, uid, gid, device, **options)
        def denied(*args):
            chowns.append(args)
            raise PermissionError("synthetic group writer cannot chown")
        monkeypatch.setattr(module, "_directory", directory)
        monkeypatch.setattr(module.os, "fchown", denied)
    before = (root / "data").stat()
    with pytest.raises(module.Unavailable, match="Backup completion record is unavailable"):
        _publish(module, root, sample_receipt(root))
    assert not (root / "data/upgrade-prep").exists()
    after = (root / "data").stat()
    assert (after.st_ino, after.st_mode, after.st_uid, after.st_gid) == (before.st_ino, before.st_mode, before.st_uid, before.st_gid)
    assert not chowns
