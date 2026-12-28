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
    "from pbx_helper.blocks import write_target as change\nchange(path, digest, body)",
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


def test_pbx_helper_cannot_publish_through_another_directory_descriptor(tmp_path):
    path = tmp_path / "pbx_helper" / "blocks.py"
    path.parent.mkdir()
    path.write_text("import os\ndef write_target():\n os.replace(stage_name, target.name, "
                    "src_dir_fd=parent_fd, dst_dir_fd=another_fd)\n")
    assert inspect_writes(path, tmp_path)


def test_pbx_cleanup_cannot_unlink_a_different_name_or_directory(tmp_path):
    path = tmp_path / "pbx_helper" / "blocks.py"
    path.parent.mkdir()
    path.write_text("import os\ndef _remove_stage():\n os.unlink(target, dir_fd=parent_fd)\n"
                    " os.unlink(name, dir_fd=other)\n")
    assert len(inspect_writes(path, tmp_path)) == 2


def test_dispatch_lock_cannot_follow_a_supplied_path(tmp_path):
    path = tmp_path / "services" / "chat_action_dispatch.py"
    path.parent.mkdir()
    path.write_text("import os\nfrom services.admin_state import validate_admin_state\n"
                    "def _execution_lock(ident):\n directory = validate_admin_state()\n"
                    " os.open(directory / ident, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)\n")
    assert any("unreviewed chat action lock" in item for item in inspect_writes(path, tmp_path))


def test_public_writer_and_read_only_handle_are_allowed(tmp_path):
    path = tmp_path / 'reader.py'
    path.write_text("from services.env_writes import upsert_env_vars as write\n"
                    "from agents_store import AgentsStore\nfrom settings import ENV_PATH\n"
                    "open(ENV_PATH, mode='rb')\nwrite(ENV_PATH, values)\nAgentsStore().update('x', greeting='hello')")
    assert inspect_writes(path, tmp_path) == []


@pytest.mark.parametrize('source', [
    "import os\ndef file_lock(path):\n os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o660)",
    "import os\ndef _atomic_write(path, value):\n os.unlink(path)",
    "import os\ndef _atomic_write(path, value):\n os.replace(temporary, another_target)",
    "def cancel_stopped_job(root, job_id):\n directory = root / '.agent/updates'\n path = directory / 'jobs' / (job_id + '.json')\n file_lock(directory / 'other.lock', 'refuse', create=True)",
    "def cancel_stopped_job(root, job_id):\n directory = root / 'config'\n path = directory / 'jobs' / (job_id + '.json')\n _atomic_write(path, {})",
    "def cancel_stopped_job(root, job_id):\n directory = root / '.agent/updates'\n path = root / '.env'\n _atomic_write(path, {})",
])
def test_updater_control_review_does_not_allow_other_modes_or_targets(tmp_path, source):
    path = tmp_path / 'services' / 'update_job_control.py'
    path.parent.mkdir()
    path.write_text(source)
    assert inspect_writes(path, tmp_path)


def test_admin_writes_use_audited_boundaries():
    issues = []
    for path in sorted(BACKEND.rglob('*.py')):
        if 'tests' not in path.relative_to(BACKEND).parts:
            issues.extend(inspect_writes(path, BACKEND))
    assert not issues, '\n' + '\n'.join(issues)


