"""Safety fixture: denial never reaches Docker, even for syntactically valid IDs."""
import importlib.util
from pathlib import Path
import pytest


def proxy():
    path = Path(__file__).with_name('docker_proxy.py')
    spec = importlib.util.spec_from_file_location('qualification_proxy', path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


@pytest.mark.parametrize('method,path', [
    ('DELETE', '/containers/admin_ui'), ('POST', '/containers/admin_ui/exec'),
    ('GET', '/containers/json'), ('POST', '/build'), ('GET', '/images/json'),
    ('GET', '/containers/ct-postgres/json'), ('GET', '/containers/abc123/json'),
    ('POST', '/containers/admin_ui/restart?name=ct-postgres'),
    ('GET', '/containers/admin_ui%2f..%2fct-postgres/json'),
    ('GET', '/containers/../admin_ui/json'), ('GET', '//containers/admin_ui/json'),
    ('GET', '/v1.45/containers/admin_ui/json?all=1'),
])
def test_unknown_method_path_or_identifier_rejected(method, path):
    p = proxy()
    with pytest.raises(p.Denied):
        p.allowed(method, path)


def test_project_and_service_checked_immediately_before_restart():
    p = proxy()
    for labels in ({}, {'com.docker.compose.project': 'other', 'com.docker.compose.service': 'admin_ui'},
                   {'com.docker.compose.project': 'synthetic', 'com.docker.compose.service': 'other'}):
        with pytest.raises(p.Denied):
            p.owned({'Id': 'a' * 64, 'Config': {'Labels': labels}}, 'synthetic', 'admin_ui')
    assert p.allowed('POST', '/v1.45/containers/admin_ui/restart?t=10') == ('admin_ui', 'restart', '?t=10')
