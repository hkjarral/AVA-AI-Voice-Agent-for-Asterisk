"""The failed-build summary compares independent, bounded observations."""

from updater import runtime_evidence as evidence


def test_config_hash_covers_operator_settings_and_refuses_incomplete_reads(tmp_path):
    config = tmp_path / "config"
    config.mkdir()
    (tmp_path / ".env").write_text("secret=invented")
    (config / "ai-agent.yaml").write_text("agents: {}")
    first = evidence.settings_hash(tmp_path)
    assert first and len(first) == 64
    (config / "contexts").mkdir()
    (config / "contexts" / "desk.yaml").write_text("greeting: hi")
    assert first != evidence.settings_hash(tmp_path)
    (config / "users.json").symlink_to(tmp_path / ".env")
    assert evidence.settings_hash(tmp_path) is None


def test_build_report_requires_the_observed_target_runtime_and_settings_to_match():
    old = '1' * 40
    new = '2' * 40
    image = 'sha256:' + '3' * 64
    previous = {'head': old, 'settings_hash': 'a'*64,
                'services': {'ai_engine': {'container': '4'*64, 'image': image, 'health': 'healthy'}}}
    current = {**previous, 'head': new}
    report = evidence.compare(previous, current, new)
    assert report['old_services_healthy'] and report['target_on_disk'] and report['settings_match']
    assert not evidence.compare(previous, current, old)['target_on_disk']
    assert not evidence.compare(previous, {**current, 'services': {}}, new)['old_services_healthy']
    assert not evidence.compare(previous, {**current, 'settings_hash': None}, new)['settings_match']
    for field,value in [('image','sha256:'+'5'*64),('health','unknown'),('container','6'*64)]:
        service = {**current['services']['ai_engine'], field:value}
        assert not evidence.compare(previous, {**current,'services':{'ai_engine':service}},new)['old_services_healthy']


def test_capture_uses_the_exact_running_container_and_drops_unknown_health(monkeypatch, tmp_path):
    cid = '4' * 64
    image = 'sha256:' + '3' * 64
    calls = []

    def runner(root, *args):
        calls.append(args)
        if args[0] == 'git':
            return '1' * 40
        if '--services' in args:
            return 'ai_engine'
        if '-q' in args:
            return cid
        if 'inspect' in args:
            return f'{image} true unknown'
        if 'exec' in args:
            assert args[:4] == ('docker', 'exec', cid, 'python3')
            assert '127.0.0.1' in args[5]
            return 'unexpected private response'
        raise AssertionError(args)

    monkeypatch.setattr(evidence, 'run', runner)
    snapshot = evidence.capture(tmp_path)
    assert snapshot['services'] == {'ai_engine': {'container': cid, 'image': image, 'health': 'unknown'}}
    assert 'private' not in str(snapshot)


def test_retry_binding_requires_the_original_journal_and_current_checkout(tmp_path):
    import json
    import hashlib
    before, target = "a" * 40, "b" * 40
    path = tmp_path / ".agent/updates/pending-docker.json"
    path.parent.mkdir(parents=True)
    source = {"version": 1, "base_sha": before, "checkout_sha": target, "target_sha": target,
              "rebuild": ["ai_engine"], "restart": [], "running": ["ai_engine"]}
    path.write_text(json.dumps(source))
    bound = evidence.journal_binding(tmp_path, before, target, target)
    assert bound["pending_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest()
    assert bound["services_rebuild"] == ["ai_engine"]
    assert bound["checkout_sha"] == target
    for key, value in (("version", True), ("base_sha", target), ("target_sha", before),
                       ("checkout_sha", before), ("rebuild", ["unknown"]), ("restart", "admin_ui")):
        path.write_text(json.dumps({**source, key: value}))
        assert not evidence.journal_binding(tmp_path, before, target, target)
    path.unlink()
    path.symlink_to(tmp_path / "missing")
    assert not evidence.journal_binding(tmp_path, before, target, target)