# Reviewed file writers and the destination expressions each may mutate.
# An additional destination or helper call requires explicit review.
_DESTINATIONS = {
    'services/alerts.py': {'_db': {'path'}},
    # Core's private agent-command seed (Admin state, 0600) and its public trust files only.
    'services/agent_command_key.py': {
        '_write_private': {'temporary', 'path', 'fd'},
        '_publish': {'temporary', 'name', 'fd'},
    },
    # Persisted release cleanup progress and fixed locks; never config or credentials.
    'services/docker_cleanup.py': {
        '_write': {"str(root / 'latest.json')"},
        '_lock': {"root / 'cleanup.lock'"},
        '_submission_lock': {"root / 'submission.lock'"},
    },
    'assistant/gate.py': {'record': {'path'}},
    # Host network fix job state only (status JSON for a job id it generated); never config or credentials.
    'services/host_network_fix.py': {'_write': {'temporary'}},
    'assistant/limits.py': {'acquire': {'self.path'}},
    'services/revision_privacy.py': {
        'scrub_legacy_receipts': {"str(db_path) + '.engine-migrations.jsonl'"},
    },
    'services/admin_state_migration.py': {
        '_publish': {'destination'},
        '_retire': {'source'},
    },
    'agents_migration.py': {
        '_migrate_at_path.clean_tmp': {'tmp + suffix'},
        '_migrate_at_path.publish': {'final', 'tmp'},
    },
    'api/calls.py': {
        '_ulaw_recording_to_wav_bytes': {'buf'},
        '_prepare_recording': {'snapshot'},
    },
    'api/config.py': {
        '_rotate_backups': {'old_backup'},
        '_validate_ai_agent_config': {'tmp_path'},
        'export_configuration': {'tmp_name'},
        '_write_provider_secret': {'target', 'temp_path'},
        'upload_vertex_credentials': {'VERTEX_CREDENTIALS_PATH', 'temp_path'},
        'delete_vertex_credentials': {'VERTEX_CREDENTIALS_PATH'},
        'upload_google_calendar_credentials': {'target_path', 'tmp_path'},
        'delete_google_calendar_credentials': {'safe_target_path'},
        '_persist_ms_token_cache': {'safe_path', 'tmp_path'},
        'disconnect_microsoft_calendar': {'path'},
    },
    'api/custom_models.py': {
        '_save_custom_models_unlocked': {'CUSTOM_MODELS_FILE', 'tmp'},
        '_delete_with_sidecars': {'disk_path', 'sidecar'},
    },
    'api/local_ai.py': {
        'delete_model': {'abs_model_path', 'json_path'},
    },
    'api/outbound.py': {
        '_ulaw_to_wav_bytes': {'buf'},
        'upload_recording_to_library': {'path'},
        'upload_voicemail_media': {'path'},
        'upload_consent_media': {'path'},
    },
    'api/rebuild_jobs.py': {
        '_backup_env_file': {'Path(backup_path)'},
        '_rebuild_worker': {'backup_path'},
    },
    'api/system.py': {
        '_recreate_via_compose._recreate_failure_result': {'fd', 'recovery_override_path'},
        '_collect_directory_health': {'test_file'},
        '_fix_directory_issues': {'asterisk_sounds_link'},
        '_write_updater_image_status': {'path', 'tmp'},
        '_materialize_git_archive_context': {'archive_path', 'context_dir', 'tarfile', 'target'},
        '_ensure_updater_image_for_sha': {'cleanup_context'},
        '_write_update_job_marker': {'state_path', 'tmp'},
    },
    'api/wizard.py': {
        '_ensure_models_dir_ready._is_writable_dir': {'tmp'},
        '_write_sha256_sidecar': {"f'{path}.sha256'"},
        '_safe_extract_zip': {'dst', 'src', 'staging'},
        '_safe_extract_tar': {'dst', 'src', 'staging', 'tarfile'},
        'download_single_model.download_worker': {'config_dest', 'final_path', 'meta_path', 'temp_file', 'tmp_cfg', 'tmp_voc', 'tmp_voice', 'vocoder_dest', 'voice_dest'},
        'download_selected_models.download_file': {'dest_path', 'tmp_path'},
        'download_selected_models.run_downloads': {'archive_path', "archive_path + '.sha256'", "os.path.join(stt_dir, root, '.download.json')", 'zip_path', "zip_path + '.sha256'"},
        '_save_setup_config_locked': {"f'{CONFIG_PATH}.bak.{timestamp}'"},
    },
    'auth.py': {
        '_write_first_run_password_file': {'fd'},
        'ensure_default_user': {'USERS_PATH', 'fd'},
        'save_users': {'os.path.realpath(USERS_PATH)'},
    },
    'main.py': {
        '_ensure_outbound_prompt_assets': {'dst'},
        '_cleanup_orphaned_model_downloads': {'extract_path', 'part_file'},
    },
    'services/config_writers.py': {
        'writer_lock': {'path'},
        '_persist_yaml': {'backup_path', 'path', 'temp_path'},
    },
    'services/service_identities.py': {'_finish': {'staged', 'path'}, '_provision': {'staged', 'fd'}},
    'services/accounts.py': {'__init__': {'self.path'}},
    'services/env_writes.py': {
        '_persist_env': {'path'},
        'rollback_env_file': {'path'},
    },
    'services/fs.py': {
        'atomic_write_text': {'path', 'temp_path'},
        'atomic_write_lines': {'path'},
    },
    'services/history_gaps.py': {'append_gap_events': {'marker', 'fd'}, 'remove_gap_marker': {'marker'}},
    'services/login_throttle.py': {
        'remember_login_origin': {'path'},
    },
    'services/onboarding.py': {
        'write_state': {'str(path)'},
    },
}

# These low-level operations execute inside the journal writer or its atomic helper.
_OWNERS = {
    'services/config_writers.py': {'writer_lock', '_persist_yaml'},
    'services/env_writes.py': {'_persist_env', 'rollback_env_file'},
    'services/fs.py': {'atomic_write_text', 'atomic_write_lines', 'upsert_env_vars', 'remove_env_vars'},
}
# A call can route its live path through a reviewed helper, including an alias.
# Only the two journal persistence functions own rotation of their live file.
_RESOURCE_HELPERS = {scope.rsplit('.', 1)[-1] for file, table in _DESTINATIONS.items()
                     for scope in table if scope not in _OWNERS.get(file, ())}
