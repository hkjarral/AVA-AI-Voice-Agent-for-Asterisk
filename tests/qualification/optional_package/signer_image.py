"""G2: read-only signer construction as the image user; no engine/model request."""
import argparse
import json
from pathlib import Path
import subprocess

from rig import project_mount_option


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose', required=True, type=Path)
    parser.add_argument('--directory', required=True, type=Path)
    args = parser.parse_args()
    config = json.loads(args.compose.read_text())
    project = config['name']
    if not project.startswith('ava-qualification-synthetic-'):
        raise SystemExit('only a disposable qualification project is accepted')
    args.directory.mkdir(parents=True, exist_ok=False)
    admin = config['services']['admin_ui']
    binds = [m for m in admin['volumes'] if m['type'] == 'bind' and m['target'] == '/source']
    assert len(binds) == 1
    rows = []
    for name, user, paired in (('missing', '1000:1000', False), ('paired', '1000:1000', True), ('root', '0:0', True)):
        command = ['docker', 'run', '--rm', '--network', 'none', '--user', user,
            '--label', 'com.ava.qualification.project=' + project,
            '--mount', 'type=bind,src=' + binds[0]['source'] + ',dst=/source,readonly',
            '--mount', project_mount_option(config, args.compose.parent, readonly=True),
            '-e', 'PYTHONPATH=/source:/app', '-e', 'PROJECT_ROOT=/app/project',
            '-e', 'AAVA_ADMIN_STATE_DIR=/var/lib/ava-admin', '-e', 'AI_ENGINE_HEALTH_URL=http://127.0.0.1:15000']
        if paired:
            for volume, target in (('admin_state', '/var/lib/ava-admin'), ('engine_trust', '/var/lib/ava-engine-trust')):
                command += ['--mount', 'type=volume,src=' + config['volumes'][volume]['name'] + ',dst=' + target]
        command += ['--entrypoint', 'python', admin['image'], '-m', 'tests.agent_evals.run', '--check']
        result = subprocess.run(command, text=True, capture_output=True)
        (args.directory / (name + '.log')).write_text(json.dumps(command) + '\n' + result.stdout + result.stderr)
        assert result.returncode == (0 if name == 'paired' else 1), name
        expected_uid = 0 if name == 'root' else 1000
        assert f'uid {expected_uid}' in result.stdout
        assert f'gid {expected_uid}' in result.stdout
        if name == 'missing':
            assert "the Admin's engine pairing material is unavailable to uid 1000" in result.stdout
        rows.append({'case': name, 'exit': result.returncode, 'uid': expected_uid, 'stdout': result.stdout})
    (args.directory / 'result.json').write_text(json.dumps({'case': 'G2', 'result': 'pass', 'layer': 'image',
        'image': admin['image'], 'rows': rows, 'network': 'none', 'request_sent': False}, indent=2) + '\n')


if __name__ == '__main__':
    main()
