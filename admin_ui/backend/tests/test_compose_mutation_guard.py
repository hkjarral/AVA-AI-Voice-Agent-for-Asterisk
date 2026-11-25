"""Dispatch guard, not a ban on read-only config/ps/version or printed guidance.

Only production backend API/services are scanned. Test fixtures and host recovery
scripts are separate synthetic/operator boundaries, not Admin dispatch paths.
Central builders alone may assemble raw mutating Compose invocations: callers
must obtain their ordered files/project/env through that verified adapter.
"""
import ast
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
CENTRAL = {'_compose_service_command', '_compose_bound_command', '_recreate_via_compose'}
MUTATING = re.compile(r'\b(?:up|build|create|restart|start|stop|down|pull|rm|kill|pause|unpause)\b')


def violations(source, filename):
    tree=ast.parse(source)
    found=[]
    for function in ast.walk(tree):
        if not isinstance(function,(ast.FunctionDef,ast.AsyncFunctionDef)):continue
        if filename=='api/system.py' and function.name in CENTRAL:continue
        assignments={}
        for node in ast.walk(function):
            if isinstance(node,ast.Assign):
                for target in node.targets:
                    if isinstance(target,ast.Name):assignments[target.id]=node.value
        def text(node,seen=frozenset()):
            if isinstance(node,ast.Name) and node.id in assignments and node.id not in seen:
                return text(assignments[node.id],seen|{node.id})
            if isinstance(node,ast.Constant) and isinstance(node.value,str):return node.value
            return ' '.join(text(x,seen) for x in ast.iter_child_nodes(node))
        for node in ast.walk(function):
            if not isinstance(node,ast.Call):continue
            name=ast.unparse(node.func)
            if name.endswith(('_run_updater_ephemeral','subprocess.run','subprocess.Popen','subprocess.check_output','subprocess.check_call','asyncio.create_subprocess_exec','asyncio.create_subprocess_shell')):
                arguments=list(node.args[:1])+[k.value for k in node.keywords if k.arg=='command']
                for argument in arguments:
                    raw=text(argument)
                    if re.search(r'\bdocker(?:-compose|\s+compose)\b',raw) and MUTATING.search(raw):
                        found.append((filename,function.name,node.lineno))
    return found


def test_backend_compose_mutations_use_verified_binding_builders():
    found=[]
    for folder in ['api','services']:
        for path in sorted((ROOT/folder).rglob('*.py')):
            found.extend(violations(path.read_text(),path.relative_to(ROOT).as_posix()))
    assert not found, 'Raw mutating Compose dispatch bypasses verified binding: '+repr(found)


def test_guard_distinguishes_observation_guidance_and_real_dispatch():
    assert not violations('''
def observe():
 subprocess.run(['docker','compose','config','--format','json'])
 subprocess.run(['docker','compose','ps'])
 message='Run docker compose up -d on the host'
''','api/example.py')
    assert violations('''
def change():
 cmd=['docker','compose','up','-d']
 subprocess.run(cmd)
''','api/example.py')
    assert violations('''
def build():
 cmd=f'docker compose {flags} build engine'
 _run_updater_ephemeral(root,command=cmd)
''','api/example.py')
