"""Disposable, offline qualification rig. Never publishes a port on the host."""
import argparse
import ipaddress
import json
from pathlib import Path
import subprocess
import uuid

GATE = ('A4', 'A5', 'C3', 'C5', 'D1', 'D2', 'D3', 'D4', 'D5', 'D6',
        'F2', 'F3', 'F4', 'F5', 'G1', 'G2', 'I3',
        'flow1', 'flow3', 'flow6', 'flow7', 'K1', 'K2', 'K3', 'K4', 'K5')


# Required evidence layers per row, from the recovery contract's layer column.
# Each entry lists acceptable alternatives; a row passes when one alternative is
# fully covered by the recorded layers ("unit + compose" records both).
#   A4, C5: unit + compose.  A5: unit.  C3, D4, D6, F2, F3, F4, I3, flows, K1-K5: compose.
#   D2, D3, D5: image.  D1: image, or compose (delivery and taps keep working while the model hangs).
#   F5: review + compose.  G1, G2: CI, which runs the built-image check, recorded as image.
LAYERS = {
    'A4': [{'unit', 'compose'}], 'A5': [{'unit'}], 'C3': [{'compose'}], 'C5': [{'unit', 'compose'}],
    'D1': [{'image'}, {'compose'}], 'D2': [{'image'}], 'D3': [{'image'}], 'D4': [{'compose'}],
    'D5': [{'image'}], 'D6': [{'compose'}], 'F2': [{'compose'}], 'F3': [{'compose'}], 'F4': [{'compose'}],
    'F5': [{'review', 'compose'}], 'G1': [{'image'}], 'G2': [{'image'}], 'I3': [{'compose'}],
}


def layers(row):
    value = row.get('layer') or ''
    return {part.strip() for part in value.split('+') if part.strip()}


def passed(row, layer):
    return row.get('result') == 'pass' and {part.strip() for part in layer.split('+')} <= layers(row)


def complete_gate(results, *, required=GATE):
    return all(results.get(name, {}).get('result') == 'pass'
               and any(option <= layers(results.get(name, {})) for option in LAYERS.get(name, [{'compose'}]))
               for name in required)


def shipped_bot_service():
    """Read the canonical service; qualification must inherit every hardening field."""
    import yaml
    return yaml.safe_load((Path(__file__).resolve().parents[3] / 'docker-compose.yml').read_text())['services']['ava_bot']


