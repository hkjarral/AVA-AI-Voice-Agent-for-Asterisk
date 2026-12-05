"""Independent installation observations retain strict mutation bindings."""
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.append(str(ROOT))
from tests.test_upgrade_prep_collection import project
from tests.test_upgrade_prep_account_generation import users_source


@pytest.mark.asyncio
async def test_missing_engine_profile_keeps_actual_readable_accounts_and_agents(tmp_path):
    from services import upgrade_prep
    database = project(tmp_path)
    users = users_source(tmp_path)
    value = await upgrade_prep.read_installed_preparation_observations(
        tmp_path, database, users, engine_profile=None)
    assert value['observations']['accounts']['reason'] == 'accounts_readable'
    assert value['observations']['config_agents']['reason'] == 'config_agents_compatible'
    assert value['observations']['active_calls']['reason'] == 'calls_unavailable'
    assert value['engine_identity']['source_state'] == 'unavailable'


def checkout(tmp_path):
    subprocess.run(['git', 'init', '-q', str(tmp_path)], check=True)
    (tmp_path/'tracked').write_text('fixture\n')
    subprocess.run(['git','-C',str(tmp_path),'add','tracked'],check=True)
    return tmp_path


def test_ownership_inventory_does_not_require_backup_or_engine(tmp_path):
    from services.upgrade_prep_ownership import observe, _identity
    root = checkout(tmp_path)
    before = {str(p):_identity(p.stat()) for p in (root/'.git').rglob('*')}
    assert observe(root)['reason'] == 'ownership_matches'
    after = {str(p):_identity(p.stat()) for p in (root/'.git').rglob('*')}
    assert before == after
    assert not (root/'.agent').exists()
    assert not (root/'data').exists()


@pytest.mark.parametrize('kind',['git_symlink','state_symlink','tracked_parent_symlink','oversized'])
def test_ownership_inventory_refuses_unsupported_scope(tmp_path,kind):
    from services.upgrade_prep_ownership import observe
    root = checkout(tmp_path)
    if kind == 'git_symlink':
        (root/'.git').rename(root/'elsewhere')
        (root/'.git').symlink_to(root/'elsewhere',target_is_directory=True)
    elif kind == 'state_symlink':
        (root/'.agent').symlink_to(root/'.git',target_is_directory=True)
    elif kind == 'tracked_parent_symlink':
        (root/'nested').mkdir();(root/'nested/file').write_text('fixture')
        subprocess.run(['git','-C',str(root),'add','nested/file'],check=True)
        (root/'nested').rename(root/'saved')
        (root/'nested').symlink_to(root/'saved',target_is_directory=True)
    else:
        for i in range(20):(root/'.git'/str(i)).touch()
    value = observe(root, limit=10 if kind=='oversized' else 10000)
    assert value['state'] == 'not_observed'
    assert value['reason'] == 'ownership_unavailable'


@pytest.mark.asyncio
async def test_private_diagnostics_are_fixed_codes_and_do_not_enter_observations(tmp_path,caplog):
    from services import upgrade_prep
    import logging
    database = project(tmp_path)
    users = users_source(tmp_path)
    with caplog.at_level(logging.INFO,logger='services.upgrade_prep'):
        value = await upgrade_prep.read_installed_preparation_observations(tmp_path,database,users,engine_profile=None)
    assert 'prepare8_phase=accounts' in caplog.text
    assert 'prepare8_phase=agents_database' in caplog.text
    assert 'prepare8_phase=engine_selection' in caplog.text
    assert all(secret not in caplog.text for secret in ('synthetic-private',str(tmp_path),'$pbkdf2'))
    assert 'diagnostics' not in value


@pytest.mark.parametrize('override',['GIT_INDEX_FILE','GIT_WORK_TREE','GIT_DIR','GIT_CONFIG_COUNT'])
def test_ownership_inventory_cannot_be_redirected_by_git_environment(tmp_path,monkeypatch,override):
    from services.upgrade_prep_ownership import observe
    root=tmp_path/'checkout';root.mkdir();checkout(root)
    (root/'nested').mkdir();(root/'nested/file').write_text('fixture')
    subprocess.run(['git','-C',str(root),'add','nested/file'],check=True)
    (root/'nested').rename(root/'saved')
    (root/'nested').symlink_to(root/'saved',target_is_directory=True)
    other=tmp_path/'other';other.mkdir();checkout(other)
    if override=='GIT_INDEX_FILE':monkeypatch.setenv(override,str(tmp_path/'unrelated-index'))
    elif override=='GIT_WORK_TREE':monkeypatch.setenv(override,str(other))
    elif override=='GIT_DIR':monkeypatch.setenv(override,str(other/'.git'))
    else:
        monkeypatch.setenv('GIT_CONFIG_COUNT','1')
        monkeypatch.setenv('GIT_CONFIG_KEY_0','core.worktree')
        monkeypatch.setenv('GIT_CONFIG_VALUE_0',str(other))
    assert observe(root)['reason']=='ownership_unavailable'
