"""Fast guardrails for the disposable stack; these are not the composed gate."""
import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def module(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / (name + '.py'))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def test_rig_has_no_published_ports_and_isolated_network():
    config = module('rig').configuration('ava-qualification-synthetic-test', '/tmp/synthetic',
                                        '/tmp/source', 'sha256:' + 'a' * 64,
                                        'sha256:' + 'b' * 64)
    assert all(not s.get('ports') for s in config['services'].values())
    assert config['networks']['qualification']['internal'] is True
    assert config['services']['admin_ui']['image'].startswith('sha256:')
    assert config['services']['ava_bot']['mem_limit'] == '256m'


def test_report_never_silently_counts_unrun_or_partial_cases():
    rig = module('rig')
    assert rig.passed({'result': 'pass', 'layer': 'unit'}, 'compose') is False
    assert rig.passed({'result': 'not_run', 'layer': 'compose'}, 'compose') is False
    assert rig.passed({'result': 'pass', 'layer': 'compose'}, 'compose') is True


def test_gate_includes_expanded_removal_and_live_flows():
    rig = module('rig')
    assert set(('K1', 'K2', 'K3', 'K4', 'K5', 'flow1', 'flow3', 'flow6', 'flow7')) <= set(rig.GATE)


def test_gate_is_fail_closed_for_partial_or_wrong_layer_evidence():
    rig = module('rig')
    assert not rig.complete_gate({'A4': {'result': 'pass', 'layer': 'unit'}}, required=('A4',))
    assert not rig.complete_gate({}, required=('A4',))
    assert not rig.complete_gate({'A4': {'result': 'pass', 'layer': 'compose'}}, required=('A4',))
    assert rig.complete_gate({'A4': {'result': 'pass', 'layer': 'unit + compose'}}, required=('A4',))


def test_gate_layers_follow_the_contract_layer_column():
    rig = module('rig')
    assert set(rig.LAYERS) | {'flow1', 'flow3', 'flow6', 'flow7', 'K1', 'K2', 'K3', 'K4', 'K5'} == set(rig.GATE)
    assert rig.complete_gate({'D1': {'result': 'pass', 'layer': 'compose'}}, required=('D1',))
    assert rig.complete_gate({'D2': {'result': 'pass', 'layer': 'image'}}, required=('D2',))
    assert not rig.complete_gate({'D2': {'result': 'pass', 'layer': 'compose'}}, required=('D2',))
    assert not rig.complete_gate({'F5': {'result': 'pass', 'layer': 'compose'}}, required=('F5',))
    assert rig.complete_gate({'F5': {'result': 'pass', 'layer': 'review + compose'}}, required=('F5',))
    assert not rig.complete_gate({'A5': {'result': 'pass', 'layer': 'compose'}}, required=('A5',))


def test_admin_restart_keeps_independent_engine_namespace_and_socket_boundary():
    config = module('rig').configuration('ava-qualification-synthetic-test', '/tmp/synthetic',
                                        '/tmp/source', 'sha256:' + 'a' * 64,
                                        'sha256:' + 'b' * 64)
    services = config['services']
    assert services['admin_ui']['network_mode'] == 'service:namespace'
    assert services['engine']['network_mode'] == 'service:namespace'
    assert 'network_mode' not in services['namespace']
    assert 'network_mode' not in services['peers']
    assert 'network_mode' not in services['docker_proxy']
    holders = [name for name, service in services.items() for mount in service.get('volumes', [])
               if mount.get('source') == '/var/run/docker.sock']
    assert holders == ['docker_proxy']


def test_parallel_rigs_get_disjoint_private_peers_and_reject_public_ranges():
    import pytest
    rig = module('rig')
    config = rig.configuration('ava-qualification-synthetic-test', '/tmp/synthetic',
                                '/tmp/source', 'sha256:' + 'a' * 64,
                                'sha256:' + 'b' * 64, prefix='10.253.241')
    assert config['services']['ava_bot']['environment']['AVA_CHAT_CORE_HOST'] == '10.253.241.4'
    assert config['services']['engine']['environment']['QUALIFICATION_PEER_ORIGIN'] == 'http://10.253.241.5:9090'
    assert config['services']['namespace']['networks']['qualification']['ipv4_address'] == '10.253.241.4'
    with pytest.raises(ValueError):
        rig.configuration('ava-qualification-synthetic-test', '/tmp/synthetic', '/tmp/source', 'a', 'b', prefix='8.8.8')