_PBX_JOURNAL_OPS = {
    "_pbx_publish": {"os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 384)",
                     "os.fdopen(fd, 'wb')", "os.replace(tmp, path)", "tmp.unlink(missing_ok=True)"},
    "lock": {"os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK, 384)"},
    "_settle": {"(folder / (kind + '.before')).unlink(missing_ok=True)", "pending.unlink()"},
}
_PATH_HELPER_CALLS = {
    "ensure_private_database": {
        ("services/accounts.py", "__init__", "self.path"),
        ("assistant/limits.py", "acquire", "self.path"),
        ("services/alerts.py", "_db", "path"),
        ("services/backup_import.py", "_create_file", "path"),
        ("assistant/gate.py", "record", "path"),
        ("services/login_throttle.py", "remember_login_origin", "path"),
        ("services/caller_pins.py", "_open", "self._db"),
        ("services/caller_pins.py", "_open", "self._vault"),
        ("services/caller_pins.py", "_rebuild", "self._db"),
        ("services/caller_pins.py", "_rebuild", "self._vault"),
    },
    # Only fixed updater leases and this validated job record may enter these
    # private helpers. Their low-level write operations are separately reviewed.
    "file_lock": {
        ("services/update_job_control.py", "serialized_submission.wrapped", "root / '.agent/updates/control.lock'"),
        ("services/update_job_control.py", "cancel_stopped_job", "directory / 'control.lock'"),
        ("services/update_job_control.py", "cancel_stopped_job", "directory / 'update.lock'"),
    },
    "_atomic_write": {("services/update_job_control.py", "cancel_stopped_job", "path")},
    "_pbx_publish": {("services/pbx_journal.py", "_pbx_json", "path"),
                     ("services/pbx_journal.py", "save_preimage", "_folder(row['run_id']) / file_name")},
    "_pbx_json": {("services/pbx_journal.py", "save", "_folder(row['run_id']) / 'journal.json'"),
                  ("services/pbx_journal.py", "create", "root / 'index.json'"),
                  ("services/pbx_journal.py", "_settle", "_root() / 'index.json'")},
    "write_target": {("pbx_helper/ops.py", "_mutate", "path")},
    '_rotate_backups': {
        ('services/env_writes.py', '_persist_env', 'str(path)'),
        ('services/config_writers.py', '_persist_yaml', 'path'),
    },
    'append_gap_events': {('services/config_writers.py', '_remember_gap', 'marker')},
    'remove_gap_marker': {('services/config_writers.py', '_settle_gap', 'marker')},
    '_persist_env': {
        ('services/env_writes.py', scope, 'path') for scope in ('patch_env', 'write_env_text', 'restore_env_fields')
    } | {('services/backup_import.py', 'apply', 'target'),
         ('services/env_writes.py', 'replace_setup_env.persist', 'path')},
    '_persist_yaml': {
        ('services/config_writers.py', 'write_yaml', 'path'),
        ('services/backup_import.py', 'apply', 'str(target)'),
    },
}
# For backup-import recovery, allow particular operations, operands and modes.
# A reviewed destination is not general permission to rewrite or remove it.
# Knowledge paths have been validated and opened using directory descriptors.
_VAULT_IDENTITY_OPS = {
    '_publish': {
        'os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384, dir_fd=directory)',
        "os.fdopen(fd, 'wb')",
        'os.link(temporary, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)',
        'os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)',
        'os.unlink(temporary, dir_fd=directory)',
    },
    'initialize': {"os.mkdir('vault', 488, dir_fd=root)"},
}
_KNOWLEDGE_OPS = {
    '_supports_rename': {
        'os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 384, dir_fd=fd)',
        "_rename_at(fd, 'first', fd, 'second', exchange=True)",
        "_rename_at(fd, 'first', fd, 'second')",
        "_rename_at(fd, 'first', fd, 'moved')",
    },
    '_mkdir': {
        'os.mkdir(name, mode, dir_fd=parent)',
    },
    '_publish': {
        '_rename_at(directory, stage, directory, name, exchange=True)',
        "os.fdopen(fd, 'wb')",
        'os.link(stage, name, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)',
        'os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode, dir_fd=directory)',
        'os.unlink(stage, dir_fd=directory)',
    },
    '_move_checked': {
        '_rename_at(dstfd, new, srcfd, old)',
        '_rename_at(srcfd, old, dstfd, new)',
    },
    '_delete_checked': {
        'os.unlink(held, dir_fd=directory)',
    },
    '_remember': {
        'os.unlink(entry, dir_fd=bucket)',
        'os.unlink(expired, dir_fd=bucket)',
    },
    '_folder.persist': {
        'os.mkdir(name, 488, dir_fd=root)',
        'os.rmdir(name, dir_fd=root)',
    },
}


