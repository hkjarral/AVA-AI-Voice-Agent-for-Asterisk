"""Disposable packaged fixtures retain the native Admin persistent-state contract."""
import ast
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import pytest

ROOT = Path(__file__).resolve().parents[1]
RIGS = ['admin_ui/backend/tests/rigs/prepare8_packaged.py', 'tests/rigs/update_recover_identity.py']

@pytest.fixture(params=RIGS)
def rig(request):
    spec = importlib.util.spec_from_file_location('fixture_state_rig', ROOT/request.param)
    module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
    return module

def test_state_volume_refuses_existing_resource_before_create_or_cleanup(rig, monkeypatch):
    calls=[]
    monkeypatch.setattr(rig.subprocess, 'run', lambda *a, **kw:SimpleNamespace(returncode=0))
    with pytest.raises(RuntimeError, match='existing'):
        rig.create_admin_state_volume(lambda *args:calls.append(args), 'synthetic-state', 'synthetic-owner')
    assert calls == []

def test_created_state_volume_has_owner_label_and_checked_cleanup(rig, monkeypatch):
    calls=[]
    monkeypatch.setattr(rig.subprocess, 'run', lambda *a, **kw:SimpleNamespace(returncode=1))
    def run(*args):
        calls.append(args)
        return 'synthetic-owner' if args[:3] == ('docker','volume','inspect') else ''
    name=rig.create_admin_state_volume(run, 'synthetic-state', 'synthetic-owner')
    rig.remove_admin_state_volume(run, name, 'synthetic-owner')
    assert calls[0] == ('docker','volume','create','--label','io.ava.fixture=synthetic-owner','synthetic-state')
    assert calls[-1] == ('docker','volume','rm','synthetic-state')

def test_cleanup_refuses_foreign_volume_and_propagates_failure(rig):
    calls=[]
    def foreign(*args): calls.append(args); return 'foreign-owner'
    with pytest.raises(RuntimeError,match='ownership'):
        rig.remove_admin_state_volume(foreign, 'synthetic-state', 'synthetic-owner')
    assert len(calls)==1
    def failed(*args):
        if args[:3] == ('docker','volume','inspect'):return 'synthetic-owner'
        raise RuntimeError('synthetic removal failure')
    with pytest.raises(RuntimeError,match='removal failure'):
        rig.remove_admin_state_volume(failed, 'synthetic-state', 'synthetic-owner')

@pytest.mark.parametrize('path', RIGS)
def test_seed_and_normal_service_share_explicit_state_volume(path):
    source=(ROOT/path).read_text()
    assert source.count("state_volume+':/var/lib/ava-admin'") == 2
    assert 'create_admin_state_volume(' in source and 'remove_admin_state_volume(' in source
    assert 'AAVA_ADMIN_STATE_DIR=' not in source

def test_engine_fixture_initializes_the_real_handler_pre_stasis_state():
    tree=ast.parse((ROOT/RIGS[0]).read_text())
    engine=next(node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name=='engine')
    assert any(isinstance(node,ast.Assign) and any(ast.unparse(target)=='instance._pre_stasis_channels' for target in node.targets)
               and ast.unparse(node.value)=='set()' for node in ast.walk(engine))


def test_prepare_capacity_diagnostic_excludes_raw_docker_output(monkeypatch):
    spec = importlib.util.spec_from_file_location('prepare_rig', ROOT / RIGS[0])
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def evidence(*args, **kwargs):
        assert args[:3] == ('exec', '--user', 'appuser')
        compile(args[-1], '<diagnostic>', 'exec')
        return 'docker exit 125 [1]\nsecret-value\nprobe lines [34, 12]\nhelper lines [sensitive]'

    monkeypatch.setattr(module, 'bounded_docker_evidence', evidence)
    assert module.diagnose_server_refusal() == ['docker exit 125 [1]', 'probe lines [34, 12]']
