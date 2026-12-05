"""Backup/restore acceptance and every configured image reference: local fixtures only."""

import copy
import hashlib
from pathlib import Path

import pytest

from scripts.upgrade_recovery import backup, common, restore
from test_rc_backup import NativeFixture, Runtime, installation


@pytest.mark.parametrize(
    "change", ["empty", "extra_file", "profile", "selector", "project"]
)
def test_backup_refuses_unrestorable_plan_before_any_stop(tmp_path, change):
    install = installation(tmp_path)
    runtime = Runtime(install)
    original = runtime.observe

    def observe(root):
        plan = original(root)
        if change == "empty":
            plan["prior_running"] = []
            for row in plan["services"]:
                row["running"] = False
        elif change == "extra_file":
            plan["installation"]["compose_files"].append("custom.yml")
        elif change == "profile":
            plan["installation"]["compose_environment"][
                "COMPOSE_PROFILES"
            ] = "synthetic"
        elif change == "selector":
            plan["installation"]["compose_environment"]["COMPOSE_FILE"] = "custom.yml"
        else:
            plan["installation"]["project"] = "different-project"
        return plan

    runtime.observe = observe
    target = tmp_path / "backup"
    before = common.tree_inventory(install)
    with pytest.raises(common.Refused, match="running|Compose|project|restart"):
        backup.run(str(install), str(target), runtime=runtime)
    assert runtime.calls == []
    assert not target.exists()
    assert common.tree_inventory(install) == before


@pytest.mark.parametrize("present", [False, True])
def test_production_observer_binds_optional_image_without_a_container(
    tmp_path, monkeypatch, present
):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda _: None)
    runtime = NativeFixture(install)
    optional = next(
        row
        for row in runtime.containers
        if row["Config"]["Labels"]["com.docker.compose.service"] == "local_ai_server"
    )
    runtime.containers.remove(optional)
    expected = optional["Image"] if present else None
    reads = []

    def read_image(host, reference):
        reads.append((host, reference))
        assert reference == "synthetic-local_ai_server:latest"
        return expected

    monkeypatch.setattr(common, "inspect_local_image", read_image, raising=False)
    original = runtime.docker_json

    def docker_json(*args):
        if args[:2] == ("image", "inspect"):
            return [{"Id": value, "Size": 1024} for value in args[2:]]
        return original(*args)

    runtime.docker_json = docker_json
    plan = runtime.observe(install)
    assert plan["compose_images"] == sorted(
        plan["compose_images"], key=lambda row: row["service"]
    )
    binding = next(
        row for row in plan["compose_images"] if row["service"] == "local_ai_server"
    )
    assert binding == {
        "service": "local_ai_server",
        "image_name": "synthetic-local_ai_server:latest",
        "image_id": expected,
    }
    assert reads == [
        ("unix:///synthetic-local.sock", "synthetic-local_ai_server:latest")
    ]
    assert "local_ai_server" not in [row["name"] for row in plan["services"]]


def test_restore_static_targets_include_saved_optional_image():
    manifest = {
        "services": [
            {
                "name": "ai_engine",
                "image_name": "synthetic-engine:latest",
                "image_id": "sha256:" + "1" * 64,
            }
        ],
        "compose_images": [
            {
                "service": "ai_engine",
                "image_name": "synthetic-engine:latest",
                "image_id": "sha256:" + "1" * 64,
            },
            {
                "service": "local_ai_server",
                "image_name": "synthetic-local:latest",
                "image_id": "sha256:" + "2" * 64,
            },
        ],
    }
    assert common.compose_image_targets(manifest) == {
        "synthetic-engine:latest": "sha256:" + "1" * 64,
        "synthetic-local:latest": "sha256:" + "2" * 64,
    }