_IMPORT_RECOVERY_OPS = {
    "_publish_if_absent": {"os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384)",
                           "os.fdopen(fd, 'wb')", "os.link(stage, target)", "stage.unlink(missing_ok=True)"},
    "_restore": {"os.rename(target, held)", "target.open('r+b')", "os.link(held, target)", "held.unlink()",
                 "stage.unlink(missing_ok=True)"},
    "_new_key": {"os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384)",
                 "os.fdopen(fd, 'wb')"},
    "prepare": {"_key_path(path, group).unlink(missing_ok=True)"},
    "_discard_accepted_staging": {"scratch.unlink(missing_ok=True)"},
    "recover": {"path.unlink()", "_key_path(path, group).unlink(missing_ok=True)",
                "_key_path(path, orphan).unlink(missing_ok=True)"},
}
# Exact modes, operands and cleanup for cancellation only: create the shared
# lease exclusively; write a unique adjacent staging file; replace one existing
# job after two held leases, identity CAS and stopped-runner proof. Never remove
# a job, lock, source file or backup as cleanup.
_UPDATE_CONTROL_OPS = {
    "file_lock": {"os.open(path.name, os.O_RDONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 432, dir_fd=parent_fd)"},
    "_atomic_write": {"os.fdopen(fd, 'w')", "os.replace(temporary, path)", "os.unlink(temporary)"},
}

_PBX_WRITE_OPS = {
    "os.open(stage_name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 384, dir_fd=parent_fd)",
    "os.fdopen(stage_fd, 'wb')",
    "os.replace(stage_name, target.name, src_dir_fd=parent_fd, dst_dir_fd=parent_fd)",
    "os.unlink(stage_name, dir_fd=parent_fd)",
}

