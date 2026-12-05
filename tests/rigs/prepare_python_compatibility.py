"""Exercise embedded host helpers under the supported Python interpreter.

Run with a read-only checkout and a private writable /tmp; no Docker/PBX/API calls.
"""
import ast
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading

ROOT = Path(__file__).resolve().parents[2]


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, str(ROOT / relative))
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


def main():
    failures = []
    def check(name, function):
        try:
            function()
            print(name + ': PASS')
        except Exception as error:
            failures.append(name)
            print(name + ': FAIL ' + repr(error))

    def probe_checks():
        p = load('compat_probe', 'cli/internal/updatepreflight/probe.py')
        assert p.command([sys.executable, '-c', 'print("observed")']).strip() == 'observed'
        context = p._profile_target
        first = context.set('outer')
        second = context.set('inner')
        context.reset(second)
        assert context.get() == 'outer'
        observed = []
        thread = threading.Thread(target=lambda: observed.append(context.get()))
        thread.start(); thread.join()
        assert observed == [None]
        context.reset(first)
        assert context.get() is None
        p._run = lambda *args: (_ for _ in ()).throw(RuntimeError('synthetic failure'))
        try:
            p.run('/fixture', [], preliminary=True)
        except RuntimeError:
            pass
        else:
            raise AssertionError('expected failure')
        assert p._profile_target.get() is None and not p._allow_unverified_external.get()
        original = p.subprocess.run
        def git(args, **kwargs):
            assert '-C' not in args and kwargs.get('cwd') == '/fixture'
            tail = args[3:]
            if tail == ['rev-parse', 'HEAD']:
                output = 'a' * 40
            elif tail[:2] == ['rev-parse', '--verify']:
                output = tail[2].split('^')[0]
            else:
                output = 'app=FastAPI(version="' + ('7.7.5' if tail[1].startswith('a') else '7.7.6') + '")'
            return subprocess.CompletedProcess(args, 0, output + '\n', '')
        try:
            p.subprocess.run = git
            assert p.stepping_stone_hop('/fixture', 'a'*40, 'b'*40)
            assert len(p.profile_target_files('/fixture', 'b'*40)) == len(p.MEASURED_CPU_INPUTS)
        finally:
            p.subprocess.run = original

    def listener_checks():
        report = load('compat_report', 'cli/internal/prepare8/report.py')
        # Exercise the shipped placeholders, rather than only importing the
        # module: Python 3.6 lacks str.isascii, reached on the first ${...}.
        source = (ROOT/'config/ai-agent.yaml').read_text()
        assert '${LOCAL_WS_URL' in source
        expanded = report.expand_listener_yaml(source, ['LOCAL_WS_URL=ws://fixture:8765'])
        assert '${LOCAL_WS_URL' not in expanded
        assert 'ws://fixture:8765' in expanded
        assert report.expand_listener_yaml('${PORT:-15000}', []) == '15000'
        assert report.expand_listener_yaml('${PORT:=15001}', []) == '15001'
        assert report.expand_listener_yaml('${PORT}', ['PORT=15002']) == '15002'
        # Non-ASCII identifiers retain the engine's literal placeholder behavior.
        assert report.expand_listener_yaml('${PÖRT:-15003}', []) == '${PÖRT:-15003}'

    def host_checks():
        h = load('compat_host', 'cli/internal/prepare8/host.py')
        def command(args, **kwargs):
            assert '-C' not in args and str(kwargs.get('cwd')) == '/fixture'
            return b'fixture'
        h.command = command
        assert h.git(Path('/fixture'), 'status') == b'fixture'
        h.read_tree = lambda *args: b'app=FastAPI(version="7.7.6")'
        assert h.tree_version('/fixture', 'a'*40) == '7.7.6'
        h.read_tree = lambda *args: b'app=FastAPI(version=776)'
        try:
            h.tree_version('/fixture', 'a'*40)
        except h.Refused:
            pass
        else:
            raise AssertionError('accepted numeric version')

    def record_checks():
        r = load('compat_record', 'cli/internal/prepare8/record.py')
        assert r._receipt_time('2026-12-03T12:00:00.1+00:00') == r._receipt_time('2026-12-03T12:00:00.100000Z')
        for value in ['2026-02-30T12:00:00Z', '2026-12-03T12:00:00+01:00', '2026-12-03T12:00:00.1234567Z']:
            try:
                r._receipt_time(value)
            except r.Unavailable:
                continue
            raise AssertionError('accepted invalid time')

    def receipt_checks():
        r = load('compat_receipt', 'cli/internal/prepare8/receipt.py')
        source = ast.parse((ROOT/'tests/upgrade/test_rc_backup_receipt.py').read_text())
        function = next(node for node in source.body if isinstance(node, ast.FunctionDef) and node.name == 'sample_receipt')
        namespace = {'os': os, 'receipt_module': lambda: r.binding}
        tree = ast.parse('')
        tree.body = [function]
        exec(compile(tree, '<synthetic-receipt>', 'exec'), namespace)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()/'install'
            records = root/'data/upgrade-prep/backup-receipts'
            records.mkdir(parents=True)
            for path in [root, root/'data', records.parent, records]: path.chmod(0o755)
            value = namespace['sample_receipt'](root)
            value['issuer']['profile'] = 'operator_trusted_same_uid' if os.geteuid() == 1000 else 'qualified_distinct_uid'
            expected = {key:value[key] for key in ['install_path','source_commit','tool','selection','configuration']}
            mapping = dict(uid_map='0 0 4294967295\n',gid_map='0 0 4294967295\n',reader_uid=1000,reader_gid=1000,device=root.stat().st_dev)
            path = records/(value['backup_id']+'.json')
            path.write_text(json.dumps(value)); path.chmod(0o644)
            result = r.read_receipts(root, expected, mapping, now=datetime(2026,1,2,3,5,tzinfo=timezone.utc))
            assert result['state'] == 'verified', result
            # Equivalent UTC spellings must remain ambiguous, not pick a winner.
            value['backup_id'] = 'c'*32
            value['completed_at'] = '2026-01-02T03:04:07Z'
            second = records/(value['backup_id']+'.json')
            second.write_text(json.dumps(value)); second.chmod(0o644)
            result = r.read_receipts(root, expected, mapping, now=datetime(2026,1,2,3,5,tzinfo=timezone.utc))
            assert result['reason'] == 'ambiguous', result
            second.unlink()
            original_scandir = r.os.scandir
            def replaced(path):
                entries = original_scandir(path)
                records.rename(records.parent/'displaced-records')
                records.mkdir(mode=0o755)
                return entries
            supported = r.os.supports_fd
            try:
                if original_scandir in supported:
                    r.os.supports_fd = supported | {replaced}
                r.os.scandir = replaced
                result = r.read_receipts(root, expected, mapping, now=datetime(2026,1,2,3,5,tzinfo=timezone.utc))
                assert result['state'] == 'not_verified', result
            finally:
                r.os.scandir = original_scandir
                r.os.supports_fd = supported

    for name, function in [('preflight', probe_checks), ('listener', listener_checks), ('host', host_checks), ('record', record_checks), ('receipt', receipt_checks)]:
        check(name, function)
    assert not failures, failures


if __name__ == '__main__':
    main()
