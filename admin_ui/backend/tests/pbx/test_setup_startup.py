from contextlib import asynccontextmanager
from unittest.mock import Mock
import pytest
from services import pbx_journal as journal, connection_check


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [False, True])
async def test_restart_requires_explicit_cleanup_and_keeps_admin_available(setup_runtime, monkeypatch, damaged, caplog):
    import main
    from services import alerts, admin_state_migration, config_writers, service_identities, engine_pairing, pbx_launcher
    from migrations import m4_agent_text
    for target, attr in (
        (main,"_upgrade_existing_agent_store"), (main.auth,"remember_recovery_versions"),
        (admin_state_migration,"migrate_admin_state"), (config_writers,"refresh_history"),
        (service_identities,"ensure_service_token"), (engine_pairing,"ensure_pairing"),
        (m4_agent_text,"run_pending"),
    ):
        monkeypatch.setattr(target, attr, lambda *a, **kw: None)

    @asynccontextmanager
    async def background():
        yield
    monkeypatch.setattr(alerts, "background", background)
    helper = Mock(side_effect=AssertionError("no PBX activity at startup"))
    monkeypatch.setattr(pbx_launcher, "run_helper", helper)
    with journal.lock():
        row = journal.create("c"*32, "fixture-admin", action="apply")
    if damaged:
        (journal._root()/"index.json").write_text("private fixture")
    async with main._lifespan(main.app):
        facts = await connection_check._setup()
        if damaged:
            assert facts.journal == "damaged" and "private fixture" not in caplog.text
        else:
            assert facts.journal == "interrupted"
            assert journal.open_run()["run_id"] == row["run_id"]
    helper.assert_not_called()


@pytest.mark.asyncio
async def test_unconfigured_journal_cannot_attest_clear(monkeypatch, setup_runtime):
    assert (await connection_check._setup()).journal == "clear"
    monkeypatch.delenv("AAVA_ADMIN_STATE_DIR")
    assert (await connection_check._setup()).journal is None
