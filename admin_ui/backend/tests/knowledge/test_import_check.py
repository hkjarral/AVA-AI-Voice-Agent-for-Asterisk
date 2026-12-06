import subprocess
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize("refused", [False, True])
def test_worker_preflight_uses_conversion_confinement_without_opening_input(monkeypatch, refused):
    import knowledge_convert_worker as worker

    confine = Mock(side_effect=OSError("Landlock unavailable") if refused else None)
    monkeypatch.setattr(worker, "confine", confine)
    monkeypatch.setattr(worker, "convert_document", Mock(side_effect=AssertionError("unexpected parser")))
    monkeypatch.setattr(worker.sys, "stdin", object())
    monkeypatch.setattr(worker.sys, "argv", ["worker", "--check"])
    assert worker.main() == (2 if refused else 0)
    confine.assert_called_once()


@pytest.mark.parametrize("exit_code,expected", [(0,"ready"), (2,"unavailable"), (1,"unknown")])
def test_admin_probe_reports_readiness_without_an_upload(monkeypatch, exit_code, expected):
    from services import knowledge_import_check as probe
    run = Mock(return_value=subprocess.CompletedProcess([], exit_code))
    monkeypatch.setattr(probe.subprocess, "run", run)
    assert probe.check()["status"] == expected
    args, kwargs = run.call_args
    assert args[0][-1] == "--check" and "-I" in args[0]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert kwargs["timeout"] <= 5


def test_admin_probe_timeout_is_actionable(monkeypatch):
    from services import knowledge_import_check as probe
    monkeypatch.setattr(probe.subprocess, "run", Mock(side_effect=subprocess.TimeoutExpired("fixture", 5)))
    result = probe.check()
    assert result["status"] == "unknown" and "New note" in result["message"]
