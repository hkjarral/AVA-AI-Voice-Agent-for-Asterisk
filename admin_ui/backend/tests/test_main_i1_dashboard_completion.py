"""The merged catalog accepts validated dialplan completion without a route Issue."""
import copy
import json
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException
from api import config as config_api
from services import dashboard


def configured_completion():
    config = yaml.safe_load(Path(config_api.settings.CONFIG_PATH).read_text())
    config.setdefault('tools', {}).setdefault('transfer', {})['destinations'] = {
        'menu': {'type': 'dialplan', 'target': 's', 'dialplan_context': 'ava-menu', 'priority': 2}}
    config['tools'].setdefault('hangup_call', {})['completion'] = {
        'destination_keys': ['menu'], 'default_next_step': 'menu'}
    config['providers']['local'] = {'type': 'local', 'enabled': True}
    return config


def test_real_validator_and_dashboard_catalog_accept_dialplan_completion():
    config = configured_completion()
    config_api._validate_ai_agent_config(yaml.safe_dump(config))
    row = {'slug': 'menu_agent', 'display_name': 'Menu Agent', 'provider': 'local', 'is_active': 1,
           'tool_configs_json': json.dumps({'hangup_call': {'destination_keys': ['menu'], 'default_next_step': 'menu'}})}
    result = dashboard.agent_catalog([row], config, credential_presence=lambda *_: True)
    assert result['state'] == 'ready'
    assert result['issues'] == 0 and result['rows'][0]['issues'] == []


@pytest.mark.parametrize('change', [{'dialplan_context': ''}, {'priority': 0}, {'type': 'invented'}])
def test_real_validator_rejects_malformed_completion_before_catalog_claims(change):
    config = copy.deepcopy(configured_completion())
    config['tools']['transfer']['destinations']['menu'].update(change)
    with pytest.raises(HTTPException):
        config_api._validate_ai_agent_config(yaml.safe_dump(config))