def test_restore_refuses_new_tag_for_originally_absent_optional_image(
    tmp_path, monkeypatch
):
    manifest = {
        "installation": {
            "docker_host": "unix:///synthetic.sock",
            "project": "asterisk-ai-voice-agent",
        },
        "services": [],
        "compose_images": [
            {
                "service": "local_ai_server",
                "image_name": "synthetic-local:latest",
                "image_id": None,
            }
        ],
    }
    monkeypatch.setattr(
        common, "inspect_local_image", lambda *_: "sha256:" + "8" * 64, raising=False
    )
    with pytest.raises(restore.Refused, match="absent|not present"):
        restore._check_image_provenance(
            tmp_path,
            manifest,
            type(
                "Source",
                (),
                {
                    "render_backup": lambda *_: {
                        "services": {
                            "local_ai_server": {"image": "synthetic-local:latest"}
                        }
                    }
                },
            )(),
        )


def test_legacy_image_coverage_is_partial_evidence_not_unsupported_layout(tmp_path):
    manifest = {
        "installation": {"project": "asterisk-ai-voice-agent"},
        "services": [
            {
                "name": "ai_engine",
                "image_name": "synthetic-engine:latest",
                "image_id": "sha256:" + "1" * 64,
            }
        ],
    }

    class Source:
        def render_backup(self, *_):
            return {
                "services": {
                    "ai_engine": {"image": "synthetic-engine:latest"},
                    "local_ai_server": {"image": "synthetic-local:latest"},
                }
            }

    with pytest.raises(restore.Refused, match="older|Older|incomplete"):
        restore._check_image_provenance(tmp_path, manifest, Source())


def test_legacy_backup_without_additional_image_names_keeps_working(tmp_path):
    manifest = {
        "installation": {"project": "asterisk-ai-voice-agent"},
        "services": [
            {
                "name": "ai_engine",
                "image_name": "synthetic-engine:latest",
                "image_id": "sha256:" + "1" * 64,
            }
        ],
    }

    class Source:
        def render_backup(self, *_):
            return {"services": {"ai_engine": {"image": "synthetic-engine:latest"}}}

    assert restore._check_image_provenance(tmp_path, manifest, Source()) is None


def test_captured_absent_optional_alias_remains_safe_when_still_absent(
    tmp_path, monkeypatch
):
    manifest = {
        "installation": {
            "docker_host": "unix:///synthetic.sock",
            "project": "asterisk-ai-voice-agent",
        },
        "services": [],
        "compose_images": [
            {
                "service": "local_ai_server",
                "image_name": "synthetic-local:latest",
                "image_id": None,
            }
        ],
    }

    class Source:
        def render_backup(self, *_):
            return {
                "services": {"local_ai_server": {"image": "synthetic-local:latest"}}
            }

    reads = []
    monkeypatch.setattr(
        common, "inspect_local_image", lambda host, name: reads.append((host, name))
    )
    assert restore._check_image_provenance(tmp_path, manifest, Source()) is None
    assert reads == [("unix:///synthetic.sock", "synthetic-local:latest")]


def test_successful_backup_is_accepted_by_actual_restore_static_validator(tmp_path):
    install = installation(tmp_path)
    runtime = Runtime(install)
    replies = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    target = tmp_path / "backup"
    result = backup.run(
        str(install),
        str(target),
        apply=True,
        runtime=runtime,
        interactive=True,
        prompt=lambda _: next(replies),
    )
    assert restore._validate(install, target, result) == {
        row["image_name"]: row["image_id"] for row in result["services"]
    }
    assert common.verify_snapshot(target) == result


def test_optional_saved_image_is_in_content_only_save_and_verification_set(
    tmp_path, monkeypatch
):
    from scripts.upgrade_recovery import images

    old, optional = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    manifest = {
        "services": [
            {
                "name": "ai_engine",
                "image_name": "synthetic-engine:latest",
                "image_id": old,
            }
        ],
        "helper_image_id": old,
        "compose_images": [
            {
                "service": "ai_engine",
                "image_name": "synthetic-engine:latest",
                "image_id": old,
            },
            {
                "service": "local_ai_server",
                "image_name": "synthetic-local:latest",
                "image_id": optional,
            },
        ],
    }
    commands = []

    class Capture(backup.Runtime):
        def verify_stopped(self, plan):
            pass

        def docker(self, *args, **kwargs):
            commands.append(args)
            Path(args[3]).write_bytes(b"synthetic archive placeholder")

    path = tmp_path / "images.tar"
    Capture().save_images(manifest, path)
    assert commands == [("image", "save", "--output", str(path), old, optional)]
    expected = []
    monkeypatch.setattr(
        images,
        "validate_image_archive",
        lambda path, ids: expected.append(ids) or {"untagged": True},
    )
    common.verify_image_archive(path, manifest)
    assert expected == [{old, optional}]


