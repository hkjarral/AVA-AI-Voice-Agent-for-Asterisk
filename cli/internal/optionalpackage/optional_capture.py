#!/usr/bin/env python3
"""Capture preceding optional definitions while that checkout is still selected."""
import argparse
import copy
import fcntl
import json
import os
from pathlib import Path
import subprocess

from optional_rollback import capture, read_manifest, write_manifest


def capture_before_checkout(root, compose_args=None, *, run=None):
    root = Path(root)
    docker = os.getenv('AAVA_DOCKER_BIN','docker')
    def command(args):
        result = subprocess.run([docker,*args],cwd=root,text=True,capture_output=True)
        if result.returncode:
            raise RuntimeError('Could not retain the preceding optional-service definition; update stopped before checkout.')
        return result.stdout.strip()
    run = run or command
    descriptor = os.open(root/'.ava-optional.lock',os.O_CREAT|os.O_WRONLY|os.O_NOFOLLOW,0o600)
    try:
        fcntl.flock(descriptor,fcntl.LOCK_EX)
        config = json.loads(run([*(compose_args or ['compose']),'--profile','*','config','--format','json']))
        if 'ava_agent' not in config.get('services',{}):
            return False  # Released and bot-only layouts do not need this manifest.
        project = config['name']
        agent_ids = run(['ps','-aq','--filter','label=com.docker.compose.project='+project,
                         '--filter','label=com.docker.compose.service=ava_agent']).split()
        volumes = run(['volume','ls','-q','--filter','label=com.docker.compose.project='+project,
                       '--filter','label=com.docker.compose.volume=agent_private']).split()
        if not agent_ids and not volumes:
            return False
        path = root/'.ava-rollback-ag2.json'
        if path.exists():
            read_manifest(path)
            return True
        preceding = copy.deepcopy(config)
        preceding['services'] = {}
        images = {}
        for name in ('ava_bot','ava_agent'):
            if name not in config['services']:
                continue
            ids = run(['ps','-aq','--filter','label=com.docker.compose.project='+project,
                       '--filter','label=com.docker.compose.service='+name]).split()
            if not ids and name != 'ava_agent':
                continue
            service = config['services'][name]
            image = (json.loads(run(['inspect',ids[0]]))[0]['Image'] if ids else
                     run(['image','inspect','--format','{{.Id}}',service['image']]))
            images[name] = image
            preceding['services'][name] = service
        write_manifest(path,capture(preceding,images))
        return True
    finally:
        os.close(descriptor)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--compose-args-json')
    args=parser.parse_args()
    try:
        capture_before_checkout(args.root,json.loads(args.compose_args_json) if args.compose_args_json else None)
    except (OSError,ValueError,RuntimeError,KeyError):
        parser.exit(1,'Could not retain the preceding optional-service definition; update stopped before checkout.\n')


if __name__=='__main__':
    main()
