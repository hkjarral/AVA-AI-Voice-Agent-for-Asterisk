"""Synthetic restore transaction tests. No Docker, network or installed state."""

import json
import os
from pathlib import Path
import shutil
import sqlite3
import tarfile
import io

import pytest

MODULE = Path(__file__).resolve().parents[2] / "scripts/upgrade_recovery/restore.py"


def load():
    from scripts.upgrade_recovery import restore

    return restore


@pytest.fixture
def case(tmp_path):
    install = tmp_path / "install"
    install.mkdir()
    backup = tmp_path / "backup"
    backup.mkdir(mode=0o700)
    saved = backup / "install"
    saved.mkdir()
    (saved / ".git").mkdir()
    (saved / ".git/HEAD").write_text("synthetic metadata only")
    (saved / ".env").write_text("SYNTHETIC_BASELINE=1\n")
    (saved / "docker-compose.yml").write_text("services: {}\n")
    (install / ".env").write_text("SYNTHETIC_NEWER=1\n")
    (install / "docker-compose.yml").write_text("services: {}\n")
    for root, values in [(saved, ["baseline"]), (install, ["baseline", "newer"])]:
        with sqlite3.connect(root / "calls.db") as db:
            db.execute("create table calls(value text)")
            db.executemany("insert into calls values(?)", [(x,) for x in values])
    old = "sha256:" + "1" * 64
    new = "sha256:" + "2" * 64
    with tarfile.open(backup / "images.tar", "w") as archive:
        data = json.dumps(
            [{"Config": "1" * 64 + ".json", "RepoTags": None, "Layers": []}]
        ).encode()
        member = tarfile.TarInfo("manifest.json")
        member.size = len(data)
        archive.addfile(member, io.BytesIO(data))
    manifest = {
        "schema_version": 1,
        "complete": True,
        "installation": {
            "path": str(install),
            "source_sha": "a" * 40,
            "branch": "main",
            "project": "asterisk-ai-voice-agent",
            "compose_files": [str(install / "docker-compose.yml")],
            "compose_environment": {},
            "docker_host": "unix:///run/user/501/docker.sock",
            "daemon_id": "fixture-daemon",
        },
        "services": [
            {
                "name": "ai_engine",
                "container_id": "old",
                "image_id": old,
                "image_name": "fixture/engine:latest",
                "running": True,
            }
        ],
        "volumes": [],
        "helper_image_id": old,
        "prior_running": ["ai_engine"],
        "source_copy": "install",
        "image_archive": "images.tar",
        "image_archive_sha256": "a" * 64,
        "inventory": "inventory.json",
        "inventory_sha256": "b" * 64,
    }
    return install, backup, manifest, old, new


class FakeRuntime:
    def __init__(self, module, case, fail=None):
        self.module = module
        self.install, self.backup, self.manifest, self.old, self.new = case
        self.fail = fail
        self.events = []
        self.tags = {"fixture/engine:latest": self.new}
        self.running = ["ai_engine"]
        self.image = self.new

    def snapshot(self, install, manifest):
        return {
            "installation": dict(manifest["installation"]),
            "prior_running": list(self.running),
            "services": [
                {
                    "name": "ai_engine",
                    "image_id": self.image,
                    "image_name": "fixture/engine:latest",
                    "running": True,
                }
            ],
            "tags": dict(self.tags),
            "volumes": [],
        }

    def preflight(self, *args):
        self.events.append("preflight")
        if self.fail == "preflight":
            raise self.module.Refused("capacity refused")

    def active_calls(self, *args):
        return 0

    def stop(self, state):
        self.events.append("stop")
        self.running = []

    def stop_partial(self, state):
        self.stop(state)

    def load_images(self, path):
        self.events.append("load")
        self.tags["fixture/engine:latest"] = self.old
        if self.fail == "load":
            raise self.module.Refused("load failed")

    def tag(self, image, name):
        self.events.append("tag:" + image)
        self.tags[name] = image

    def start(self, state, services):
        self.events.append("start:" + ",".join(services))
        self.running = list(services)
        self.image = self.tags["fixture/engine:latest"]
        if self.fail == "start" and self.image == self.old:
            raise self.module.Refused("start failed")

    def verify(self, state, services):
        self.events.append("verify")
        expected = state["services"][0]["image_id"]
        if self.fail == "verify" and expected == self.old:
            raise self.module.Refused("verification failed")
        assert self.image == expected and self.running == services

    def render_backup(self, *args):
        return {
            "services": {
                row["name"]: {"image": row["image_name"]}
                for row in self.manifest["services"]
            },
            "volumes": {},
        }

    def verify_interrupted_host(self, original, state):
        assert (
            original.is_dir() and state["installation"] == self.manifest["installation"]
        )

    def assert_platform(self):
        pass

    def verify_volume_mapping(self, stage, manifest, mapping):
        assert json.loads((stage / "docker-compose.override.yml").read_text())[
            "volumes"
        ]


def run(module, case, runtime, **kwargs):
    return module.restore(
        case[0], case[1], runtime=runtime, verifier=lambda _: case[2], **kwargs
    )


def test_default_dry_run_does_not_stop_copy_load_tag_or_prompt(case):
    module = load()
    runtime = FakeRuntime(module, case)
    before = {str(p): p.read_bytes() for p in case[0].iterdir() if p.is_file()}
    report = run(module, case, runtime)
    assert report["state"] == "dry_run" and runtime.events == ["preflight"]
    assert before == {str(p): p.read_bytes() for p in case[0].iterdir() if p.is_file()}
    assert set(case[0].parent.iterdir()) == {case[0], case[1]}