@pytest.mark.parametrize(
    "status,body,outcome",
    [
        (200, b'{"Id":"sha256:' + b"1" * 64 + b'"}', "sha256:" + "1" * 64),
        (404, b'{"message":"synthetic missing image"}', None),
        (503, b'{"message":"synthetic private response"}', "refuse"),
        (302, b"", "refuse"),
        (200, b'{"Id":true}', "refuse"),
        (200, b"x" * (1024 * 1024 + 1), "refuse"),
    ],
)
def test_local_image_observation_uses_only_fixed_uds_read_and_known_404(
    monkeypatch, status, body, outcome
):
    import http.client

    calls = []

    class Response:
        def read(self, bound):
            assert bound == 1024 * 1024 + 1
            return body

    response = Response()
    response.status = status

    class Connection:
        def __init__(self, host, timeout):
            assert host == "localhost" and timeout == 3

        def request(self, method, target, headers):
            calls.append((method, target, headers))

        def getresponse(self):
            return response

        def close(self):
            calls.append("closed")

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    if outcome == "refuse":
        with pytest.raises(common.Refused) as error:
            common.inspect_local_image(
                "unix:///synthetic.sock", "registry.invalid/synthetic:fixed"
            )
        assert "synthetic private response" not in str(error.value)
    else:
        assert (
            common.inspect_local_image(
                "unix:///synthetic.sock", "registry.invalid/synthetic:fixed"
            )
            == outcome
        )
    assert calls == [
        (
            "GET",
            "/images/registry.invalid%2Fsynthetic%3Afixed/json",
            {"Connection": "close"},
        ),
        "closed",
    ]


def test_local_image_timeout_cannot_be_mistaken_for_absence(monkeypatch):
    import http.client

    class Connection:
        def __init__(self, *args, **kwargs):
            pass

        def request(self, *args, **kwargs):
            raise TimeoutError("synthetic timeout")

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    with pytest.raises(common.Refused, match="no absence"):
        common.inspect_local_image("unix:///synthetic.sock", "synthetic:fixed")


@pytest.mark.parametrize(
    "line",
    [
        "COMPOSE_FILE=custom.yml",
        "COMPOSE_PROFILES=synthetic",
        "COMPOSE_ENV_FILES=operator.env",
    ],
)
def test_project_dotenv_selectors_are_refused_before_backup_stop(tmp_path, line):
    install = installation(tmp_path)
    (install / ".env").write_text(line + "\n")
    runtime = Runtime(install)
    with pytest.raises(common.Refused, match="restart plan"):
        backup.run(str(install), str(tmp_path / "backup"), runtime=runtime)
    assert runtime.calls == []


from test_rc_restore import case, FakeRuntime


def test_optional_tag_appearing_during_stage_refuses_before_initial_stop(
    case, monkeypatch
):
    install, directory, manifest, old, new = case
    manifest["compose_images"] = [
        {
            "service": "ai_engine",
            "image_name": "fixture/engine:latest",
            "image_id": old,
        },
        {
            "service": "local_ai_server",
            "image_name": "synthetic-local:latest",
            "image_id": None,
        },
    ]
    runtime = FakeRuntime(restore, case)
    runtime.render_backup = lambda *_: {
        "services": {
            "ai_engine": {"image": "fixture/engine:latest"},
            "local_ai_server": {"image": "synthetic-local:latest"},
        }
    }
    observations = iter([None, None, "sha256:" + "8" * 64])
    monkeypatch.setattr(common, "inspect_local_image", lambda *_: next(observations))
    before = common.tree_inventory(install)
    with pytest.raises(restore.RestoreFailed) as error:
        restore.restore(
            install,
            directory,
            apply=True,
            runtime=runtime,
            confirm=lambda _: True,
            verifier=lambda _: manifest,
        )
    assert error.value.recovered
    assert "stop" not in runtime.events and "load" not in runtime.events
    after = {row["path"]: row for row in common.tree_inventory(install)}
    assert [after[row["path"]] for row in before] == before
    assert set(after) - {row["path"] for row in before} <= {
        ".agent",
        ".agent/updates",
        ".agent/updates/update.lock",
        ".agent/updates/control.lock",
    }


