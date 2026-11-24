import asyncio
import io
from types import SimpleNamespace
import pytest

from services import pbx_console as console, pbx_setup
from services.pbx_host_identity import HOST_CLI


def test_console_identity_is_local_only():
    actor = pbx_setup._actor(HOST_CLI, write=True)
    assert actor.type == "system" and actor.principal_id == HOST_CLI.id
    with pytest.raises(pbx_setup.Refused):
        pbx_setup._actor(SimpleNamespace(kind=HOST_CLI.kind, id=HOST_CLI.id),write=True)


@pytest.mark.asyncio
async def test_setup_previews_before_consent_and_shares_candidate_process(monkeypatch, setup_runtime):
    monkeypatch.setattr(pbx_setup,"_runtime",lambda given: setup_runtime)
    output = io.StringIO()
    assert await console.execute("setup", yes=False, source=io.StringIO(""), output=output) != 0
    assert "extensions_custom.conf" in output.getvalue() and not setup_runtime.actions
    assert await console.execute("setup", yes=False, source=io.StringIO("yes\n"), output=output) == 0
    assert "applied" in output.getvalue() and b"ASTERISK_ARI_PASSWORD=" in setup_runtime.env
    assert setup_runtime.probes[-1][1] not in output.getvalue()
    assert await console.execute("undo", yes=False, source=io.StringIO("no\n"), output=output) != 0
    assert setup_runtime.env != setup_runtime.original_env
    assert await console.execute("undo", yes=True, source=io.StringIO(), output=output) == 0
    assert setup_runtime.env == setup_runtime.original_env


@pytest.mark.asyncio
async def test_cli_never_authorizes_overwriting_external_edits_with_yes(monkeypatch):
    from unittest.mock import AsyncMock
    target = SimpleNamespace(path="/fixture/config",masked_preview="masked",masked_diff="reviewed diff",
                             needs_decision=True,warnings=[])
    preview = SimpleNamespace(plan_id="a"*32,plan=SimpleNamespace(status="needs_decision",targets=[target]))
    monkeypatch.setattr(pbx_setup, "preview", AsyncMock(return_value=preview))
    apply = AsyncMock()
    monkeypatch.setattr(pbx_setup, "apply",apply)
    output = io.StringIO()
    assert await console.execute("setup", yes=True, source=io.StringIO(), output=output) != 0
    assert "reviewed diff" in output.getvalue()
    apply.assert_not_awaited()


@pytest.mark.asyncio
async def test_status_of_damaged_journal_shows_private_copy_commands_and_path_without_modification(setup_runtime):
    from services import pbx_journal as journal
    with journal.lock():
        row=journal.create("8"*32,"admin",action="apply")
    path=journal._folder(row["run_id"])/"journal.json"
    path.write_text("{invalid-secret")
    output=io.StringIO()
    assert await console.execute("status",yes=False,source=io.StringIO(),output=output)==1
    assert str(path.parent) in output.getvalue() and "docker cp" in output.getvalue()
    assert "invalid-secret" not in output.getvalue() and path.read_text()=="{invalid-secret"


@pytest.mark.asyncio
async def test_console_extension_options_use_shared_preview(monkeypatch):
    from io import StringIO
    from services import pbx_console, pbx_setup

    async def preview(actor, *, test_extension):
        assert actor is pbx_console.HOST_CLI
        assert test_extension == {'number':'0091','agent':'desk'}
        raise pbx_setup.Refused('extension_occupied')

    monkeypatch.setattr(pbx_setup, 'preview', preview)
    with pytest.raises(pbx_setup.Refused, match='extension_occupied'):
        await pbx_console.execute('setup', yes=False, source=StringIO(''), output=StringIO(), test_extension='0091', agent='desk')