_PAIRING_WRITES = {
    "_write": {
        "os.unlink(temporary, dir_fd=directory)",
        "os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384, dir_fd=directory)",
        "os.fdopen(fd, 'wb')",
        "os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)",
    },
    "_provision": {"os.replace(_NEXT, _PRIVATE, src_dir_fd=priv_fd, dst_dir_fd=priv_fd)"},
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
                destination = _arg(call, 0, 'file') if library_open else receiver
                if name == 'os.fdopen' and isinstance(destination, ast.Call) and self.name(destination.func) == 'os.open':
                    destination = _arg(destination, 0, 'path')
                return [destination]
        return []

    def visit_Call(self, node):
        qualified = self.name(node.func)
        method = qualified.split('.')[-1]
        scope = '.'.join(self.scope)
        problem = None
        migration = self.file == 'agents_migration.py' and scope in {'run_migration', '_import_contexts'}
        if method in _PATH_HELPER_CALLS:
            path = _arg(node, 0, 'base_path' if method == '_rotate_backups' else 'path')
            if path is None or (self.file, scope, ast.unparse(path)) not in _PATH_HELPER_CALLS[method]:
                problem = 'private helper must receive the journal-owned target'
            elif method == 'ensure_private_database':
                preserve = self.file in {'assistant/gate.py', 'services/login_throttle.py'}
                expected = ('ensure_private_database(' + ast.unparse(path)
                            + (', tighten_existing=False)' if preserve else ')'))
                if ast.unparse(node) != expected or self.live(path):
                    problem = 'SQLite helper must preserve its reviewed target and mode policy'
            elif self.file == 'services/update_job_control.py' and method in {'file_lock', '_atomic_write'}:
                required = ({"root": "Path(root_from() if root_from is not None else os.getenv('PROJECT_ROOT', '/app/project'))"}
                            if scope == 'serialized_submission.wrapped' else
                            {"directory": "root / '.agent/updates'", "path": "directory / 'jobs' / (job_id + '.json')"})
                if any(name not in self.bindings or ast.unparse(self.bindings[name]) != expected
                       for name, expected in required.items()):
                    problem = 'updater control target must stay in its fixed job directory'
        elif method in _RESOURCE_HELPERS and any(self.live(arg) for arg in [*node.args, *(kw.value for kw in node.keywords)]):
            problem = 'file helper cannot receive the live configuration path'
        elif method in _PRIVATE_AGENT or (method in {'execute', 'executemany', 'executescript'} and
                                        _AGENT_DML.search(self.string(_arg(node, 0, 'sql')))):
            if self.file not in {'agents_store.py', 'services/agent_writes.py'} and not migration:
                problem = 'agent mutation outside the grouped writer'
        else:
            owner = scope in _OWNERS.get(self.file, ())
            if not owner and method in {'upsert_env_vars', 'remove_env_vars'} and '.env_writes.' not in qualified:
                problem = 'use the revisioned environment writer'
            destinations = self.destinations(node, qualified)
            approved = _DESTINATIONS.get(self.file, {}).get(scope, ())
            if self.file == 'services/knowledge_identity.py' and (destinations or method in {'mkdir', 'rmdir'}):
                if ast.unparse(node) not in _VAULT_IDENTITY_OPS.get(scope, ()):
                    problem = 'unreviewed vault identity operation or directory descriptor'
            elif self.file == 'services/knowledge_writes.py' and (destinations or method in {'mkdir', 'rmdir', '_rename_at'}):
                if ast.unparse(node) not in _KNOWLEDGE_OPS.get(scope, ()):
                    problem = 'unreviewed knowledge operation or directory descriptor'
            elif self.file == 'services/knowledge_uploads.py' and (destinations or method in {'mkdir', 'rmdir'}):
                approved_ops = {"_remove": {"os.unlink(name, dir_fd=directory)", "os.rmdir(ident, dir_fd=pending)"},
                                "_stage": {"os.mkdir(ident, 448, dir_fd=pending)"}}
                if ast.unparse(node) not in approved_ops.get(scope, ()):
                    problem = 'unreviewed pending upload operation or directory descriptor'
            elif self.file == 'services/knowledge_recovery.py' and (destinations or method in {'mkdir', 'rmdir', '_rename_at', '_move_checked'}):
                allowed = {"writes._move_checked(directory, name, directory, held, expected_sha256, verify)",
                           "os.unlink(held, dir_fd=directory)"}
                if scope != "acknowledge_copy" or ast.unparse(node) not in allowed:
                    problem = "unreviewed knowledge recovery operation or directory descriptor"
            elif destinations and self.file == 'services/sqlite_files.py':
                if (scope != 'ensure_private_database' or ast.unparse(node) !=
                        'os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384)'):
                    problem = 'SQLite creation must exclusively open the reviewed new inode'
            elif destinations and self.file == 'services/backup_import.py':
                if ast.unparse(node) not in _IMPORT_RECOVERY_OPS.get(scope, ()):
                    problem = 'unreviewed backup recovery operation'
            elif destinations and self.file == 'services/pbx_journal.py':
                if ast.unparse(node) not in _PBX_JOURNAL_OPS.get(scope, ()):
                    problem = 'unreviewed PBX journal operation'
            elif destinations and self.file == 'services/update_job_control.py':
                if ast.unparse(node) not in _UPDATE_CONTROL_OPS.get(scope, ()):
                    problem = 'unreviewed updater control operation'
            elif destinations and self.file == 'services/upgrade_prep_gate.py':
                # Reviewed fixed preparation-selection journal under nofollow
                # installation dirfds; these operations cannot select config files.
                allowed = {
                    "os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384, dir_fd=fd)",
                    "os.fdopen(file_fd, 'wb')",
                    "os.replace(temporary, 'preparation-selection.json', src_dir_fd=fd, dst_dir_fd=fd)",
                    "os.unlink(temporary, dir_fd=fd)",
                }
                if (scope != 'save_selection' or ast.unparse(node) not in allowed
                        or ast.unparse(self.bindings.get('temporary', ast.Constant(None))) != "'.selection-' + os.urandom(16).hex()"):
                    problem = 'unreviewed preparation selection operation'
            elif destinations and self.file == 'pbx_helper/blocks.py':
                approved = (_PBX_WRITE_OPS if scope == 'write_target' else
                            {"os.unlink(name, dir_fd=parent_fd)"} if scope == '_remove_stage' else set())
                if ast.unparse(node) not in approved:
                    problem = 'unreviewed PBX target write'
            elif destinations and self.file == "api/system.py" and scope == "_restart_claim":
                directory = self.bindings.get("directory")
                if not (
                    isinstance(directory, ast.Call)
                    and self.name(directory.func) == "services.admin_state.validate_admin_state"
                    and not directory.args and not directory.keywords
                    and ast.unparse(node) == (
                        "os.open(directory / f'.chat-restart-{container_name}.lock', "
                        "os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 384)"
                    )
                ):
                    problem = "unreviewed chat restart lock destination"
            elif destinations and self.file == "services/chat_action_dispatch.py":
                directory = self.bindings.get("directory")
                if not (
                    scope == "_execution_lock"
                    and isinstance(directory, ast.Call)
                    and self.name(directory.func) == "services.admin_state.validate_admin_state"
                    and not directory.args and not directory.keywords
                    and ast.unparse(node) == (
                        "os.open(directory / f'.chat-action-{int(ident[0], 16)}.lock', "
                        "os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 384)"
                    )
                ):
                    problem = "unreviewed chat action lock destination"
            elif destinations and self.file == "services/bot_control.py":
                directory = self.bindings.get("directory")
                # One reviewed lock per optional service: the bot and the agent.
                locks = {"retry_install": "optional-bot-retry.lock", "retry_agent_install": "optional-agent-retry.lock"}
                if not (
                    scope in locks
                    and isinstance(directory, ast.Call)
                    and self.name(directory.func) == "services.admin_state.validate_admin_state"
                    and not directory.args and not directory.keywords
                    and ast.unparse(node) == (
                        f"os.open(directory / '{locks[scope]}', "
                        "os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 384)"
                    )
                ):
                    problem = "unreviewed optional bot state operation"
            elif destinations and self.file == "services/whatsapp_service.py":
                directory = self.bindings.get("directory")
                if not (
                    scope == "act"
                    and isinstance(directory, ast.Call)
                    and self.name(directory.func) == "services.admin_state.validate_admin_state"
                    and not directory.args and not directory.keywords
                    and ast.unparse(node) == (
                        "os.open(directory / 'optional-whatsapp.lock', "
                        "os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 384)"
                    )
                ):
                    problem = "unreviewed optional WhatsApp state operation"
            elif destinations and self.file == "services/engine_pairing.py":
                if ast.unparse(node) not in _PAIRING_WRITES.get(scope, ()):
                    problem = "unreviewed pairing operation"
            elif destinations:
                if not owner and any(self.live(destination) for destination in destinations):
                    problem = 'live configuration must go through its revision writer'
                elif any(destination is None or ast.unparse(destination) not in approved for destination in destinations):
                    problem = 'unreviewed file write destination'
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


@pytest.mark.parametrize("source", [
    "from api.config import _rotate_backups as remove\nfrom settings import ENV_PATH\nremove(ENV_PATH)",
    "import settings\nfrom api.custom_models import _delete_with_sidecars as change\nchange(settings.CONFIG_PATH)",
])
def test_privileged_helpers_cannot_accept_an_unreviewed_live_argument(tmp_path, source):
    path = tmp_path / "api" / "config.py"
    path.parent.mkdir()
    path.write_text(source)
    assert inspect_writes(path, tmp_path)


def test_reviewed_backup_helper_rejects_a_new_write_destination(tmp_path):
    path = tmp_path / "api/config.py"
    path.parent.mkdir()
    path.write_text("import os\ndef _rotate_backups(base_path):\n os.remove(base_path)")
    assert inspect_writes(path, tmp_path)[0].startswith("api/config.py:3:")


def test_backup_recovery_only_mutates_its_reviewed_operands(tmp_path):
    path = tmp_path / "services" / "backup_import.py"
    path.parent.mkdir()
    path.write_text("import os\ndef _restore(row):\n os.rename(held, target)\n target.unlink()\n")
    assert len(inspect_writes(path, tmp_path)) == 2


def test_backup_recovery_paths_derive_from_the_journal_configuration():
    module = ast.parse((BACKEND / "services" / "backup_import.py").read_text())
    functions = {node.name: node for node in module.body if isinstance(node, ast.FunctionDef)}
    def assignments(scope):
        return {(ast.unparse(node.targets[0]), ast.unparse(node.value)) for node in ast.walk(functions[scope])
                if isinstance(node, ast.Assign)}
    assert {value for key, value in assignments("_new_key") if key == "key_path"} == {"_key_path(path, group)"}
    assert {value for key, value in assignments("_new_key") if key == "fd"} == {
        "os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384)"}
    cleanup = functions["_discard_accepted_staging"]
    scratch_loop, = [n for n in ast.walk(cleanup) if isinstance(n, ast.For) and ast.unparse(n.target) == "(scratch, expected)"]
    assert ast.unparse(scratch_loop.iter) == (
        "((_released_path(target, group), row['desired_hash']), (_restore_stage(target, group), row['before_hash']))"
    )
    for scope in ("_restore", "apply"):
        assert {value for key, value in assignments(scope) if key == "target"} == {"_target(key)"}
    assert {value for key, value in assignments("_restore") if key == "held"} == {"_released_path(target, group)"}
    assert {value for key, value in assignments("_restore") if key == "stage"} == {"_restore_stage(target, group)"}
    assert {value for key, value in assignments("_publish_if_absent") if key == "fd"} == {
        "os.open(stage, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 384)"}
    for scope in ("_create_file", "recover"):
        assert {ast.unparse(n.iter) for n in ast.walk(functions[scope])
                if isinstance(n, ast.For) and ast.unparse(n.target) == "path"} == {"_locations(history)"}


def test_gap_marker_write_targets_only_resource_scoped_evidence_files():
    module = ast.parse((BACKEND / "services" / "config_writers.py").read_text())
    handler = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "_remember_gap")
    loops = [node for node in ast.walk(handler) if isinstance(node, ast.For)]
    assert [(ast.unparse(loop.target), ast.unparse(loop.iter)) for loop in loops] == [
        ("marker", "_gap_markers(path)")]
    settle = next(node for node in module.body if isinstance(node, ast.FunctionDef) and node.name == "_settle_gap")
    sources, = [item.value for item in settle.body if isinstance(item, ast.Assign)
                and ast.unparse(item.targets[0]) == "sources"]
    assert ast.unparse(sources) == "{marker: history_gaps.read(marker) for marker in _gap_markers(path)}"
    cleanup, = [node for node in ast.walk(settle) if isinstance(node, ast.For)]
    assert ast.unparse(cleanup.iter) == "sources.items()" and ast.unparse(cleanup.target) == "(marker, entries)"


