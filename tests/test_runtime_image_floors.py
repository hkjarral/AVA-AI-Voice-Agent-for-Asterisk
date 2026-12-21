"""Exercise the runtime package checks without touching host packages."""
import os
import shutil
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]
BOOKWORM = ('Dockerfile', 'admin_ui/Dockerfile', 'updater/Dockerfile')
UTIL_LINUX = 'bsdutils libblkid1 libmount1 libsmartcols1 libuuid1 mount util-linux util-linux-extra'.split()


@pytest.mark.parametrize('path', [*BOOKWORM, 'ava_bot/Dockerfile'])
def test_runtime_checks_every_upgraded_library(path, tmp_path):
    source = (ROOT / path).read_text().replace('\\\n', ' ')
    line, = (line for line in source.splitlines() if '--only-upgrade' in line)
    install, checks = line.split('&& for package in libc6 libc-bin;', 1)
    packages = ['libc6', 'libc-bin']
    minimum = '2.41-12+deb13u6'
    if path in BOOKWORM:
        packages.extend(UTIL_LINUX)
        minimum = '2.36-9+deb12u15'
        assert '2.38.1-5+deb12u4' in checks
    assert minimum in checks
    assert set(packages) <= set(install.split('--only-upgrade')[1].split())
    # Only run the two new loops, with no apt, filesystem or network commands.
    script = 'for package in libc6 libc-bin;' + checks.split('&& for requirement')[0].split('&& for AAVA_SSL_PACKAGE')[0].strip()
    for name, command in {
        'dpkg-query': 'echo "$3"',
        'dpkg': 'test "$1" = --compare-versions && test "$3" = ge && test "$2" != "$STALE"',
    }.items():
        file = tmp_path / name
        file.write_text('#!/bin/sh\n' + command + '\n')
        file.chmod(0o755)
    for stale in ['', *packages]:
        result = subprocess.run(['/bin/sh', '-c', script], cwd=tmp_path, capture_output=True,
                                env={'PATH': os.fspath(tmp_path), 'STALE': stale})
        assert (result.returncode == 0) == (not stale), (stale, result.stderr)


def test_vendored_tools_updated_in_every_interpreter():
    engine = (ROOT / 'Dockerfile').read_text().split('COPY --from=builder /opt/venv /opt/venv')[1]
    for interpreter in ['/usr/local/bin/python', '/opt/venv/bin/python']:
        assert interpreter + ' -m pip install --no-cache-dir --no-deps setuptools==80.10.2' in engine
    assert 'import webrtcvad; webrtcvad.Vad(2)' in engine
    assert 'setuptools==80.10.2 && pip check' in (ROOT / 'admin_ui/Dockerfile').read_text()


@pytest.mark.parametrize('path', BOOKWORM[1:])
def test_plugins_built_and_verified_in_both_consumers(path):
    source = (ROOT / path).read_text()
    assert 'docker-compose-plugin' not in source and 'docker-buildx-plugin' not in source
    assert 'COPY updater/build-docker-plugins.sh /build-docker-plugins.sh' in source
    assert 'COPY --from=docker-plugins /out/ /usr/libexec/docker/cli-plugins/' in source
    assert 'RUN docker buildx version && docker compose version' in source
    script = (ROOT / 'updater/build-docker-plugins.sh').read_text()
    assert 'verify_dep /out/docker-buildx github.com/moby/go-archive v0.3.3' in script
    assert script.count('-require=golang.org/x/net@v0.64.0') == 2
    for plugin in ('docker-buildx', 'docker-compose'):
        assert f'verify_dep /out/{plugin} golang.org/x/net v0.64.0' in script


@pytest.mark.parametrize('path', BOOKWORM)
def test_bsdutils_epoch_with_real_dpkg(path, tmp_path):
    dpkg = shutil.which("dpkg")
    if not dpkg:
        pytest.skip("requires Debian dpkg")
    (tmp_path / 'dpkg').symlink_to(dpkg)
    query = tmp_path / 'dpkg-query'
    query.write_text("""#!/bin/sh
case "$3" in
    bsdutils) echo "$CANDIDATE" ;;
    *) echo '2.38.1-5+deb12u4' ;;
esac
""")
    query.chmod(0o755)
    source = (ROOT / path).read_text().replace('\\\n', ' ')
    loop = 'for package in bsdutils ' + source.split('for package in bsdutils ')[1].split('&& for requirement')[0]
    for candidate, ok in [('1:2.38.1-5+deb12u3', False), ('1:2.38.1-5+deb12u4', True)]:
        result = subprocess.run(['/bin/sh', '-c', loop], cwd=tmp_path, capture_output=True,
                                env={'PATH': os.fspath(tmp_path), 'CANDIDATE': candidate})
        assert (result.returncode == 0) == ok, (candidate, result.stderr)
