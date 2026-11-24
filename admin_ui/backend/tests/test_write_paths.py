"""Fail CI when Admin code introduces a configuration write outside its audited owner."""
import ast
from pathlib import Path
import re

import pytest


BACKEND = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize('source', [
    "from settings import ENV_PATH as destination\nopen(destination, 'a').close()",
    "from pathlib import Path as P\nwhere = P('/srv') / '.env'\nwhere.write_bytes(b'')",
    "import settings as s\nfrom io import open as edit\ntarget = s.LOCAL_CONFIG_PATH\nedit(target, mode='r+')",
    "import os as sysfs\nwhere = '/srv/config/ai-agent.yaml'\nsysfs.replace('staging', where)",
    "from shutil import copy2 as restore\nrestore('backup', '/other/ai-agent.local.yaml')",
    "from services.fs import atomic_write_lines as save\nsave('somewhere', [])",
    "from services import fs as files\nwrite = files.upsert_env_vars\nwrite(name, values)",
    "from services.env_writes import _persist_env as direct\ndirect(destination, document, False)",
    "from services import config_writers as history\nhistory._persist_yaml(destination, base, document)",
    "from agents_store import AgentsStore as DB\nwith DB() as data:\n data._update('x', greeting='y')",
    "from agents_store import AgentsStore\nmodify = AgentsStore()._delete\nmodify('x')",
    "statement = 'UPDATE agents SET greeting=?'\ndatabase.execute(statement, ['y'])",
    "connection.executescript('SELECT 1; DELETE FROM agents;')",
])
def test_scratch_module_reports_exact_location(tmp_path, source):
    scratch = tmp_path / 'scratch.py'
    scratch.write_text(source)
    issues = inspect_writes(scratch, tmp_path)
    assert len(issues) == 1 and issues[0].startswith(f"scratch.py:{len(source.splitlines())}:")


def test_allowlisted_function_cannot_write_live_configuration(tmp_path):
    path = tmp_path / 'api' / 'rebuild_jobs.py'
    path.parent.mkdir()
    path.write_text("from settings import ENV_PATH as target\nimport shutil as files\ndef _backup_env_file():\n files.copy2('backup', target)\n")
    assert inspect_writes(path, tmp_path)[0].startswith('api/rebuild_jobs.py:4:')


def test_public_writer_and_read_only_handle_are_allowed(tmp_path):
    path = tmp_path / 'reader.py'
    path.write_text("from services.env_writes import upsert_env_vars as write\n"
                    "from agents_store import AgentsStore\nfrom settings import ENV_PATH\n"
                    "open(ENV_PATH, mode='rb')\nwrite(ENV_PATH, values)\nAgentsStore().update('x', greeting='hello')")
    assert inspect_writes(path, tmp_path) == []


def test_admin_writes_use_audited_boundaries():
    issues = []
    for path in sorted(BACKEND.rglob('*.py')):
        if 'tests' not in path.relative_to(BACKEND).parts:
            issues.extend(inspect_writes(path, BACKEND))
    assert not issues, '\n' + '\n'.join(issues)