def test_success_restores_full_state_and_stable_tag_for_normal_restart(case):
    module = load()
    runtime = FakeRuntime(module, case)
    report = run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert (
        report["state"] == "restored"
        and runtime.tags["fixture/engine:latest"] == case[3]
    )
    assert (case[0] / ".env").read_text() == "SYNTHETIC_BASELINE=1\n"
    with sqlite3.connect(case[0] / "calls.db") as db:
        assert db.execute("select count(*) from calls").fetchone()[0] == 1
    post = Path(report["preserved_post_upgrade"])
    with sqlite3.connect(post / "calls.db") as db:
        assert db.execute("select count(*) from calls").fetchone()[0] == 2
    # Ordinary restart uses stable Compose image name, without recovery image override.
    runtime.start({"services": case[2]["services"]}, ["ai_engine"])
    assert runtime.image == case[3]


@pytest.mark.parametrize("failure", ["load", "start", "verify"])
def test_failure_backs_out_source_stable_tags_and_prior_running_set(case, failure):
    module = load()
    runtime = FakeRuntime(module, case, failure)
    with pytest.raises(module.RestoreFailed) as caught:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert caught.value.recovered is True
    assert (case[0] / ".env").read_text() == "SYNTHETIC_NEWER=1\n"
    assert runtime.tags["fixture/engine:latest"] == case[4] and runtime.image == case[4]
    assert runtime.running == ["ai_engine"]
    with sqlite3.connect(case[0] / "calls.db") as db:
        assert db.execute("select count(*) from calls").fetchone()[0] == 2


def test_refused_preflight_and_declined_confirmation_never_stop_or_change(case):
    module = load()
    runtime = FakeRuntime(module, case, "preflight")
    with pytest.raises(module.Refused):
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert runtime.events == ["preflight"]
    runtime = FakeRuntime(module, case)
    with pytest.raises(module.Refused):
        run(module, case, runtime, apply=True, confirm=lambda _: False)
    assert runtime.events == ["preflight"]


@pytest.mark.parametrize(
    "change",
    [
        "nonstandard_project",
        "explicit_files",
        "empty_running",
        "wrong_install",
        "untracked_archive_tag",
    ],
)
def test_ambiguous_binding_refuses_before_mutation(case, change):
    module = load()
    runtime = FakeRuntime(module, case)
    if change == "nonstandard_project":
        case[2]["installation"]["project"] = "foreign-project"
    elif change == "explicit_files":
        case[2]["installation"]["compose_environment"]["COMPOSE_FILE"] = "extra.yml"
    elif change == "empty_running":
        case[2]["prior_running"] = []
    elif change == "wrong_install":
        case[2]["installation"]["path"] = str(case[0] / "different")
    else:
        with tarfile.open(case[1] / "images.tar", "w") as archive:
            data = json.dumps(
                [
                    {
                        "Config": "1" * 64 + ".json",
                        "RepoTags": ["unknown/alias:latest"],
                        "Layers": [],
                    }
                ]
            ).encode()
            member = tarfile.TarInfo("manifest.json")
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    with pytest.raises(module.Refused):
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert "stop" not in runtime.events and "load" not in runtime.events
    assert (case[0] / ".env").read_text() == "SYNTHETIC_NEWER=1\n"


def test_cli_shell_refuses_stdin_paste_before_any_python_execution(tmp_path):
    import subprocess

    script = MODULE.parents[1] / "ava-restore-7x.sh"
    result = subprocess.run(
        ["bash"], input=script.read_bytes(), capture_output=True, cwd=tmp_path
    )
    assert result.returncode != 0
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("failure", ["interrupt_stop", "interrupt_after_swap"])
def test_interruption_backout_is_recorded_before_mutation(case, failure):
    module = load()
    runtime = FakeRuntime(module, case)
    original = runtime.stop if failure == "interrupt_stop" else runtime.load_images
    raised = [False]
    delivered = [False]

    def interrupt(*args):
        original(*args)
        if not raised[0]:
            raised[0] = True
            work = list(case[0].parent.glob(".ava-restore-*"))
            assert len(work) == 1 and (work[0] / "transaction.json").is_file()
            delivered[0] = True
            raise KeyboardInterrupt()

    if failure == "interrupt_stop":
        runtime.stop = interrupt
    else:
        runtime.load_images = interrupt
    with pytest.raises(module.RestoreFailed) as caught:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert caught.value.recovered is True and delivered[0]
    assert runtime.running == ["ai_engine"] and runtime.image == case[4]
    assert (case[0] / ".env").read_text() == "SYNTHETIC_NEWER=1\n"


