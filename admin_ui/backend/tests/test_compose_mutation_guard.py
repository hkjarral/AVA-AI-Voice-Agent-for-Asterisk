"""Catch unbound Compose mutations at production backend dispatch sites.

Read-only config/ps/version calls and printed operator guidance are allowed.
Test fixtures and host recovery scripts are separate boundaries. This bounded
AST analysis is a regression guard, not a Python execution/security sandbox.
"""

import ast
from pathlib import Path
import shlex

import pytest

ROOT = Path(__file__).resolve().parents[1]
READ_ONLY_COMMANDS = {
    "config", "ps", "version", "images", "ls", "logs", "events", "top", "port"
}
MUTATING_COMMANDS = {
    "up", "build", "create", "restart", "start", "stop", "down", "pull", "rm",
    "kill", "pause", "unpause", "watch", "run", "exec", "cp",
}
VALUED_OPTIONS = {
    "-f", "--file", "-p", "--project-name", "--env-file", "--project-directory",
    "--profile", "--parallel", "--progress", "--ansi",
}
PROCESS_DISPATCHERS = (
    "_run_updater_ephemeral", "subprocess.run", "subprocess.Popen",
    "subprocess.check_output", "subprocess.check_call",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    "os.system", "os.popen",
)
VERIFIED_BUILDERS = ("_compose_service_command", "_compose_bound_command")
FUNCTION_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef)
NESTED_SCOPES = (*FUNCTION_SCOPES, ast.ClassDef, ast.Lambda)


def violations(source, filename):
    """Follow assignments, imports, known factories/wrappers and dispatch args."""
    tree = ast.parse(source)
    found = []
    aliases = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases.update({item.asname or item.name: item.name for item in node.names})
        elif isinstance(node, ast.ImportFrom):
            aliases.update({
                item.asname or item.name: (node.module or "") + "." + item.name
                for item in node.names
            })

    def canonical(node):
        name = ast.unparse(node)
        first, dot, tail = name.partition(".")
        return aliases.get(first, first) + (dot + tail if dot else "")

    def own_nodes(node):
        yield node
        for child in ast.iter_child_nodes(node):
            if not isinstance(child, NESTED_SCOPES):
                yield from own_nodes(child)

    def bindings(nodes):
        result = {}
        for node in nodes:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        result.setdefault(target.id, []).append(node.value)
            elif isinstance(node, ast.AnnAssign):
                if isinstance(node.target, ast.Name) and node.value is not None:
                    result.setdefault(node.target.id, []).append(node.value)
            elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name):
                result.setdefault(node.target.id, []).append(node.value)
        return result

    def mutates(raw):
        try:
            lexer = shlex.shlex(raw, posix=True, punctuation_chars=";&|()")
            lexer.whitespace_split = True
            words = list(lexer)
        except ValueError:
            words = raw.split()
        # A shell's -c argument is a command; printf/echo only print guidance.
        if words and Path(words[0]).name in {"echo", "printf"}:
            return False
        for index, word in enumerate(words):
            is_compose = word == "compose" or Path(word).name == "docker-compose"
            if is_compose:
                rest = words[index + 1:]
                position = 0
                while position < len(rest):
                    token = rest[position]
                    if token in VALUED_OPTIONS:
                        position += 2
                        continue
                    if token.startswith("-"):
                        position += 1
                        continue
                    if token in MUTATING_COMMANDS:
                        return True
                    if token in READ_ONLY_COMMANDS:
                        break
                    position += 1
            elif "compose" in word and any(char.isspace() for char in word):
                if mutates(word):
                    return True
        return False

    global_bindings = bindings(tree.body)
    scopes = [("<module>", tree)] + [
        (node.name, node) for node in ast.walk(tree)
        if isinstance(node, FUNCTION_SCOPES)
    ]
    for function_name, scope in scopes:
        nodes = list(own_nodes(scope))
        assigned = dict(global_bindings)
        assigned.update(bindings(nodes))

        def text(node, seen=frozenset()):
            if isinstance(node, ast.Name):
                if node.id in assigned and node.id not in seen:
                    return " ; ".join(
                        text(value, seen | {node.id}) for value in assigned[node.id]
                    )
                return node.id
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return node.value
            if isinstance(node, ast.Call):
                name = canonical(node.func)
                if name.endswith("get_docker_compose_cmd"):
                    return "docker compose"
                if name.endswith(VERIFIED_BUILDERS):
                    return "<verified-compose-binding>"
                if name.endswith("shlex.join") and node.args:
                    return text(node.args[0], seen)
            if isinstance(node, (ast.List, ast.Tuple)):
                return shlex.join([text(item, seen) for item in node.elts])
            return " ".join(text(child, seen) for child in ast.iter_child_nodes(node))

        for node in nodes:
            if not isinstance(node, ast.Call):
                continue
            name = canonical(node.func)
            docker_wrapper = name.endswith("_run_docker")
            process_dispatch = name.endswith(PROCESS_DISPATCHERS)
            if not docker_wrapper and not process_dispatch:
                continue
            arguments = list(node.args) + [
                keyword.value for keyword in node.keywords
                if keyword.arg in {"command", "args"}
            ]
            for argument in arguments:
                command = ("docker " if docker_wrapper else "") + text(argument)
                if mutates(command):
                    found.append((filename, function_name, node.lineno))
                    break
    return found


