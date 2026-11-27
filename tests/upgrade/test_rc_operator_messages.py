"""Pure preview and CLI wording: invented evidence, no Docker or signals sent."""

import copy
import json
from pathlib import Path
import pytest
from scripts.upgrade_recovery import backup, common, restore


def plan(tmp_path, engine_running=True, engine_present=True, absent_image=False):
    services = [
        {
            "name": "admin_ui",
            "image_id": "sha256:" + "1" * 64,
            "image_name": "invented/admin:old",
            "running": True,
        },
        {
            "name": "local_ai_server",
            "image_id": "sha256:" + "2" * 64,
            "image_name": "invented/local:old",
            "running": False,
        },
    ]
    if engine_present:
        services.append(
            {
                "name": "ai_engine",
                "image_id": "sha256:" + "3" * 64,
                "image_name": "invented/engine:old",
                "running": engine_running,
            }
        )
    return {
        "installation": {
            "path": str(tmp_path / "install"),
            "compose_environment": {"PRIVATE_VALUE": "never printed"},
        },
        "services": services,
        "prior_running": [row["name"] for row in services if row["running"]],
        "volumes": [],
        "compose_images": [
            {
                "service": "admin_ui",
                "image_name": "invented/admin:old",
                "image_id": "sha256:" + "1" * 64,
            },
            {
                "service": "ai_engine",
                "image_name": "invented/engine:old",
                "image_id": "sha256:" + "3" * 64,
            },
            {
                "service": "local_ai_server",
                "image_name": "invented/local:old",
                "image_id": None if absent_image else "sha256:" + "2" * 64,
            },
        ],
    }


@pytest.mark.parametrize("engine_present", [True, False])
def test_stopped_or_absent_engine_is_explicit_without_starting_it(
    tmp_path, engine_present
):
    evidence = plan(tmp_path, engine_running=False, engine_present=engine_present)
    original = copy.deepcopy(evidence)
    result = backup.preview(evidence, tmp_path / "new-copy")
    assert evidence == original
    assert result["engine_running_at_backup"] is False
    assert result["not_running_at_backup"] == ["ai_engine", "local_ai_server"]
    assert "ai_engine was not running" in result["service_restore_notice"]
    assert "will not start it" in result["service_restore_notice"]
    assert result["prior_running"] == ["admin_ui"]
    assert "never printed" not in json.dumps(result)


def test_running_engine_notice_does_not_claim_call_readiness(tmp_path):
    result = backup.preview(plan(tmp_path), tmp_path / "new-copy")
    assert result["engine_running_at_backup"] is True
    assert result["not_running_at_backup"] == ["local_ai_server"]
    assert "only" in result["service_restore_notice"].lower()
    assert "call readiness" in result["service_restore_notice"]


def test_missing_configured_image_names_and_late_refusal_are_explicit(tmp_path):
    evidence = plan(tmp_path, absent_image=True)
    result = backup.preview(evidence, tmp_path / "new-copy")
    assert result["absent_configured_images"] == [
        {"service": "local_ai_server", "image_name": "invented/local:old"}
    ]
    notice = result["image_recovery_limit"]
    assert "invented/local:old" in notice and "local_ai_server" in notice
    assert "restore will refuse" in notice
    assert "before upgrading" in notice
    assert "not delete" in notice
    present = backup.preview(plan(tmp_path), tmp_path / "new-copy")
    assert present["absent_configured_images"] == []
    assert present["image_recovery_limit"] is None