def test_native_backup_refuses_unbound_custom_environment_file(tmp_path, monkeypatch):
    install = installation(tmp_path)
    monkeypatch.setattr(backup, "check_host_storage", lambda _: None)
    runtime = NativeFixture(install)
    for row in runtime.containers:
        row["Config"]["Labels"]["com.docker.compose.project.environment_file"] = str(
            install / "operator.env"
        )
    with pytest.raises(common.Refused, match="environment file"):
        runtime.observe(install)
    assert not any("save" in args or "stop" in args for args in runtime.commands)


def test_captured_source_image_refs_must_match_before_certifying_copy(tmp_path):
    install = installation(tmp_path)
    old = "sha256:" + "1" * 64
    manifest = {
        "installation": {
            "project": "asterisk-ai-voice-agent",
            "compose_files": ["docker-compose.yml"],
            "docker_host": "unix:///synthetic.sock",
        },
        "compose_images": [
            {
                "service": "ai_engine",
                "image_name": "synthetic-old:latest",
                "image_id": old,
            }
        ],
    }
    target = tmp_path / "copy"
    (target / "install").mkdir(parents=True)

    class Source(backup.Runtime):
        def docker_json(self, *args):
            assert (
                "config" in args and str(target / "install/docker-compose.yml") in args
            )
            return {"services": {"ai_engine": {"image": "synthetic-changed:latest"}}}

    with pytest.raises(common.Refused, match="captured source changed"):
        Source().validate_saved_source(manifest, target)


@pytest.mark.parametrize(
    "bindings",
    [
        None,
        [],
        [{"service": "ai_engine", "image_name": "synthetic:fixed", "image_id": None}],
    ],
)
def test_new_manifest_version_refuses_missing_or_incomplete_image_evidence(
    tmp_path, bindings
):
    install = installation(tmp_path)
    runtime = Runtime(install)
    original = runtime.observe

    def observe(root):
        plan = original(root)
        plan["schema_version"] = 2
        if bindings is not None:
            plan["compose_images"] = bindings
        return plan

    runtime.observe = observe
    with pytest.raises(common.Refused, match="image|Image"):
        backup.run(str(install), str(tmp_path / "backup"), runtime=runtime)
    assert runtime.calls == []


def test_new_v2_copy_verifies_and_old_v1_remains_readable(tmp_path):
    install = installation(tmp_path)
    runtime = Runtime(install)
    original = runtime.observe
    model = {
        "services": {
            name: {"image": "synthetic-" + name + ":latest"}
            for name in ["admin_ui", "ai_engine", "local_ai_server"]
        }
    }
    (install / "docker-compose.yml").write_text(__import__("json").dumps(model))

    def observe(root):
        plan = original(root)
        plan["schema_version"] = 2
        plan["compose_images"] = [
            {
                "service": row["name"],
                "image_name": row["image_name"],
                "image_id": row["image_id"],
            }
            for row in plan["services"]
        ]
        return plan

    runtime.observe = observe
    runtime.docker_json = lambda *args: model
    runtime.validate_saved_source = backup.Runtime.validate_saved_source.__get__(
        runtime
    )
    target = tmp_path / "backup"
    answers = iter(["CALLS BLOCKED AND FINISHED", str(install)])
    result = backup.run(
        str(install),
        str(target),
        apply=True,
        runtime=runtime,
        interactive=True,
        prompt=lambda _: next(answers),
    )
    assert result["schema_version"] == 2
    assert common.verify_snapshot(target) == result
    assert restore._validate(install, target, result)
    # A formerly published v1-shaped record is still read-only verifiable. The
    # restore's separate legacy source-model proof remains mandatory.
    old = dict(result, schema_version=1)
    old.pop("compose_images")
    (target / "recovery.json").write_text(__import__("json").dumps(old))
    (target / "recovery.json").chmod(0o600)
    assert common.verify_snapshot(target)["schema_version"] == 1