def test_backend_compose_mutations_use_verified_binding_builders():
    found = []
    excluded = {"tests", "__pycache__", ".venv", "node_modules"}
    for path in sorted(ROOT.rglob("*.py")):
        relative = path.relative_to(ROOT)
        if not excluded.intersection(relative.parts):
            found.extend(violations(path.read_text(), relative.as_posix()))
    assert not found, "Raw mutating Compose dispatch bypasses verified binding: " + repr(found)


def test_guard_distinguishes_observation_guidance_and_real_dispatch():
    observations = """
def observe():
    subprocess.run(['docker', 'compose', 'config', '--format', 'json'])
    subprocess.run(['docker', 'compose', 'ps'])
    message = 'Run docker compose up -d on the host'
"""
    mutation = """
def change():
    command = ['docker', 'compose', 'up', '-d']
    subprocess.run(command)
"""
    build = """
def build():
    command = f'docker compose {flags} build engine'
    _run_updater_ephemeral(root, command=command)
"""
    assert not violations(observations, "api/example.py")
    assert violations(mutation, "api/example.py")
    assert violations(build, "api/example.py")


@pytest.mark.parametrize(
    "snippet",
    [
        "subprocess.run(get_docker_compose_cmd()+['up','-d'])",
        "subprocess.run([docker_bin,'compose','up','-d'])",
        "_run_docker(['compose','up','-d'])",
        "subprocess.run(MUTATING_COMMAND)",
        "_run_updater_ephemeral(root, {}, ['docker','compose','up','-d'])",
        "launch(['docker','compose','up','-d'])",
    ],
    ids=[
        "compose-command-factory", "dynamic-docker-binary", "docker-wrapper",
        "module-command-constant", "positional-updater-command", "imported-dispatch-alias",
    ],
)
def test_guard_rejects_each_reviewed_dispatch_bypass(snippet):
    source = (
        "from subprocess import run as launch\n"
        "MUTATING_COMMAND=['docker','compose','up','-d']\n"
        "def change(docker_bin,root):\n " + snippet + "\n"
    )
    assert violations(source, "api/example.py")


@pytest.mark.parametrize(
    "snippet",
    [
        "subprocess.run(get_docker_compose_cmd()+['ps','up'])",
        "subprocess.run([docker_bin,'compose','config','--services','up'])",
        "_run_docker(['compose','version'])",
        "subprocess.run(OBSERVATION_COMMAND)",
        "_run_updater_ephemeral(root, {}, ['docker','compose','--env-file','up','ps','build'])",
        "subprocess.run(['printf','%s','docker compose up -d'])",
    ],
)
def test_guard_allows_observation_and_printed_guidance_in_same_dispatch_shapes(snippet):
    source = (
        "OBSERVATION_COMMAND=['docker','compose','images']\n"
        "def observe(docker_bin,root):\n " + snippet + "\n"
    )
    assert not violations(source, "api/example.py")


def test_guard_follows_subprocess_alias_and_all_branch_command_assignments():
    source = """
from subprocess import run as launch
COMMAND = ['docker', 'compose', 'up', '-d']
def change(flag):
    if flag:
        command = COMMAND
    else:
        command = ['docker', 'compose', 'ps']
    launch(command)
"""
    assert violations(source, "api/example.py")


def test_recreate_lifecycle_is_not_exempt_from_the_dispatch_guard():
    source = """
def _recreate_via_compose():
    subprocess.run(['docker', 'compose', 'up', '-d'])
"""
    assert violations(source, "api/system.py")