def test_shared_named_volume_persists_in_auto_override_and_leaves_original_untouched(
    case,
):
    module = load()
    runtime = FakeRuntime(module, case)
    old = case[1] / "private-state.tar"
    with tarfile.open(old, "w") as archive:
        content = b"SYNTHETIC_OLD_STATE"
        info = tarfile.TarInfo("state.txt")
        info.size = len(content)
        info.mode = 0o600
        archive.addfile(info, io.BytesIO(content))
    case[2]["volumes"] = [
        {
            "logical": "private_state",
            "original_name": "fixture_original_private",
            "archive": "private-state.tar",
            "sha256": "c" * 64,
        }
    ]
    runtime.render_backup = lambda *args: {
        "services": {
            "ai_engine": {
                "image": "fixture/engine:latest",
                "volumes": [
                    {"type": "volume", "source": "private_state", "target": "/state"}
                ],
            }
        },
        "volumes": {"private_state": {"name": "fixture_original_private"}},
    }
    runtime.created = []

    def create(name, logical, attempt):
        runtime.created.append(name)

    runtime.create_volume = create
    runtime.restore_volume = lambda name, path, image, expected: None
    report = run(module, case, runtime, apply=True, confirm=lambda _: True)
    override = json.loads((case[0] / "docker-compose.override.yml").read_text())
    generated = override["volumes"]["private_state"]["name"]
    assert generated in runtime.created and generated != "fixture_original_private"
    assert override["volumes"]["private_state"]["external"] is True
    assert report["volume_mapping"]["private_state"] == generated
    assert "fixture_original_private" not in runtime.created
    assert old.is_file()  # payload and original volume are never reset/deleted


def test_existing_yaml_override_is_spliced_without_freezing_other_expressions(case):
    module = load()
    runtime = FakeRuntime(module, case)
    original = "services:\n  ai_engine:\n    environment:\n      TEST_CHOICE: ${SYNTHETIC_CHOICE:-unchanged}\nvolumes:\n  private_state: {}\n"
    (case[1] / "install/docker-compose.override.yml").write_text(original)
    spans = module.override_spans(
        original,
        lambda code, data: __import__("subprocess").check_output(
            [__import__("sys").executable, "-B", "-c", code], input=data
        ),
    )
    updated = module.persistent_override(
        original, spans, {"private_state": "new_fixture_volume"}
    )
    assert "${SYNTHETIC_CHOICE:-unchanged}" in updated
    import yaml

    parsed = yaml.safe_load(updated)
    assert parsed["volumes"]["private_state"] == {
        "external": True,
        "name": "new_fixture_volume",
    }
    assert (
        parsed["services"]["ai_engine"]["environment"]["TEST_CHOICE"]
        == "${SYNTHETIC_CHOICE:-unchanged}"
    )


def test_backout_uses_running_image_before_restoring_different_local_latest(case):
    module = load()
    runtime = FakeRuntime(module, case, "verify")
    stale = "sha256:" + "3" * 64
    runtime.tags["fixture/engine:latest"] = stale
    with pytest.raises(module.RestoreFailed) as caught:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert caught.value.recovered is True
    assert runtime.image == case[4]  # actual prior running content, not stale latest
    assert runtime.tags["fixture/engine:latest"] == stale


def _image_archive(tmp_path, oci):
    import hashlib

    config = json.dumps(
        {
            "architecture": "arm64",
            "os": "linux",
            "rootfs": {"type": "layers", "diff_ids": []},
        },
        sort_keys=True,
    ).encode()
    config_id = "sha256:" + hashlib.sha256(config).hexdigest()
    blobs = {}
    if oci:
        manifest = json.dumps(
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "config": {
                    "mediaType": "application/vnd.oci.image.config.v1+json",
                    "digest": config_id,
                    "size": len(config),
                },
                "layers": [],
            },
            sort_keys=True,
        ).encode()
        image_id = "sha256:" + hashlib.sha256(manifest).hexdigest()
        blobs = {
            "blobs/sha256/" + config_id[7:]: config,
            "blobs/sha256/" + image_id[7:]: manifest,
            "oci-layout": b'{"imageLayoutVersion":"1.0.0"}',
            "index.json": json.dumps(
                {
                    "schemaVersion": 2,
                    "manifests": [
                        {
                            "mediaType": "application/vnd.oci.image.manifest.v1+json",
                            "digest": image_id,
                            "size": len(manifest),
                        }
                    ],
                }
            ).encode(),
        }
        config_path = "blobs/sha256/" + config_id[7:]
    else:
        image_id = config_id
        config_path = config_id[7:] + ".json"
        blobs[config_path] = config
    blobs["manifest.json"] = json.dumps(
        [{"Config": config_path, "RepoTags": None, "Layers": []}]
    ).encode()
    path = tmp_path / "image-proof.tar"

    def write(values):
        with tarfile.open(path, "w") as archive:
            for name, data in values.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))

    write(blobs)
    return path, image_id, config_id, blobs, write


@pytest.mark.parametrize("oci", [False, True])
def test_content_only_image_archive_binds_classic_config_or_oci_manifest_id(
    tmp_path, oci
):
    from scripts.upgrade_recovery.images import validate_image_archive

    path, image, config, _, _ = _image_archive(tmp_path, oci)
    result = validate_image_archive(path, [image])
    assert result["image_ids"] == [image] and result["untagged"] is True
    if oci:
        assert config != image


@pytest.mark.parametrize(
    "mode", ["tag", "wrong_id", "corrupt_blob", "foreign_url", "extra_named_index"]
)
def test_image_archive_rejects_untargeted_or_unverified_content(tmp_path, mode):
    from scripts.upgrade_recovery.images import (
        validate_image_archive,
        ImageArchiveError,
    )

    path, image, config, blobs, write = _image_archive(tmp_path, True)
    if mode == "tag":
        data = json.loads(blobs["manifest.json"])
        data[0]["RepoTags"] = ["unreviewed/alias:latest"]
        blobs["manifest.json"] = json.dumps(data).encode()
    elif mode == "wrong_id":
        image = "sha256:" + "f" * 64
    elif mode == "corrupt_blob":
        blobs["blobs/sha256/" + config[7:]] = b"corrupted"
    elif mode == "foreign_url":
        index = json.loads(blobs["index.json"])
        index["manifests"][0]["urls"] = ["https://fixture.invalid/never-fetch"]
        blobs["index.json"] = json.dumps(index).encode()
    else:
        index = json.loads(blobs["index.json"])
        index["manifests"][0]["annotations"] = {
            "org.opencontainers.image.ref.name": "unreviewed/alias:latest"
        }
        blobs["index.json"] = json.dumps(index).encode()
    write(blobs)
    with pytest.raises(ImageArchiveError):
        validate_image_archive(path, [image])