def test_home_state_only_opens_private_sibling_database():
    src = (Path(__file__).resolve().parents[1] / "services/alerts.py").read_text()
    functions = {node.name:node for node in ast.parse(src).body if isinstance(node,ast.FunctionDef)}
    path_source = ast.unparse(functions["_path"].body)
    open_calls = [ast.unparse(node) for node in ast.walk(functions["_db"]) if isinstance(node,ast.Call)
                  and ast.unparse(node.func) == "os.open"]
    assert path_source == "return account_db_path().with_name('alerts.db')"
    assert ast.unparse(functions["_db"].body[0]) == "path = _path()"
    assert open_calls == []
    helpers = [ast.unparse(node) for node in ast.walk(functions["_db"])
               if isinstance(node, ast.Call) and ast.unparse(node.func) == "ensure_private_database"]
    assert helpers == ["ensure_private_database(path)"]


@pytest.mark.parametrize('operation', [
    'os.unlink(stage, dir_fd=other)',
    'os.mkdir(untrusted, 448, dir_fd=directory)',
    '_rename_at(directory, stage, other, name, exchange=True)',
])
def test_knowledge_file_operations_require_reviewed_descriptors_and_targets(tmp_path, operation):
    module = tmp_path / 'services' / 'knowledge_writes.py'
    module.parent.mkdir()
    module.write_text('import os\ndef _publish(directory, stage):\n ' + operation)
    assert inspect_writes(module, tmp_path)