# Exact owning functions for non-config file writes. A recognized live destination
# still fails inside these functions. New write sites require an explicit review.
_RESOURCE_WRITERS = {
    'agents_migration.py': {
        '_migrate_at_path.clean_tmp': 'Discard the staging agent database and SQLite sidecars.',
        '_migrate_at_path.publish': 'Publish the journaled one-time import database.',
    },
    'api/calls.py': {
        '_ulaw_recording_to_wav_bytes': 'Encode a WAV response in memory.',
        '_prepare_recording': 'Prepare a private temporary recording snapshot.',
    },
    'api/config.py': {
        '_rotate_backups': 'Expire timestamped backup copies.',
        '_validate_ai_agent_config': 'Discard the temporary validation document.',
        'export_configuration': 'Discard the temporary YAML export.',
        '_write_provider_secret': 'Replace the separate mounted provider credential file.',
        'upload_vertex_credentials': 'Replace the separate mounted Vertex credential file.',
        'delete_vertex_credentials': 'Remove the mounted Vertex credential file.',
        'upload_google_calendar_credentials': 'Replace the external calendar credential file.',
        'delete_google_calendar_credentials': 'Remove the external calendar credential file.',
        '_persist_ms_token_cache': 'Store the Microsoft OAuth token cache.',
        'disconnect_microsoft_calendar': 'Remove the Microsoft OAuth token cache.',
    },
    'api/custom_models.py': {
        '_save_custom_models_unlocked': 'Store the custom model catalog JSON.',
        '_delete_with_sidecars': 'Remove downloaded models and verification sidecars.',
    },
    'api/local_ai.py': {'delete_model': 'Remove downloaded models and metadata.'},
    'api/outbound.py': {
        '_ulaw_to_wav_bytes': 'Encode a WAV response in memory.',
        'upload_recording_to_library': 'Store library audio.',
        'upload_voicemail_media': 'Store voicemail audio.',
        'upload_consent_media': 'Store consent audio.',
    },
    'api/rebuild_jobs.py': {
        '_backup_env_file': 'Create a timestamped backup before rebuilding.',
        '_rebuild_worker': 'Discard the rebuild-owned backup once finished.',
    },
    'api/system.py': {
        '_recreate_via_compose._raise_recreate_failure': 'Create and remove the recovery Compose override.',
        '_collect_directory_health': 'Create and remove a directory permission probe.',
        'fix_directory_issues': 'Repair the Asterisk sounds symlink.',
        '_write_updater_image_status': 'Persist the updater image status marker.',
        '_materialize_git_archive_context': 'Build and release a temporary updater build context.',
        '_ensure_updater_image_for_sha': 'Release the temporary updater build context.',
        '_write_update_job_marker': 'Persist the updater job status marker.',
    },
    'api/wizard.py': {
        '_ensure_models_dir_ready._is_writable_dir': 'Remove the model directory permission probe.',
        '_write_sha256_sidecar': 'Store the downloaded model checksum.',
        '_safe_extract_zip': 'Publish extracted models and discard staging files.',
        '_safe_extract_tar': 'Publish extracted models and discard staging files.',
        'download_single_model.download_worker': 'Publish downloaded artifacts and metadata.',
        'download_selected_models.download_file': 'Publish downloaded models and discard temporary files.',
        'download_selected_models.run_downloads': 'Write model metadata and remove download archives.',
        '_save_setup_config_locked': 'Write timestamped setup backups beside the live files.',
    },
    'auth.py': {
        '_write_first_run_password_file': 'Create the initial password handoff file.',
        'ensure_default_user': 'Initialize the separate user credentials store.',
        'save_users': 'Save the separate user credentials store.',
    },
    'main.py': {
        '_ensure_outbound_prompt_assets': 'Install bundled audio prompts.',
        '_cleanup_orphaned_model_downloads': 'Discard orphaned model downloads and staging directories.',
    },
    'services/config_state.py': {'snapshot': 'Publish the private local revision HMAC key.'},
    'services/login_throttle.py': {'remember_login_origin': 'Open the dedicated login-origin throttle database.'},
    'services/onboarding.py': {'write_state': 'Store the onboarding progress marker.'},
}

# These low-level operations execute inside the journal writer or its atomic helper.
_OWNERS = {
    'services/config_writers.py': {'writer_lock', '_persist_yaml'},
    'services/env_writes.py': {'_persist_env', 'rollback_env_file'},
    'services/fs.py': {'atomic_write_text', 'atomic_write_lines', 'upsert_env_vars', 'remove_env_vars'},
}
_LIVE_FILES = {'.env', 'ai-agent.yaml', 'ai-agent.local.yaml'}
_PATH_NAMES = {'ENV_PATH', 'CONFIG_PATH', 'LOCAL_CONFIG_PATH'}
_PRIVATE_AGENT = {'_create', '_update', '_delete', '_set_default', '_set_active', '_ensure_default_invariant',
                  '_upgrade_resource_policies', '_import_contexts'}