def configuration(project, directory, source, admin_image, package_image, prefix="10.253.240"):
    network = ipaddress.IPv4Network(prefix + ".0/29")
    if not network.is_private or not prefix.startswith("10."):
        raise ValueError("qualification needs an isolated private 10/8 network")
    def volume(name, target, readonly=False):
        return {'type': 'volume', 'source': name, 'target': target, 'read_only': readonly}
    fixture = str(Path(source) / 'tests/qualification/optional_package')
    bind = lambda path, target, ro=True: {'type': 'bind', 'source': path, 'target': target, 'read_only': ro}
    shared = [bind(source, '/source'), bind(fixture, '/fixture')]
    admin_volumes = [volume('admin_state', '/var/lib/ava-admin'),
                     volume('bot_public', '/run/ava-chat-public', True),
                     volume('agent_public', '/run/ava-agent-public', True),
                     volume('agent_trust', '/run/ava-agent-trust'),
                     volume('engine_trust', '/var/lib/ava-engine-trust'),
                     volume('phone_trust', '/var/lib/ava-phone-trust', True),
                     bind(str(Path(directory).resolve() / 'project'), '/app/project', False)]
    common = {'AVA_CHAT_CORE_HOST': '10.253.240.4', 'AVA_CHAT_CORE_PORT': '3003',
              'AVA_AGENT_ENABLED': 'true', 'AVA_CHAT_BOT_PEER_IP': '10.253.240.2'}
    config = {'name': project, 'services': {
        'namespace': {'image': package_image, 'entrypoint': [], 'user': '1000:1000',
            'command': ['python', '-c', 'import signal;signal.pause()'], 'cap_drop': ['ALL'], 'healthcheck': {'disable': True},
            'networks': {'qualification': {'ipv4_address': '10.253.240.4'}}},
        'engine': {'image': admin_image, 'entrypoint': [], 'user': '1000:1000',
            'command': ['python', '/fixture/engine.py'], 'network_mode': 'service:namespace',
            'environment': {'PYTHONPATH': '/source'},
            'volumes': shared + [volume('engine_trust', '/var/lib/ava-engine-trust', True)]},
        'admin_ui': {'image': admin_image, 'container_name':project+'-admin-ui', 'user': '1000:1000', 'entrypoint': [],
                     'command': ['python', '/fixture/core.py'],
                     'environment': {'AAVA_ADMIN_UI_CONTAINER_NAME':project+'-admin-ui', 'HOSTNAME':'synthetic-host-not-a-container', 'PYTHONPATH': '/app:/source', 'PROJECT_ROOT': '/app/project', 'HOST_PROJECT_ROOT':str(Path(directory).resolve() / 'project'), 'AAVA_ADMIN_STATE_DIR': '/var/lib/ava-admin',
                        'AGENTS_DB_PATH': '/app/project/data/operator/agents.db',
                        'CALL_HISTORY_DB_PATH': '/app/project/data/call_history.db',
                        'AAVA_MEDIA_DIR': '/app/project/media',
                        'AI_ENGINE_HEALTH_URL': 'http://127.0.0.1:15000',
                        'JWT_SECRET': 'synthetic-qualification-only-' + project,
                        'AVA_CHAT_BOT_PEER_IP': '10.253.240.2', 'AVA_AGENT_PEER_IP': '10.253.240.3',
                        'DOCKER_HOST': 'tcp://10.253.240.6:2375'},
                     'volumes': shared + admin_volumes,
                     'network_mode': 'service:namespace'},
        'peers': {'image': package_image, 'entrypoint': [], 'user': '1000:1000',
                  'command': ['python', '/fixture/peers.py'], 'healthcheck': {'disable': True},
                  'environment': {'PYTHONPATH': '/source', 'QUALIFICATION_PROJECT': project},
                  'networks': {'qualification': {'ipv4_address': '10.253.240.5'}},
                  'volumes': shared},
        'docker_proxy': {'image': package_image, 'entrypoint': [], 'user': '0:0',
            'command': ['python', '/fixture/docker_proxy.py'], 'healthcheck': {'disable': True},
            'environment': {'QUALIFICATION_PROJECT': project},
            'networks': {'qualification': {'ipv4_address': '10.253.240.6'}}, 'cap_drop': ['ALL'],
            'volumes': [bind(fixture, '/fixture'), bind('/var/run/docker.sock', '/var/run/docker.sock')]},
        'ava_bot': {'image': package_image, 'command': ['python', '/fixture/package.py'],
                    'environment': common, 'volumes': [bind(fixture, '/fixture'),
                        volume('bot_private', '/var/lib/ava-bot'), volume('bot_public', '/run/ava-chat-public'),
                        volume('agent_public', '/run/ava-agent-public'), volume('agent_trust', '/run/ava-agent-trust', True)],
                    'extra_hosts': ['evolution-api:10.253.240.5'],
                    'networks': {'qualification': {'ipv4_address': '10.253.240.2'}},
                    'stop_grace_period': '60s', 'restart': 'unless-stopped', 'mem_limit': '256m'},
    }, 'volumes': {name: {'name': project + '_' + name} for name in (
        'admin_state', 'bot_private', 'bot_public', 'agent_public', 'agent_trust',
        'engine_trust', 'phone_trust', 'project', 'agent_private')},
        'networks': {'qualification': {'name': project + '_offline', 'internal': True,
            'ipam': {'config': [{'subnet': '10.253.240.0/29', 'gateway': '10.253.240.1'}]}}}}

    # Use the real shipped service, changing only immutable image/fixture entry,
    # synthetic network wiring and the extra read-only fixture mount.
    shipped = shipped_bot_service()
    bot = json.loads(json.dumps(shipped))
    bot.pop('build', None)  # Images are qualified immutable inputs, never rebuilt by the rig.
    wiring = config['services']['ava_bot']
    for key in ('image', 'command', 'networks', 'extra_hosts'):
        bot[key] = wiring[key]
    bot['environment'] = {**common, 'AVA_BOT_ENABLED':'true', 'AVA_AGENT_LISTEN':'10.253.240.2:3010'}
    if set(bot['environment']) != set(shipped['environment']):
        raise ValueError('shipped bot environment needs explicit qualification wiring')
    bot['volumes'] = [bind(fixture, '/fixture')]
    for entry in shipped['volumes']:
        logical, target, mode = entry.split(':')
        if logical not in config['volumes'] or mode not in ('ro','rw'):
            raise ValueError('unsupported shipped bot mount')
        bot['volumes'].append(volume(logical, target, mode == 'ro'))
    config['services']['ava_bot'] = bot

    for name in ('admin_ui', 'engine', 'ava_bot', 'peers'):
        config['services'][name].setdefault('environment', {})['QUALIFICATION_PEER_ORIGIN'] = 'http://10.253.240.5:9090'
    return json.loads(json.dumps(config).replace('10.253.240.', prefix + '.'))