@pytest.mark.parametrize("operation", [
    "os.unlink(temporary, dir_fd=other)",
    "os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=other)",
    "os.link(temporary, alternate, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)",
    "os.mkdir('unreviewed', 0o750, dir_fd=root)",
])
def test_vault_identity_operations_pin_the_directory_and_operands(tmp_path, operation):
    module = tmp_path/"services"/"knowledge_identity.py"
    module.parent.mkdir()
    module.write_text("import os\ndef _publish(directory, name):\n " + operation)
    assert inspect_writes(module, tmp_path)


def test_model_check_only_writes_its_private_database():
    source = (BACKEND / "assistant/gate.py").read_text()
    funcs = {node.name: node for node in ast.parse(source).body if isinstance(node, ast.FunctionDef)}
    assert ast.unparse(funcs["_path"].body) == "return account_db_path().with_name('model-evaluations.db')"
    assert ast.unparse(funcs["record"].body[0]) == "path = _path()"
    opens = [ast.unparse(node) for node in ast.walk(funcs["record"])
             if isinstance(node, ast.Call) and ast.unparse(node.func) == "os.open"]
    assert opens == []
    helpers = [ast.unparse(node) for node in ast.walk(funcs["record"])
               if isinstance(node, ast.Call) and ast.unparse(node.func) == "ensure_private_database"]
    assert helpers == ["ensure_private_database(path, tighten_existing=False)"]


@pytest.mark.parametrize("call", [
    "os.replace(_NEXT, _PRIVATE, src_dir_fd=priv_fd, dst_dir_fd=pub_fd)",
    "os.replace(_NEXT, PUBLIC_KEY.name, src_dir_fd=priv_fd, dst_dir_fd=pub_fd)",
    "os.unlink(temporary, dir_fd=pub_fd)",
])
def test_pairing_write_guard_requires_the_reviewed_basenames_and_directory_fds(tmp_path, call):
    path = tmp_path / "services" / "engine_pairing.py"
    path.parent.mkdir()
    path.write_text("import os\ndef _provision(rotate):\n    " + call + "\n")
    assert any("unreviewed pairing operation" in issue for issue in inspect_writes(path, tmp_path))

def test_only_key_basename_and_reviewed_material_are_published_by_pairing():
    module = ast.parse((BACKEND / "services/engine_pairing.py").read_text())
    writes = {ast.unparse(node) for node in ast.walk(module) if
              isinstance(node, ast.Call) and ast.unparse(node.func) == "_write"}
    assert writes == {"_write(priv_fd, _NEXT, pending, 384)",
                      "_write(pub_fd, PUBLIC_KEY.name, _public_bytes(pending), 420)",
                      "_write(pub_fd, PUBLIC_KEY.name, _public_bytes(live), 420)"}
    names = {ast.unparse(n.targets[0]): ast.literal_eval(n.value) for n in module.body
             if isinstance(n, ast.Assign) and ast.unparse(n.targets[0]) in {"_NEXT", "_PRIVATE"}}
    assert names == {"_NEXT": "admin-engine.next", "_PRIVATE": "admin-engine.key"}


