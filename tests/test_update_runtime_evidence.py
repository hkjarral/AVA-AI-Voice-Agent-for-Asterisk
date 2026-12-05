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
    import json
    args_prefix = ("compose", "--project-directory", str(tmp_path), "-p", "desk", "-f", str(tmp_path / "desk file.yml"))
    calls = []

    def runner(root, *args):
        calls.append(args)
        if args[0] == 'git':
            return '1' * 40
        if args[0] == '/usr/local/bin/agent':
            assert args[1:] == ('update-compose-args', '--project-root', str(tmp_path))
            return json.dumps(args_prefix)
        if args[1] == 'compose':
            assert args[1:1+len(args_prefix)] == args_prefix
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
    # A different project after checkout invalidates the observation, even when healthy.
    calls.clear()
    other = list(args_prefix)
    other[4] = "neighbor"
    assert evidence.capture(tmp_path, other)["services"] == {}
    assert all(call[0] != "docker" for call in calls)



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


def test_post_start_state_needs_changed_container_and_image_and_positive_unhealthy():
    old = {
        "head": "a" * 40,
        "settings_hash": "c" * 64,
        "services": {
            "ai_engine": {
                "container": "1" * 64,
                "image": "sha256:" + "2" * 64,
                "health": "healthy",
            }
        },
    }
    new = {
        "head": "b" * 40,
        "settings_hash": "c" * 64,
        "services": {
            "ai_engine": {
                "container": "3" * 64,
                "image": "sha256:" + "4" * 64,
                "health": "unhealthy",
            }
        },
    }
    report = evidence.post_start(old, new, "b" * 40)
    assert report["state"] == "started_unhealthy"
    assert report["unhealthy_services"] == ["ai_engine"]
    for row in [
        old["services"]["ai_engine"],
        {
            **new["services"]["ai_engine"],
            "image": old["services"]["ai_engine"]["image"],
        },
        {**new["services"]["ai_engine"], "health": "unknown"},
    ]:
        assert (
            evidence.post_start(old, {**new, "services": {"ai_engine": row}}, "b" * 40)[
                "state"
            ]
            == "uncertain"
        )
    assert evidence.post_start(old, new, "d" * 40)["state"] == "uncertain"


def test_repeated_retry_capture_keeps_only_exact_approved_journal(
    tmp_path, monkeypatch
):
    import json

    base, target = "a" * 40, "b" * 40
    path = tmp_path / ".agent/updates/pending-docker.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "base_sha": base,
                "target_sha": target,
                "rebuild": ["ai_engine"],
                "restart": [],
            }
        )
    )
    bound = evidence.journal_binding(tmp_path, base, target, target)
    assert bound
    for attempt in range(3):
        monkeypatch.setenv(
            "AAVA_UPDATE_RETRY_BINDING",
            json.dumps({**bound, "source_job_id": str(attempt + 1) * 32}),
        )
        assert evidence.journal_binding(tmp_path, target, target, target) == bound
        assert evidence.compare({"head": target}, {"head": target}, target)[
            "target_on_disk"
        ]
    monkeypatch.setenv(
        "AAVA_UPDATE_RETRY_BINDING", json.dumps({**bound, "pending_sha256": "0" * 64})
    )
    assert evidence.journal_binding(tmp_path, target, target, target) == {}
    monkeypatch.setenv(
        "AAVA_UPDATE_RETRY_BINDING",
        json.dumps({**bound, "services_rebuild": ["admin_ui"]}),
    )
    assert evidence.journal_binding(tmp_path, target, target, target) == {}


def test_bound_custom_env_change_invalidates_settings_evidence(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / ".env").write_text("DEFAULT=1")
    (tmp_path / "config/ai-agent.yaml").write_text("agents: {}")
    custom = tmp_path / "desk.env"
    custom.write_text("SETTING=one")
    first = evidence.settings_hash(tmp_path, [custom])
    custom.write_text("SETTING=two")
    assert first and evidence.settings_hash(tmp_path, [custom]) != first
    custom.unlink()
    assert evidence.settings_hash(tmp_path, [custom]) is None