def test_sourcing_launcher_preserves_caller_shell_and_options(tmp_path):
    import subprocess

    launcher = MODULE.parents[1] / "ava-restore-7x.sh"
    code = 'set +e +u; set +o pipefail; before=$(set +o); source "$1"; result=$?; after=$(set +o); test "$result" = 2; test "$before" = "$after"; printf caller-alive'
    result = subprocess.run(
        ["bash", "-c", code, "fixture", str(launcher)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert result.returncode == 0 and result.stdout == "caller-alive"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "body",
    [
        'services:\n  ai_engine: {environment: {KEEP: "${SYNTHETIC:-unchanged}"}}\n',
        "volumes:\n  private_state:\n    external: true\n    name: old_name\n  unused: {}\nnetworks:\n  fixture: {}\n",
        "volumes:\n  unused: {}\nservices:\n  ai_engine: {}\n",
    ],
)
def test_yaml_volume_splice_preserves_other_nodes_and_supports_new_entries(body):
    import subprocess, sys, yaml

    module = load()
    spans = module.override_spans(
        body,
        lambda code, data: subprocess.check_output(
            [sys.executable, "-I", "-B", "-c", code], input=data
        ),
    )
    changed = module.persistent_override(
        body, spans, {"private_state": "owned_new_volume"}
    )
    before = yaml.safe_load(body)
    after = yaml.safe_load(changed)
    before.setdefault("volumes", {})["private_state"] = {
        "external": True,
        "name": "owned_new_volume",
    }
    assert after == before


def test_stage_default_override_refuses_saved_explicit_compose_selector_before_changes(
    case,
):
    module = load()
    runtime = FakeRuntime(module, case)
    (case[1] / "install/.env").write_text("COMPOSE_FILE=docker-compose.yml\n")
    case[2]["volumes"] = [
        {
            "logical": "state",
            "original_name": "original",
            "archive": "unused.tar",
            "sha256": "c" * 64,
        }
    ]
    with pytest.raises(module.Refused):
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert runtime.events == []


@pytest.mark.parametrize("engine_present", [False, True])
def test_real_partial_cleanup_does_not_require_missing_compose_files_or_running_engine(
    case, engine_present
):
    module = load()
    runtime = module.Runtime(case[2])
    calls = []
    known = case[2]["services"] + [
        {
            "name": "ava_bot",
            "image_id": case[4],
            "image_name": "fixture/bot:latest",
            "running": True,
        }
    ]
    state = {
        "installation": case[2]["installation"],
        "services": known,
        "prior_running": ["ai_engine", "ava_bot"],
    }

    def row(name, running):
        return {
            "Id": ("a" if name == "ava_bot" else "b") * 64,
            "Image": case[4],
            "Config": {
                "Image": "fixture/" + name + ":latest",
                "Labels": {
                    "com.docker.compose.service": name,
                    "com.docker.compose.project.working_dir": str(case[0]),
                    "com.docker.compose.project.config_files": str(
                        case[0] / "docker-compose.yml"
                    ),
                },
            },
            "State": {"Running": running},
            "HostConfig": {},
        }

    rows = [row("ava_bot", False)] + (
        [row("ai_engine", False)] if engine_present else []
    )

    def docker(*args):
        calls.append(args)
        if args[0] == "ps":
            return ("\n".join(r["Id"] for r in rows)).encode()
        if args[0] == "inspect":
            return json.dumps([r for r in rows if r["Id"] in args[1:]]).encode()
        pytest.fail(
            "Partial cleanup attempted an unneeded engine, source, image or Compose read: "
            + repr(args)
        )

    runtime.docker = docker
    runtime.stop_partial(state)
    assert all(c[0] in {"ps", "inspect"} for c in calls)


def test_partial_cleanup_refuses_unowned_or_unknown_running_service(case):
    module = load()
    runtime = module.Runtime(case[2])
    calls = []
    row = {
        "Id": "a" * 64,
        "Image": case[4],
        "Config": {
            "Image": "fixture/foreign:latest",
            "Labels": {
                "com.docker.compose.service": "unreviewed",
                "com.docker.compose.project.working_dir": str(case[0]),
                "com.docker.compose.project.config_files": str(
                    case[0] / "docker-compose.yml"
                ),
            },
        },
        "State": {"Running": True},
    }

    def docker(*args):
        calls.append(args)
        return ("a" * 64).encode() if args[0] == "ps" else json.dumps([row]).encode()

    runtime.docker = docker
    with pytest.raises(module.Refused):
        runtime.stop_partial(
            {"installation": case[2]["installation"], "services": case[2]["services"]}
        )
    assert not any(c[0] == "stop" for c in calls)


def test_restore_helper_disables_daemon_logs_and_cleans_only_verified_own_container(
    case,
):
    module = load()
    runtime = module.Runtime(case[2])
    events = []
    cid = "a" * 64
    metadata = {}

    def execute(args, **kwargs):
        events.append(args)
        assert args[args.index("--log-driver") + 1] == "none"
        nonce = args[args.index("--label") + 1].split("=", 1)[1]
        metadata["nonce"] = nonce
        Path(args[args.index("--cidfile") + 1]).write_text(cid)
        raise module.Refused("Synthetic interrupted container client")

    def docker(*args):
        events.append(args)
        if args[0] == "ps":
            return cid.encode()
        if args[0] == "inspect":
            return json.dumps(
                [
                    {
                        "Id": cid,
                        "Image": case[3],
                        "Config": {
                            "Labels": {
                                "org.ava.upgrade-recovery.restore": metadata["nonce"]
                            }
                        },
                        "HostConfig": {"NetworkMode": "none"},
                        "Mounts": [
                            {
                                "Type": "volume",
                                "Name": "fixture_new",
                                "Destination": "/saved",
                                "RW": True,
                            }
                        ],
                    }
                ]
            ).encode()
        assert args == ("rm", "--force", cid)
        return b""

    runtime.run = execute
    runtime.docker = docker
    with pytest.raises(module.Refused, match="Synthetic interrupted"):
        runtime.restore_volume(
            "fixture_new", case[1] / "unused.tar", case[3], {"rows": []}
        )
    assert events[-1] == ("rm", "--force", cid)


def test_default_verifier_binds_real_source_inventory_images_and_unchanged_newer_database(
    case,
):
    """Actual shared admission, synthetic filesystem/Git; only Docker is injected."""
    import subprocess

    module = load()
    common = module.common
    install, backup, m, _, new = case
    saved = backup / "install"
    shutil.rmtree(saved / ".git")
    git_env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null")

    def git(*args):
        return (
            subprocess.run(
                ["git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgsign=false"]
                + list(args),
                cwd=saved,
                env=git_env,
                check=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            .stdout.decode()
            .strip()
        )

    git("init", "-q")
    git("add", ".")
    git(
        "-c",
        "user.name=Synthetic",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "-qm",
        "synthetic-only",
    )
    m["installation"].update(
        source_sha=git("rev-parse", "HEAD"),
        branch=git("symbolic-ref", "--short", "HEAD"),
        compose_files=["docker-compose.yml"],
    )
    archive, old, _, _, _ = _image_archive(backup, False)
    os.replace(archive, backup / "images.tar")
    m["services"][0].update(container_id="a" * 64, image_id=old)
    m["services"].append(
        {
            "name": "admin_ui",
            "container_id": "b" * 64,
            "image_id": old,
            "image_name": "fixture/admin:latest",
            "running": False,
        }
    )
    m["helper_image_id"] = old
    common.write_json(
        backup / "inventory.json",
        {"schema_version": 1, "entries": common.tree_inventory(saved)},
    )
    m["inventory_sha256"] = common.digest(backup / "inventory.json")
    m["image_archive_sha256"] = common.digest(backup / "images.tar")
    common.write_json(backup / "recovery.json", m)
    runtime = FakeRuntime(module, (install, backup, m, old, new))
    before = common.tree_inventory(install)
    with pytest.raises(module.Refused, match="saved stopped service is missing"):
        module.restore(install, backup, runtime=runtime)
    assert not runtime.events and common.tree_inventory(install) == before

    class WithStoppedAdmin(FakeRuntime):
        def snapshot(self, path, manifest):
            current = super().snapshot(path, manifest)
            current["services"].append(dict(m["services"][1], image_id=new))
            return current

    runtime = WithStoppedAdmin(module, (install, backup, m, old, new))
    report = module.restore(install, backup, runtime=runtime)
    assert report["recreate_without_start"] == ["admin_ui"]
    assert report["state"] == "dry_run" and common.tree_inventory(install) == before
    report = module.restore(
        install, backup, apply=True, runtime=runtime, confirm=lambda _: True
    )
    assert (
        report["state"] == "restored"
        and common.git_identity(install)["sha"] == m["installation"]["source_sha"]
    )
    with sqlite3.connect(Path(report["preserved_post_upgrade"]) / "calls.db") as db:
        assert db.execute("select count(*) from calls").fetchone()[0] == 2


def test_orchestrated_failure_uses_real_partial_cleanup_before_source_backout(case):
    module = load()
    runtime = FakeRuntime(module, case, "load")
    cleaned = []

    def cleanup(state):
        # Failure occurred after source swap, before any old engine existed.
        gateway = module.Runtime(case[2])
        gateway.docker = lambda *args: (
            b""
            if args[0] == "ps"
            else pytest.fail("No engine exists; no health/Compose read is warranted")
        )
        module.Runtime.stop_partial(gateway, state)
        cleaned.append(True)

    runtime.stop_partial = cleanup
    with pytest.raises(module.RestoreFailed) as caught:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert caught.value.recovered and cleaned == [True]
    assert (case[0] / ".env").read_text() == "SYNTHETIC_NEWER=1\n"
    assert runtime.running == ["ai_engine"] and runtime.image == case[4]


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        "missing_tag",
        "stopped_missing_definition",
        "stopped_changed_image",
        "stopped_changed_volume",
        "stopped_matching",
        "foreign_workdir",
        "foreign_config",
        "literal_namespace",
        "transient",
        "transient_busy",
        "transient_forged",
        "transient_foreign_env",
        "transient_foreign_sibling",
    ],
)
def test_real_snapshot_includes_profiled_bot_but_refuses_foreign_ownership(
    case, invalid
):
    module = load()
    runtime = module.Runtime(case[2])
    install = case[0]
    calls = []
    rows = []
    for i, name in enumerate(["ai_engine", "ava_bot"]):
        rows.append(
            {
                "Id": str(i + 1) * 64,
                "Image": case[4],
                "Config": {
                    "Image": "fixture/" + name + ":latest",
                    "Env": [],
                    "Labels": {
                        "com.docker.compose.service": name,
                        "com.docker.compose.project.working_dir": str(install),
                        "com.docker.compose.project.config_files": str(
                            install / "docker-compose.yml"
                        ),
                    },
                },
                "State": {"Running": True},
                "Mounts": [],
                "HostConfig": {"NetworkMode": "bridge"},
            }
        )
    if invalid and invalid.startswith("stopped_"):
        rows[1]["Mounts"] = [{"Type": "volume", "Destination": "/models", "Name": "existing"}]
        rows[1]["State"]["Running"] = False
        case[2]["services"].append({
            "name": "ava_bot", "running": False, "image_name": "fixture/ava_bot:latest",
            "image_id": case[3], "container_id": "b" * 64,
        })
    if invalid == "foreign_workdir":
        rows[1]["Config"]["Labels"][
            "com.docker.compose.project.working_dir"
        ] = "/invented/unrelated"
    if invalid == "foreign_config":
        rows[1]["Config"]["Labels"][
            "com.docker.compose.project.config_files"
        ] = "/invented/unrelated.yml"

    is_transient = invalid and invalid.startswith("transient")
    if is_transient:
        for row in rows:
            row["Config"]["Labels"]["com.docker.compose.project"] = case[2][
                "installation"
            ]["project"]
        transient = ".agent/recreate-recovery/recreate-synthetic.yml"
        labels = rows[0]["Config"]["Labels"]
        base = labels["com.docker.compose.project.config_files"]
        labels["com.docker.compose.project.config_files"] = (
            base + "," + str(install / transient)
        )
        labels["org.ava.recreate-recovery"] = json.dumps(
            {
                "version": 1,
                "base_files": [base],
                "transient": transient,
                "service": "admin_ui" if invalid == "transient_forged" else "ai_engine",
            }
        )
        if invalid == "transient_foreign_sibling":
            rows[1]["Config"]["Labels"][
                "com.docker.compose.project.working_dir"
            ] = "/unrelated"
        if invalid == "transient_foreign_env":
            labels["com.docker.compose.project.environment_file"] = str(
                install / "other.env"
            )
        runtime.active_calls = lambda state: 1 if invalid == "transient_busy" else 0

    def docker(*args):
        calls.append(args)
        if args[0] == "info":
            return json.dumps({"ID": "fixture-daemon", "OSType": "linux"}).encode()
        if args[:2] == ("ps", "-aq") or args == ("ps", "-a", "-q"):
            return "\n".join(row["Id"] for row in rows).encode()
        if args[0] == "ps":
            return b""
        if args[0] == "inspect":
            return json.dumps(rows).encode()
        if args[:2] == ("image", "ls"):
            if invalid == "missing_tag":
                return b""
            return b"fixture/engine:latest\nfixture/ai_engine:latest\nfixture/ava_bot:latest\n"
        if args[:2] == ("image", "inspect"):
            assert invalid != "missing_tag", "absent mutable tags need no inspection"
            return json.dumps([{"Id": case[4]}]).encode()
        pytest.fail("Unexpected mutating gateway call " + repr(args))

    runtime.docker = docker
    runtime.run = lambda *args, **kwargs: ("c" * 40).encode()

    def compose(state, *args):
        assert args == ("--profile", "*", "config", "--format", "json")
        if invalid == "stopped_missing_definition":
            return json.dumps({"services": {"ai_engine": {}}}).encode()
        if invalid and invalid.startswith("stopped_"):
            return json.dumps({
                "volumes": {"models": {"name": "other" if invalid == "stopped_changed_volume" else "existing"}},
                "services": {
                    "ai_engine": {},
                    "ava_bot": {
                        "image": "fixture/ava_bot:new" if invalid == "stopped_changed_image" else "fixture/ava_bot",
                        "volumes": [{"type": "volume", "source": "models", "target": "/models"}],
                    },
                },
            }).encode()
        return json.dumps(
            {
                "services": {
                    "ai_engine": {},
                    "ava_bot": {
                        "profiles": ["bot"],
                        "network_mode": (
                            "container:literal"
                            if invalid == "literal_namespace"
                            else "bridge"
                        ),
                    },
                }
            }
        ).encode()

    runtime.compose = compose
    if invalid == "stopped_matching":
        snapshot = runtime.snapshot(install, case[2])
        assert snapshot["prior_running"] == ["ai_engine"]
        assert snapshot["services"][1]["volume_mounts"] == {"/models": "existing"}
    elif invalid and invalid != "missing_tag":
        with pytest.raises(module.Refused) as refusal:
            runtime.snapshot(install, case[2])
        reason = str(refusal.value)
        if invalid == "stopped_missing_definition":
            assert "absent from the current Compose configuration" in reason
        if invalid == "stopped_changed_image":
            assert "image reference differs" in reason
        if invalid == "stopped_changed_volume":
            assert "volume mappings differ" in reason
        if invalid == "transient":
            assert (
                "temporary recovery setup" in reason
                and "restore dry run again" in reason
            )
            assert (
                "--no-deps --no-build --pull never --force-recreate ai_engine" in reason
            )
            assert (
                "--env-file" in reason and case[2]["installation"]["project"] in reason
            )
            assert "recreate-synthetic.yml" not in reason
        else:
            assert "--force-recreate" not in reason
    else:
        snapshot = runtime.snapshot(install, case[2])
        assert snapshot["prior_running"] == ["ai_engine", "ava_bot"]
        if invalid == "missing_tag":
            assert snapshot["tags"] == {}
    assert not any(call[0] in {"stop", "start", "rm"} for call in calls)


