"""CPU Debian security floors must be enforced in both image stages."""
from pathlib import Path
import os
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCKERFILE = ROOT / 'local_ai_server/Dockerfile'
OPENSSL_FLOOR = '3.5.10-1~deb13u1'
SHADOW_FLOOR = '1:4.17.4-2+deb13u1'


def apt_steps():
    stages = DOCKERFILE.read_text().split('FROM ')[1:]
    return [re.search(r'(?m)^RUN apt-get .*?(?=\n\n)', stage, re.S).group().replace('\\\n', '')[4:] for stage in stages]


def test_cpu_stages_explicitly_upgrade_and_enforce_security_packages():
    for step in apt_steps():
        for package in ('passwd', 'openssl', 'libssl3t64', 'openssl-provider-legacy'):
            assert package in step
        assert OPENSSL_FLOOR in step
        assert SHADOW_FLOOR in step
        assert 'dpkg --compare-versions' in step


@pytest.mark.parametrize('stage', [0, 1])
@pytest.mark.parametrize('reject', ['passwd', 'openssl', 'libssl3t64', 'openssl-provider-legacy'])
def test_package_floor_failure_stops_build(stage, reject, tmp_path):
    step = apt_steps()[stage]
    # Stub external package operations; execute the actual Dockerfile shell.
    # dpkg-query tags each package; the comparator refuses exactly one package.
    for name, body in {
        'apt-get': 'exit 0',
        'dpkg-query': 'for last; do :; done; echo "$last"',
        'dpkg': 'case "$2" in "$REJECT_PACKAGE") exit 1;; esac; exit 0',
        'rm': 'exit 0',
    }.items():
        path = tmp_path / name
        path.write_text('#!/bin/sh\n' + body + '\n')
        path.chmod(0o755)
    result = subprocess.run(['/bin/sh', '-c', step], env={**os.environ, 'PATH':str(tmp_path), 'REJECT_PACKAGE':reject}, capture_output=True)
    assert result.returncode != 0, result.stdout


def test_runtime_refreshes_both_setuptools_copies_without_removing_compatibility():
    source = DOCKERFILE.read_text()
    copy = source.index('COPY --from=builder /opt/venv /opt/venv')
    for interpreter in ['/usr/local/bin/python', '/opt/venv/bin/python']:
        command = interpreter + ' -m pip install --no-cache-dir --no-deps setuptools==80.10.2'
        assert command in source
        assert copy < source.index(command) < source.index('USER appuser')
    assert '"setuptools<81"' in source