def test_apply_call_confirmation_contains_stopped_engine_notice_without_changing_phrase(
    tmp_path, monkeypatch
):
    evidence = plan(tmp_path, engine_running=False)
    monkeypatch.setattr(
        common, "checked_paths", lambda *a: (tmp_path / "install", tmp_path / "copy")
    )
    monkeypatch.setattr(common, "validate_restore_contract", lambda *a: None)
    monkeypatch.setattr(backup, "_check_interrupted_backup", lambda *a, **kw: None)
    runtime = type("Runtime", (), {"observe": lambda self, _: evidence})()
    prompts = []

    def decline(text):
        prompts.append(text)
        return "not confirmed"

    with pytest.raises(common.Refused, match="not confirmed"):
        backup.run(
            "/invented/install",
            "/invented/copy",
            apply=True,
            runtime=runtime,
            prompt=decline,
            interactive=True,
        )
    assert len(prompts) == 1
    assert (
        "ai_engine was not running" in prompts[0] and "will not start it" in prompts[0]
    )
    assert prompts[0].endswith("Type CALLS BLOCKED AND FINISHED: ")


@pytest.mark.parametrize("module", [backup, restore], ids=["backup", "restore"])
@pytest.mark.parametrize("mode", [[], ["--dry-run"]], ids=["default", "explicit"])
def test_dry_run_prints_terminal_install_start_and_reattach_advice_without_apply(
    tmp_path, monkeypatch, capsys, module, mode
):
    calls = []

    def read_only(*args, **kwargs):
        calls.append(kwargs)
        return {"state": "dry_run", "dry_run": True}

    monkeypatch.setattr(module, "run" if module is backup else "restore", read_only)

    def no_handlers(*args, **kwargs):
        raise AssertionError("dry run must not install apply signal handlers")

    monkeypatch.setattr(common, "handling_interrupts", no_handlers)
    assert (
        module.main(
            [
                "--install",
                str(tmp_path / "install"),
                "--backup",
                str(tmp_path / "backup"),
                *mode,
            ]
        )
        == 0
    )
    output = capsys.readouterr()
    assert json.loads(output.out)["dry_run"] is True
    assert "apt-get update && apt-get install tmux" in output.err
    assert "tmux new -s ava-upgrade" in output.err
    assert "sudo -i" in output.err and "tmux attach -t ava-upgrade" in output.err
    assert "rootless" in output.err and "screen" in output.err
    assert len(calls) == 1 and calls[0].get("apply", False) is False


@pytest.mark.parametrize("module", [backup, restore], ids=["backup", "restore"])
def test_ctrl_c_dry_run_says_only_this_read_only_command_did_not_change_installation(
    tmp_path, monkeypatch, capsys, module
):

    def cancelled(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(module, "run" if module is backup else "restore", cancelled)
    try:
        code = module.main(
            [
                "--install",
                str(tmp_path / "install"),
                "--backup",
                str(tmp_path / "backup"),
                "--dry-run",
            ]
        )
    except KeyboardInterrupt:
        pytest.fail("dry-run Ctrl-C escaped instead of safe CLI guidance")
    output = capsys.readouterr()
    assert code == 2
    assert "dry run cancelled" in output.err.lower()
    assert "No installation changes were made by this dry run." in output.err
    assert "local paths or backup could not be verified" not in output.err


def test_final_printed_summary_names_stopped_engine_and_absent_optional_image_without_schema_change(
    tmp_path, monkeypatch, capsys
):
    target = tmp_path / "backup"
    target.mkdir()
    summary = {
        "source_commit": "a" * 40,
        "running_service_images": {"admin_ui": "sha256:" + "1" * 64},
        "database_counts": {},
        "legacy_login_count": 1,
    }
    common.write_json(target / "operator-summary.json", summary)
    result = plan(tmp_path, engine_running=False, absent_image=True)
    result["sqlite"] = []
    monkeypatch.setattr(backup, "run", lambda *a, **kw: result)
    assert (
        backup.main(
            ["--install", str(tmp_path / "install"), "--backup", str(target), "--apply"]
        )
        == 0
    )
    output = capsys.readouterr().out
    assert "ai_engine was not running" in output and "will not start it" in output
    assert "invented/local:old" in output and "restore will refuse" in output
    assert "exact prior services were resumed" in output
    assert common.read_json(target / "operator-summary.json") == summary
