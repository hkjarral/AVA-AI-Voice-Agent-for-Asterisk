"""Boot the real Admin image on fresh and real preceding-schema private volumes."""
import argparse
import json
from pathlib import Path
import time

from run import Rig
from rig import project_store, project_mount_option


def admin_environment(settings, container):
    """The standalone boot has its own name, not the Compose service name."""
    return {**settings, "AAVA_ADMIN_UI_CONTAINER_NAME": container}


def boot(directory, admin_image, package_image, preceding, preceding_schema=45):
    rig = Rig(directory, admin_image, package_image)
    container = rig.project + '-admin-boot'
    made = []
    try:
        for name in ('admin_state', 'bot_public', 'agent_public', 'agent_trust', 'engine_trust', 'phone_trust', 'project'):
            volume = rig.config['volumes'][name]['name']
            rig.docker('volume', 'create', '--label', 'com.ava.qualification.project=' + rig.project, volume)
            made.append(volume)
        mounts = rig.config['services']['admin_ui']['volumes']
        args = []
        for mount in mounts:
            source = rig.config['volumes'][mount['source']]['name'] if mount['type'] == 'volume' else mount['source']
            args += ['--mount', 'type=' + mount['type'] + ',src=' + source + ',dst=' + mount['target'] + (',readonly' if mount['read_only'] else '')]
        prepare = []
        for name, volume in zip(('admin_state', 'bot_public', 'agent_public', 'agent_trust', 'engine_trust', 'phone_trust', 'project'), made):
            prepare += ['--mount', 'type=volume,src=' + volume + ',dst=/vol/' + name]
        code = 'import os;' + ';'.join("os.chown('/vol/" + name + "',1000,1000);os.chmod('/vol/" + name + "',0o" + ('700' if name == 'admin_state' else '755') + ')' for name in ('admin_state', 'bot_public', 'agent_public', 'agent_trust', 'engine_trust', 'phone_trust', 'project'))
        if project_store(rig.config, rig.directory)[0] == 'bind':
            prepare += ['--mount', project_mount_option(rig.config, rig.directory, '/vol/project-store')]
            code += ";os.chown('/vol/project-store',1000,1000);os.chmod('/vol/project-store',0o755)"
        rig.docker('run', '--rm', '--network', 'none', '--user', '0:0', '--cap-drop', 'ALL', '--cap-add', 'CHOWN', '--cap-add', 'FOWNER', *prepare,
                   '--entrypoint', 'python', rig.config['services']['ava_bot']['image'], '-c', code)
        env = []
        for key, value in admin_environment(rig.config['services']['admin_ui']['environment'],container).items():
            env += ['-e', key + '=' + value]
        prior = None
        if preceding:
            prior = rig.docker('run', '--rm', '--network', 'none', '--user', '1000:1000', *args,
                '--mount', 'type=bind,src=' + str(preceding.resolve()) + ',dst=/previous,readonly', *env,
                '-e', 'PYTHONPATH=/previous/admin_ui/backend:/previous', '--workdir', '/previous/admin_ui/backend',
                '--entrypoint', 'python', rig.config['services']['admin_ui']['image'], '-c',
                "from services.accounts import AccountStore,_SCHEMA_VERSION;d=AccountStore()._connect();assert _SCHEMA_VERSION==" + str(preceding_schema) + ";assert d.execute('PRAGMA user_version').fetchone()[0]==" + str(preceding_schema) + ";print(" + str(preceding_schema) + ")")
            assert prior == str(preceding_schema)
        rig.docker('run', '-d', '--name', container, '--label', 'com.ava.qualification.project=' + rig.project,
            '--label', 'com.docker.compose.project=' + rig.project, '--label', 'com.docker.compose.service=admin_ui',
            '--network', 'none', '--user', '1000:1000', *args, *env, '--entrypoint', 'python',
            rig.config['services']['admin_ui']['image'], '/fixture/core.py')
        deadline = time.monotonic() + 60
        while True:
            try:
                result = rig.docker('exec', container, 'python', '-c',
                    "import urllib.request,json;from services.accounts import AccountStore,_SCHEMA_VERSION;assert urllib.request.urlopen('http://127.0.0.1:3003/health').status==200;d=AccountStore()._connect();v=d.execute('PRAGMA user_version').fetchone()[0];assert v==_SCHEMA_VERSION==48;assert d.execute('SELECT draining FROM agent_install').fetchone()[0]==0;print(json.dumps({'health':200,'schema':v,'uid':__import__('os').getuid()}))")
                break
            except RuntimeError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(.5)
        rig.record('admin-image-boot', {'result': 'pass', 'layer': 'image', 'previous_schema': prior,
            'current': json.loads(result), 'image': rig.config['services']['admin_ui']['image']})
    finally:
        try:
            (rig.directory / 'admin-boot.log').write_text(rig.docker('logs', container))
        except RuntimeError:
            pass
        try:
            rig.docker('rm', '-f', container)
        except RuntimeError:
            pass
        for volume in made:
            rig.docker('volume', 'rm', volume)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--directory', required=True, type=Path)
    parser.add_argument('--admin-image', required=True)
    parser.add_argument('--package-image', required=True)
    parser.add_argument('--preceding-source', required=True, type=Path)
    parser.add_argument('--preceding-schema', type=int, default=45, help='Schema version the preceding source initialises.')
    args = parser.parse_args()
    for name, preceding in (('fresh', None), ('preceding', args.preceding_source)):
        boot(args.directory / name, args.admin_image, args.package_image, preceding, args.preceding_schema)


if __name__ == '__main__':
    main()