def project_store(config, directory):
    """Resolve only this retained rig's actual project store, including legacy volumes."""
    mounts = [m for m in config['services']['admin_ui']['volumes'] if m['target'] == '/app/project']
    if len(mounts) != 1 or mounts[0].get('read_only'):
        raise ValueError('invalid qualification project store')
    mount = mounts[0]
    if mount['type'] == 'bind':
        source = str(Path(directory).resolve() / 'project')
        path = Path(source)
        if (mount['source'] != source or config['services']['admin_ui']['environment'].get('HOST_PROJECT_ROOT') != source
                or path.is_symlink() or path.resolve() != path):
            raise ValueError('project bind is not owned by this rig')
    elif mount['type'] == 'volume':
        source = config['volumes'][mount['source']]['name']
        if mount['source'] != 'project' or source != config['name'] + '_project':
            raise ValueError('project volume is not owned by this rig')
    else:
        raise ValueError('invalid qualification project mount type')
    return mount['type'], source


def physical_copy_pairs(config, directory, names, *, restore=False):
    pairs = []
    for name in names:
        kind, source = project_store(config, directory) if name == 'project' else ('volume', config['volumes'][name]['name'])
        backup = config['volumes'][name + '_physical_copy']['name']
        pairs.append((backup, source, 'volume', kind) if restore else (source, backup, kind, 'volume'))
    return pairs


def project_mount_option(config, directory, target='/app/project', readonly=False):
    kind, source = project_store(config, directory)
    return 'type=' + kind + ',src=' + source + ',dst=' + target + (',readonly' if readonly else '')


def docker(*args):
    return subprocess.run(['docker', *args], check=True, capture_output=True, text=True).stdout.strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', type=Path, required=True)
    parser.add_argument('--admin-image', required=True)
    parser.add_argument('--package-image', required=True)
    args = parser.parse_args()
    project = 'ava-qualification-synthetic-' + uuid.uuid4().hex[:10]
    args.directory.mkdir(parents=True, exist_ok=False)
    images = [docker('image', 'inspect', '--format', '{{.Id}}', i) for i in (args.admin_image, args.package_image)]
    source = Path(__file__).resolve().parents[3]
    config = configuration(project, str(args.directory), str(source), *images)
    (args.directory / 'compose.json').write_text(json.dumps(config, indent=2) + '\n')
    (args.directory / 'identity.json').write_text(json.dumps({'project': project, 'images': images}, indent=2) + '\n')
    print(args.directory / 'compose.json')


if __name__ == '__main__':
    main()
