"""Only the actual preceding effective definition can create rollback inputs."""
import json
from pathlib import Path
import sys

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from optional_capture import capture_before_checkout


def test_capture_preceding_definition_once_before_checkout(tmp_path):
    old={'name':'synthetic','services':{'ava_agent':{'image':'old:mutable','environment':{'SETTING':'preceding'},
         'volumes':[{'type':'volume','source':'agent_private','target':'/var/lib/ava-agent'}]}},'volumes':{},'networks':{}}
    operations=[]
    def run(args):
        operations.append(args)
        if 'config' in args:return json.dumps(old)
        if args[:2]==['ps','-aq']:return 'synthetic-id'
        if args[:2]==['volume','ls']:return 'synthetic_agent_private'
        if args[0]=='inspect':return json.dumps([{'Image':'sha256:'+'a'*64}])
        raise AssertionError(args)
    assert capture_before_checkout(tmp_path,['compose','-p','synthetic'],run=run)
    path=tmp_path/'.ava-rollback-ag2.json';before=path.read_bytes()
    old['services']['ava_agent']['environment']['SETTING']='new checkout'
    assert capture_before_checkout(tmp_path,run=run)
    assert path.read_bytes()==before
    assert json.loads(before)['compose']['services']['ava_agent']['environment']=={'SETTING':'preceding'}
    assert path.stat().st_mode&0o777==0o600
    assert all(args[0] not in ('stop','run','up','build','pull') for args in operations)


def test_released_and_bot_only_layouts_never_consult_manifest(tmp_path):
    (tmp_path/'.ava-rollback-ag2.json').write_text('irrelevant, invalid retained file')
    assert not capture_before_checkout(tmp_path,run=lambda args:json.dumps({'services':{'ava_bot':{}},'name':'synthetic'}))


def test_embedded_capture_helpers_equal_shipped_helpers_and_core_keeps_orphans():
    for name in ('optional_capture.py','optional_rollback.py'):
        assert (ROOT/'scripts'/name).read_bytes()==(ROOT/'cli/internal/optionalpackage'/name).read_bytes()
    cli=(ROOT/'cli/cmd/agent/update.go').read_text()
    assert cli.index('captureOptionalBeforeCheckout(ctx)')<cli.index('if err := savePendingDockerActions(ctx)')
    assert '"--remove-orphans"' not in cli
    assert '--remove-orphans' not in (ROOT/'updater/run.sh').read_text()
