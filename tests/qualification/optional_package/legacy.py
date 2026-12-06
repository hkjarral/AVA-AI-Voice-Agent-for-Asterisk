"""Real preceding-image migration and current-state copy-back qualification."""
import argparse
import copy
import json
import os
from pathlib import Path
import sys
import time

from run import Rig, SOURCE
sys.path.insert(0, str(SOURCE / 'scripts'))
from optional_capture import capture_before_checkout


def preceding_config(current, bot_image, agent_image):
    config = copy.deepcopy(current)
    bot = config['services']['ava_bot']
    bot['image'] = bot_image
    bot['volumes'] = [v for v in bot['volumes'] if v['target'] not in {'/run/ava-agent-public', '/run/ava-agent-trust'}]
    agent = {'image': agent_image, 'environment': {
        'AVA_CHAT_CORE_HOST': current['services']['ava_bot']['environment']['AVA_CHAT_CORE_HOST'], 'AVA_CHAT_CORE_PORT': '3003',
        'AVA_AGENT_ENABLED': 'true', 'AVA_AGENT_LISTEN': current['services']['admin_ui']['environment']['AVA_AGENT_PEER_IP'] + ':3010'},
        'volumes': [
            {'type': 'volume', 'source': 'agent_private', 'target': '/var/lib/ava-agent', 'read_only': False},
            {'type': 'volume', 'source': 'agent_public', 'target': '/run/ava-agent-public', 'read_only': False},
            {'type': 'volume', 'source': 'agent_trust', 'target': '/run/ava-agent-trust', 'read_only': True}],
        'networks': {'qualification': {'ipv4_address': current['services']['admin_ui']['environment']['AVA_AGENT_PEER_IP']}}}
    config['services']['ava_agent'] = agent
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--admin-image', required=True)
    parser.add_argument('--package-image', required=True)
    parser.add_argument('--legacy-bot-image', required=True)
    parser.add_argument('--legacy-agent-image', required=True)
    parser.add_argument('--keep', action='store_true')
    parser.add_argument('--prefix', default='10.253.241')
    args = parser.parse_args()
    rig = Rig(args.directory, args.admin_image, args.package_image, prefix=args.prefix)
    current = copy.deepcopy(rig.config)
    old_images = [rig.docker('image', 'inspect', '--format', '{{.Id}}', name)
                  for name in (args.legacy_bot_image, args.legacy_agent_image)]
    rig.record('preceding-images', {'bot': old_images[0], 'agent': old_images[1]})
    rig.config = preceding_config(current, *old_images)
    rig.save_config()
    try:
        rig.prepare()
        rig.compose('start', 'ava_bot', 'ava_agent')
        rig.wait(lambda: rig.query("SELECT * FROM agent_install WHERE health='bootstrapped'")
                 and rig.query('SELECT * FROM bot_install WHERE last_seen_at IS NOT NULL'))
        assert capture_before_checkout(rig.directory, ['compose', '-f', str(rig.compose_path)])
        before = rig.query('SELECT install_id,first_connected_at FROM bot_install')
        rig.record('before-migration', {'bot': before, 'agent': rig.query('SELECT * FROM agent_install')})
        rig.config = current
        rig.save_config()
        rig.install()
        assert rig.query('SELECT install_id,first_connected_at FROM bot_install') == before
        rig.scenario('answer')
        rig.record('after-migration', {'bot': rig.query('SELECT * FROM bot_install'), 'journal': rig.query('SELECT * FROM optional_migrations')})
        rig.install(back=True)
        assert rig.query('SELECT install_id,first_connected_at FROM bot_install') == before
        assert rig.query('SELECT draining FROM agent_install')[0]['draining'] == 0
        latest = rig.query('SELECT * FROM optional_migrations ORDER BY epoch DESC LIMIT 1')[0]
        assert latest['direction'] == 'back' and latest['authoritative'].startswith('legacy:')
        rig.record('after-copy-back', latest)
    finally:
        rig.capture()
        if not args.keep:
            rig.cleanup()


if __name__ == '__main__':
    main()