_AGENT_DML = re.compile(r'(?:^|;)\s*(?:insert(?:\s+or\s+\w+)?\s+into|replace\s+into|update(?:\s+or\s+\w+)?|delete\s+from)\s+[`"\[]?(?:main\.)?agents\b', re.I)


def _arg(call, index, name):
    return next((kw.value for kw in call.keywords if kw.arg == name),
                call.args[index] if len(call.args) > index else None)


class WriteVisitor(ast.NodeVisitor):
    def __init__(self, file):
        self.file = file
        self.scope = []
        self.bindings = {}
        self.issues = []

    def visit_FunctionDef(self, node):
        inherited = self.bindings.copy()
        self.scope.append(node.name)
        self.generic_visit(node)
        self.scope.pop()
        self.bindings = inherited

    visit_AsyncFunctionDef = visit_FunctionDef

    def visit_Import(self, node):
        for alias in node.names:
            if alias.asname:
                self.bindings[alias.asname] = alias.name

    def visit_ImportFrom(self, node):
        for alias in node.names:
            self.bindings[alias.asname or alias.name] = f'{node.module}.{alias.name}'

    def visit_Assign(self, node):
        self.generic_visit(node)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.bindings[target.id] = node.value

    def visit_AnnAssign(self, node):
        self.generic_visit(node)
        if isinstance(node.target, ast.Name) and node.value:
            self.bindings[node.target.id] = node.value

    def name(self, node, seen=frozenset()):
        if isinstance(node, ast.Name):
            binding = self.bindings.get(node.id)
            if binding is None or node.id in seen:
                return node.id
            return binding if isinstance(binding, str) else self.name(binding, seen | {node.id})
        if isinstance(node, ast.Attribute):
            return f'{self.name(node.value, seen)}.{node.attr}'
        if isinstance(node, ast.Call):
            return self.name(node.func, seen) + '()'
        return ''

    def live(self, expr, seen=frozenset()):
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return Path(expr.value).name in _LIVE_FILES
        if isinstance(expr, (ast.Name, ast.Attribute)):
            if self.name(expr).split('.')[-1] in _PATH_NAMES:
                return True
            if isinstance(expr, ast.Name) and expr.id not in seen:
                value = self.bindings.get(expr.id)
                return isinstance(value, ast.AST) and self.live(value, seen | {expr.id})
        if isinstance(expr, ast.JoinedStr) and expr.values:
            last = expr.values[-1]
            if isinstance(last, ast.FormattedValue):
                return self.live(last.value, seen)
            return self.live(last, seen)
        if isinstance(expr, ast.BinOp):
            return self.live(expr.right, seen)
        if isinstance(expr, ast.Call):
            if isinstance(expr.func, ast.Attribute) and expr.func.attr in {'resolve', 'absolute'}:
                return self.live(expr.func.value, seen)
            return bool(expr.args) and self.live(expr.args[-1], seen)
        return False

    def string(self, node, seen=frozenset()):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node.value
        if isinstance(node, ast.JoinedStr):
            return ''.join(self.string(v, seen) for v in node.values)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return self.string(node.left, seen) + self.string(node.right, seen)
        if isinstance(node, ast.Name) and node.id not in seen:
            return self.string(self.bindings.get(node.id), seen | {node.id})
        return ''

    def destinations(self, call, name):
        method = name.split('.')[-1]
        receiver = call.func.value if isinstance(call.func, ast.Attribute) else None
        if method in {'atomic_write_text', 'atomic_write_lines', 'set_key', 'unset_key'}:
            return [_arg(call, 0, 'path')]
        if name in {'os.replace', 'os.rename', 'shutil.move'}:
            return [_arg(call, 0, 'src'), _arg(call, 1, 'dst')]
        if name in {'shutil.copy', 'shutil.copy2', 'shutil.copyfile', 'os.link', 'os.symlink'}:
            return [_arg(call, 1, 'dst')]
        if name in {'os.remove', 'os.unlink', 'shutil.rmtree'}:
            return [_arg(call, 0, 'path')]
        if method in {'unlink', 'write_text', 'write_bytes', 'touch', 'rename'}:
            return [receiver, _arg(call, 0, 'target')] if method == 'rename' else [receiver]
        if method == 'replace' and ('pathlib.Path(' in name or self.live(_arg(call, 0, 'target')) or self.live(receiver)):
            return [receiver, _arg(call, 0, 'target')]
        if name == 'os.open':
            flags = _arg(call, 1, 'flags')
            if flags and re.search(r'\bO_(?:CREAT|WRONLY|RDWR|TRUNC|APPEND)\b', ast.unparse(flags)):
                return [_arg(call, 0, 'path')]
        elif method in {'open', 'fdopen'} and name != 'PIL.Image.open':
            library_open = name in {'open', 'builtins.open', 'io.open', 'os.fdopen', 'wave.open', 'codecs.open'}
            mode = _arg(call, 1 if library_open else 0, 'mode')
            if mode is not None and (not isinstance(mode, ast.Constant) or any(x in str(mode.value) for x in 'wax+')):
                return [_arg(call, 0, 'file') if library_open else receiver]
        return []

    def visit_Call(self, node):
        qualified = self.name(node.func)
        method = qualified.split('.')[-1]
        scope = '.'.join(self.scope)
        problem = None
        migration = self.file == 'agents_migration.py' and scope in {'run_migration', '_import_contexts'}
        if method in _PRIVATE_AGENT or (method in {'execute', 'executemany', 'executescript'} and
                                        _AGENT_DML.search(self.string(_arg(node, 0, 'sql')))):
            if self.file not in {'agents_store.py', 'services/agent_writes.py'} and not migration:
                problem = 'agent mutation outside the grouped writer'
        elif (method == '_persist_env' and self.file != 'services/env_writes.py' or
              method == '_persist_yaml' and self.file != 'services/config_writers.py'):
            problem = 'private persistence must run inside the journal writer'
        elif scope not in _OWNERS.get(self.file, ()):
            if method in {'upsert_env_vars', 'remove_env_vars'} and '.env_writes.' not in qualified:
                problem = 'use the revisioned environment writer'
            destinations = self.destinations(node, qualified)
            if destinations:
                if any(self.live(destination) for destination in destinations):
                    problem = 'live configuration must go through its revision writer'
                elif scope not in _RESOURCE_WRITERS.get(self.file, ()):
                    problem = 'unreviewed file writer'
        if problem:
            self.issues.append(f'{self.file}:{node.lineno}: {method}: {problem}')
        self.generic_visit(node)


def inspect_writes(path, root):
    visitor = WriteVisitor(path.relative_to(root).as_posix())
    visitor.visit(ast.parse(path.read_text(), filename=str(path)))
    return visitor.issues


@pytest.mark.parametrize('operation,args,slug,fields', [
    ('create', (), None, {'display_name': 'test'}),
    ('update', ('test',), 'test', {'display_name': 'test'}),
    ('set_default', ('test',), 'test', {}),
    ('set_active', ('test', False), 'test', {'is_active': False}),
    ('delete', ('test',), 'test', {}),
])
def test_public_agent_mutators_enter_grouped_writer(monkeypatch, operation, args, slug, fields):
    from agents_store import AgentsStore
    from services import agent_writes

    calls = []
    def record(store, name, key, changes):
        calls.append((store, name, key, changes))
        return 'recorded', 1

    monkeypatch.setattr(agent_writes, 'store_operation', record)
    store = object.__new__(AgentsStore)
    kwargs = fields if operation in {'create', 'update'} else {}
    assert getattr(store, operation)(*args, **kwargs) == 'recorded'
    assert calls == [(store, operation, slug, fields)]
