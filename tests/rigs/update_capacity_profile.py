"""Native Docker Compose profile resolution smoke; no images or containers built.

The installed-label admission itself has daemon-free tests. Here a disposable
Git tree carries the current release inputs. Only the immutable measured input
set may select the smaller CPU allowance; changed release inputs retain the
conservative allowance, including optional/GPU/custom fallbacks.
"""
import importlib.util
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT=Path(__file__).resolve().parents[2]
spec=importlib.util.spec_from_file_location('capacity_probe',ROOT/'cli/internal/updatepreflight/probe.py')
p=importlib.util.module_from_spec(spec);spec.loader.exec_module(p)


def qualify():
    info=json.loads(subprocess.check_output(['docker','info','--format','{{json .}}'],text=True))
    if info.get('OSType')!='linux' or info.get('Architecture') not in ('x86_64','amd64'):
        raise RuntimeError('Native Linux amd64 Docker is required for measured CPU profile qualification')
    env={k:v for k,v in os.environ.items() if not k.startswith(('COMPOSE_','INCLUDE_','GPU_','GIT_')) and k!='DOCKER_DEFAULT_PLATFORM'}
    unqualified = sorted(name for name, digest in p.MEASURED_CPU_INPUTS.items()
                         if hashlib.sha256((ROOT/name).read_bytes()).hexdigest() != digest)
    with tempfile.TemporaryDirectory(prefix='ava-capacity-profile-') as temp:
        root=Path(temp)
        for name in p.MEASURED_CPU_INPUTS:
            target=root/name;target.parent.mkdir(parents=True,exist_ok=True);target.write_bytes((ROOT/name).read_bytes())
        def git(*args):return subprocess.check_output(['git','-C',str(root),*args],text=True,env=env).strip()
        git('init','-q');git('add','.');git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','Measured build configuration fixture')
        target=git('rev-parse','HEAD')
        selection=dict(default=True,services=['ai_engine','admin_ui','local_ai_server'])
        # Use a clean subprocess environment for each config check without
        # leaking or modifying a caller's real dotenv/configuration.
        previous=dict(os.environ);os.environ.clear();os.environ.update(env)
        try:
            results={}
            for name,settings in [('default_cpu','GPU_AVAILABLE=false\n'),('gpu','GPU_AVAILABLE=true\n'),
                    ('optional','GPU_AVAILABLE=false\nINCLUDE_MELOTTS=true\n'),('custom_selector','COMPOSE_FILE=custom.yml\n')]:
                (root/'.env').write_text(settings)
                observed=p.local_ai_build_profile(str(root),info,target,selection)
                expected='default_cpu' if name=='default_cpu' and not unqualified else 'unmeasured'
                assert observed==expected,(name,observed,expected)
                required=p.requirements(selection['services'],observed)
                expected_local_gib=8 if expected=='default_cpu' else 16
                assert required['disk']==(9+expected_local_gib)*p.G, (name, required)
                local_component=next(row for row in required['components'] if row['name']=='local_ai_server')
                assert local_component['bytes']==expected_local_gib*p.G, (name, local_component)
                results[name]=dict(profile=observed,build_gib=required['disk']//p.G,local_ai_gib=expected_local_gib)
            (root/'.env').write_text('GPU_AVAILABLE=false\n')
            (root/'docker-compose.override.yml').write_text('services: {}\n')
            assert p.local_ai_build_profile(str(root),info,target,selection)=='unmeasured'
            override=p.requirements(selection['services'],'unmeasured')
            assert override['disk']==25*p.G
            assert next(row for row in override['components'] if row['name']=='local_ai_server')['bytes']==16*p.G
            results['custom_override']=dict(profile='unmeasured',build_gib=25,local_ai_gib=16)
        finally:os.environ.clear();os.environ.update(previous)
    print(json.dumps(dict(passed=True,compose_version=subprocess.check_output(['docker','compose','version','--short'],text=True).strip(),
        architecture=info['Architecture'],unqualified_inputs=unqualified,source_profile=results['default_cpu']['profile'],profiles=results,no_image_build=True,no_container_start=True)))


if __name__=='__main__':qualify()