@pytest.mark.parametrize("snippet", [
    "def _pbx_publish(path, raw):\n os.replace(tmp, alternate)",
    "def _settle(row):\n (folder / kind).unlink(missing_ok=True)",
    "def save(row):\n _pbx_json(settings.ENV_PATH, row)",
    "def save_preimage(row, kind, raw):\n _pbx_publish(operator_path, raw)",
])
def test_private_pbx_journal_rejects_alternate_resource_destinations(tmp_path, snippet):
    path = tmp_path / "services" / "pbx_journal.py"
    path.parent.mkdir()
    path.write_text("import os\n" + snippet)
    assert inspect_writes(path, tmp_path)


@pytest.mark.parametrize(("before", "after"), [
    ("retry_install", "other_owner"),
    ("optional-bot-retry.lock", "optional-agent-retry.lock"),
    ("validate_admin_state()", "configured_state_dir()"),
    ("validate_admin_state()", "validate_admin_state(other_directory)"),
    ("    os.open", "    directory = other_directory\n    os.open"),
    ("optional-bot-retry.lock", "another.lock"),
    ("os.O_NOFOLLOW | ", ""),
    ("os.O_WRONLY", "os.O_TRUNC"),
    ("0o600", "0o644"),
])
def test_bot_retry_lock_only_opens_the_reviewed_private_state_file(tmp_path, before, after):
    path = tmp_path / "services" / "bot_control.py"
    path.parent.mkdir()
    source = (
        "import os\nfrom services.admin_state import validate_admin_state\n"
        "def retry_install():\n"
        "    directory = validate_admin_state()\n"
        "    os.open(directory / 'optional-bot-retry.lock', os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)\n"
    )
    path.write_text(source)
    assert inspect_writes(path, tmp_path) == []
    path.write_text(source.replace(before, after))
    assert len(inspect_writes(path, tmp_path)) == 1


@pytest.mark.parametrize(("before", "after"), [
    ("retry_agent_install", "other_owner"),
    ("optional-agent-retry.lock", "optional-bot-retry.lock"),
    ("os.O_NOFOLLOW | ", ""),
    ("0o600", "0o644"),
])
def test_agent_retry_lock_only_opens_the_reviewed_private_state_file(tmp_path, before, after):
    path = tmp_path / "services" / "bot_control.py"
    path.parent.mkdir()
    source = (
        "import os\nfrom services.admin_state import validate_admin_state\n"
        "def retry_agent_install():\n"
        "    directory = validate_admin_state()\n"
        "    os.open(directory / 'optional-agent-retry.lock', os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)\n"
    )
    path.write_text(source)
    assert inspect_writes(path, tmp_path) == []
    path.write_text(source.replace(before, after))
    assert len(inspect_writes(path, tmp_path)) == 1


@pytest.mark.parametrize(("before", "after"), [
    ("def act", "def other_owner"),
    ("validate_admin_state()", "configured_state_dir()"),
    ("optional-whatsapp.lock", "another.lock"),
    ("os.O_NOFOLLOW | ", ""),
    ("0o600", "0o644"),
])
def test_whatsapp_service_lock_only_opens_the_reviewed_private_state_file(tmp_path, before, after):
    path = tmp_path / "services" / "whatsapp_service.py"
    path.parent.mkdir()
    source = (
        "import os\nfrom services.admin_state import validate_admin_state\n"
        "def act(action):\n"
        "    directory = validate_admin_state()\n"
        "    os.open(directory / 'optional-whatsapp.lock', os.O_CREAT | os.O_NOFOLLOW | os.O_WRONLY, 0o600)\n"
    )
    path.write_text(source)
    assert inspect_writes(path, tmp_path) == []
    path.write_text(source.replace(before, after))
    assert len(inspect_writes(path, tmp_path)) == 1


@pytest.mark.parametrize("operation", [
    "os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)",
    "os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_TRUNC, 0o600)",
    "os.open(other, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)",
])
def test_sqlite_creation_guard_requires_exact_exclusive_new_inode(tmp_path, operation):
    module = tmp_path / 'services' / 'sqlite_files.py'
    module.parent.mkdir()
    module.write_text('import os\ndef ensure_private_database(path):\n ' + operation)
    assert inspect_writes(module, tmp_path)


@pytest.mark.parametrize("operation", [
    "ensure_private_database(other)",
    "ensure_private_database(path, tighten_existing=False)",
    "ensure_private_database(path, extra=True)",
])
def test_sqlite_helper_guard_pins_target_and_mode_policy(tmp_path, operation):
    module = tmp_path / 'services' / 'alerts.py'
    module.parent.mkdir()
    module.write_text('def _db():\n ' + operation)
    assert inspect_writes(module, tmp_path)