def test_complete_bundle_launcher_works_from_another_directory_without_target_writes(
    tmp_path,
):
    import subprocess

    bundle = tmp_path / "bundle"
    (bundle / "upgrade_recovery").mkdir(parents=True)
    script = MODULE.parents[1] / "ava-restore-7x.sh"
    shutil.copy2(script, bundle / script.name)
    for name in [
        "backup.py",
        "restore.py",
        "common.py",
        "images.py",
        "volumes.py",
        "host_command.py",
        "backup_receipt.py",
    ]:
        shutil.copy2(MODULE.parent / name, bundle / "upgrade_recovery" / name)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        ["bash", str(bundle / script.name), "--help"],
        cwd=elsewhere,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert (
        result.returncode == 0
        and b"--dry-run" in result.stdout
        and b"--apply" in result.stdout
    )
    assert not list(elsewhere.iterdir())
    assert not list(bundle.rglob("__pycache__"))


@pytest.mark.parametrize("interrupt_name", ["SIGTERM", "SIGHUP", "SIGINT"])
def test_real_signal_after_stop_recovers_candidate(tmp_path, interrupt_name):
    import subprocess

    code = r"""
import os, pathlib, runpy, signal, sys
namespace=runpy.run_path(sys.argv[1])
module=namespace['load']()
case=namespace['case'].__wrapped__(pathlib.Path(sys.argv[2]))
runtime=namespace['FakeRuntime'](module,case)
stop=runtime.stop
sent=[False]
def interrupt(state):
    stop(state)
    if not sent[0]:
        sent[0]=True
        os.kill(os.getpid(),getattr(signal,sys.argv[3]))
runtime.stop=interrupt
original_start=runtime.start
def interrupt_backout(state, services):
    # A terminal signal reaches the whole foreground group, including Docker.
    import subprocess
    proc = subprocess.run([sys.executable, "-B", "-c",
        "import os,signal;os.killpg(os.getpgrp(),signal." + sys.argv[3] + ");print('cleanup child finished')"],
        stdout=subprocess.PIPE)
    assert proc.returncode == 0 and b"cleanup child finished" in proc.stdout
    return original_start(state, services)
runtime.start=interrupt_backout
real_restore=module.restore
def injected(install,backup,**kwargs):
    return real_restore(install,backup,apply=True,runtime=runtime,verifier=lambda _:case[2],confirm=lambda _:True)
module.restore=injected
assert module.main(['--install',str(case[0]),'--backup',str(case[1]),'--apply'])==2
assert sent[0] and runtime.running==['ai_engine'] and runtime.image==case[4]
assert (case[0]/'.env').read_text()=='SYNTHETIC_NEWER=1\n'
print('SIGTERM_BACKOUT_VERIFIED')
"""
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    result = subprocess.run(
        [
            os.sys.executable,
            "-B",
            "-c",
            code,
            str(Path(__file__).resolve()),
            str(tmp_path),
            interrupt_name,
        ],
        cwd=MODULE.parents[2],
        start_new_session=True,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr.decode()
    assert b"SIGTERM_BACKOUT_VERIFIED" in result.stdout


@pytest.mark.parametrize("custom", [False, True])
def test_restore_prints_exact_host_engine_command_and_old_admin_warning(
    case, custom, monkeypatch, capsys
):
    import shlex

    module = load()
    install, backup, manifest = case[:3]
    if custom:
        # Exercise shell quoting without changing the supported saved-file policy.
        renamed = install.parent / "operator's install ; keep"
        install.rename(renamed)
        case = (renamed, *case[1:])
        install = renamed
        manifest["installation"]["path"] = str(install)
        (install / "docker-compose.override.yml").write_text("services: {}\n")
        manifest["installation"]["compose_files"] = [
            "docker-compose.yml",
            "docker-compose.override.yml",
        ]
    else:
        manifest["installation"]["compose_files"] = [
            str(install / "docker-compose.yml")
        ]
    runtime = FakeRuntime(module, case)
    real_restore = module.restore
    monkeypatch.setattr(
        module,
        "restore",
        lambda i, b, **kw: real_restore(
            i, b, runtime=runtime, verifier=lambda _: manifest
        ),
    )
    assert module.main(["--install", str(install), "--backup", str(backup)]) == 0
    output = capsys.readouterr()
    report = json.loads(output.out)
    command = report["host_engine_recreate_command"]
    args = shlex.split(command)
    docker = args.index("docker")
    assert args[docker:] == [
        "docker",
        "--host",
        manifest["installation"]["docker_host"],
        "compose",
        "--project-directory",
        str(install),
        "--env-file",
        str(install / ".env"),
        "-p",
        manifest["installation"]["project"],
        *[
            part
            for file in manifest["installation"]["compose_files"]
            for part in ["-f", str(install / file)]
        ],
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        "--force-recreate",
        "ai_engine",
    ]
    assert args[:docker] == [
        "env",
        *[
            part
            for key in [
                "COMPOSE_FILE",
                "COMPOSE_PROJECT_NAME",
                "COMPOSE_PROFILES",
                "COMPOSE_PATH_SEPARATOR",
                "COMPOSE_REMOVE_ORPHANS",
                "COMPOSE_ENV_FILES",
                "COMPOSE_DISABLE_ENV_FILE",
                "DOCKER_CONTEXT",
                "DOCKER_HOST",
                "DOCKER_TLS_VERIFY",
                "DOCKER_CERT_PATH",
                "DOCKER_API_VERSION",
            ]
            for part in ["-u", key]
        ],
    ]
    assert command in output.err
    assert "7.7.5" in output.err and "not ready" in output.err
    assert "override" in output.err and "host" in output.err and "8.0" in output.err
    assert runtime.events == ["preflight"]


def test_rename_interrupt_after_original_is_moved_recovers_it(case, monkeypatch):
    module = load()
    runtime = FakeRuntime(module, case)
    rename = os.rename

    def drop_after_rename(source, dest):
        rename(source, dest)
        if Path(source) == case[0] and Path(dest).name == "post-upgrade":
            raise module.InterruptedRestore("Session disconnected.")

    monkeypatch.setattr(os, "rename", drop_after_rename)
    with pytest.raises(module.RestoreFailed) as caught:
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert caught.value.recovered
    assert "Session disconnected" in str(caught.value)
    assert caught.value.directory in str(caught.value)
    assert (case[0] / ".env").read_text() == "SYNTHETIC_NEWER=1\n"
    assert (
        json.loads((Path(caught.value.directory) / "transaction.json").read_text())[
            "phase"
        ]
        == "backed_out"
    )


def test_next_restore_detects_and_recovers_a_crash_between_renames(case):
    # Kill a child in the actual rename window. The control process keeps no Python
    # exception or in-memory 'swapped' flag from the abandoned transaction.
    module = load()
    import subprocess

    script = """
import json, os, runpy, sys
from pathlib import Path
ns = runpy.run_path(sys.argv[1])
module = ns["load"]()
install, backup, manifest, old, new = json.loads(sys.argv[2])
case = (Path(install), Path(backup), manifest, old, new)
rename = os.rename
def power_cut(source, dest):
    rename(source, dest)
    if Path(source) == case[0] and Path(dest).name == "post-upgrade":
        os._exit(73)
os.rename = power_cut
ns["run"](module, case, ns["FakeRuntime"](module, case), apply=True, confirm=lambda _: True)
"""
    killed = subprocess.run(
        [
            os.sys.executable,
            "-B",
            "-c",
            script,
            __file__,
            json.dumps(case, default=str),
        ],
        cwd=MODULE.parents[2],
        capture_output=True,
    )
    assert killed.returncode == 73, killed.stderr.decode()
    assert not case[0].exists()
    runtime = FakeRuntime(module, case)
    runtime.running = []
    report = run(module, case, runtime)
    assert report["state"] == "interrupted_restore" and not report["writes_performed"]
    assert not case[0].exists()
    case[0].mkdir()
    (case[0] / "operator-file").write_text("unrelated replacement")
    with pytest.raises(module.Refused, match="identity"):
        run(module, case, runtime, apply=True, confirm=lambda _: True)
    assert sorted(path.name for path in case[0].iterdir()) == ["operator-file"]
    assert not runtime.events
    case[0].rename(case[0].parent / "unrelated-checkout")
    assert (
        run(
            module,
            case,
            runtime,
            apply=True,
            confirm=lambda phrase: phrase.startswith("BACK OUT "),
        )["state"]
        == "backed_out"
    )
    assert runtime.running == ["ai_engine"] and runtime.image == case[4]
    assert (case[0] / ".env").read_text() == "SYNTHETIC_NEWER=1\n"


@pytest.mark.parametrize("backout", [False, True])
def test_restore_rebinds_stopped_container_without_running_it(case, monkeypatch, backout):
    module = load()
    manifest = case[2]
    stopped = dict(name="local_ai_server", running=False, image_id=case[3],
                   image_name="fixture/local:latest")
    manifest["services"].append(stopped)
    runtime = module.Runtime(manifest)
    state = dict(manifest, backout=backout)
    calls = []
    monkeypatch.setattr(runtime, "compose", lambda state, *args: calls.append(args))
    monkeypatch.setattr(runtime, "verify_started", lambda state, row: None)
    runtime.start(state, ["ai_engine"])
    assert calls == [
        ("up", "-d", "--no-deps", "--no-build", "--pull", "never", "--force-recreate", "ai_engine"),
        ("up", "--no-start", "--no-deps", "--no-build", "--pull", "never", "--force-recreate", "local_ai_server"),
    ]
    live = [dict(row) for row in manifest["services"]]
    monkeypatch.setattr(runtime, "snapshot", lambda *args: {"services": live})
    runtime.verify(state, ["ai_engine"])
    live[-1]["image_id"] = case[4]
    with pytest.raises(module.Refused, match="stopped"):
        runtime.verify(state, ["ai_engine"])
    live[-1]["image_id"] = case[3]
    live[-1]["volume_mounts"] = {"/app/models": "newer"}
    with pytest.raises(module.Refused, match="volume mappings"):
        runtime.verify(state, ["ai_engine"])


def test_stopped_container_identity_is_required_even_when_tag_matches():
    module = load()
    saved = dict(name="local_ai_server", image_id="old", running=False)
    expected = {"local_ai_server": saved}
    for rows in ([], [dict(saved, running=True)], [dict(saved, image_id="new")]):
        with pytest.raises(module.Refused, match="stopped"):
            module._verify_stopped(expected, rows)
    module._verify_stopped(expected, [saved, dict(saved, name="untouched")])
