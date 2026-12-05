"""Real isolated foreground groups; no Docker, sockets or installed state."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from scripts.upgrade_recovery import restore

ROOT = Path(__file__).resolve().parents[2]
WORKER = r'''
import contextlib, json, os, signal, sys
from scripts.upgrade_recovery import common, restore
kind, signal_name, protected = sys.argv[1:]
parent_group = os.getpgrp()
child = """
import os, signal, sys, time
for number in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
    signal.signal(number, signal.SIG_DFL)
signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGINT, signal.SIGHUP, signal.SIGTERM])
os.killpg(int(sys.argv[1]), getattr(signal, sys.argv[2]))
time.sleep(0.03)
print('child completed')
"""
runtime = restore.Runtime({'installation': {'docker_host': 'unix:///invented-never-opened.sock'}})
invoke = common.run if kind == 'backup' else runtime.run
scope = common.protected_cleanup() if protected == 'yes' else common.handling_interrupts(signal.SIG_IGN)
with scope:
    try:
        result = invoke([sys.executable, '-B', '-c', child, str(parent_group), signal_name], timeout=2)
        finished = result.strip() == b'child completed'
    except (common.Refused, restore.Refused):
        finished = False
print(json.dumps({'finished': finished}))
'''


@pytest.mark.parametrize('kind', ['backup', 'restore'])
@pytest.mark.parametrize('signal_name', ['SIGINT', 'SIGHUP', 'SIGTERM'])
@pytest.mark.parametrize('protected', [True, False], ids=['protected', 'normal-control'])
def test_child_that_resets_handlers_and_signal_mask_survives_only_protected_phase(kind, signal_name, protected):
    result = subprocess.run(
        [sys.executable, '-B', '-c', WORKER, kind, signal_name, 'yes' if protected else 'no'],
        cwd=ROOT, start_new_session=True, capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)['finished'] is protected


@pytest.mark.parametrize('kind', ['backup', 'restore'])
def test_protected_timeout_reaps_the_isolated_child_group(tmp_path, kind):
    marker = tmp_path/'must-not-finish'
    code = r'''
import contextlib, pathlib, subprocess, sys, time
from scripts.upgrade_recovery import common, restore
runtime = restore.Runtime({'installation': {'docker_host': 'unix:///invented-never-opened.sock'}})
invoke = common.run if sys.argv[1] == 'backup' else runtime.run
grandchild = "import pathlib,time;time.sleep(0.5);pathlib.Path(" + repr(sys.argv[2]) + ").write_text('orphan finished')"
child = "import subprocess,sys,time;subprocess.Popen([sys.executable,'-c'," + repr(grandchild) + "]);time.sleep(5)"
with common.protected_cleanup():
    try: invoke([sys.executable,'-c',child], timeout=0.15)
    except (common.Refused, restore.Refused): pass
    else: raise AssertionError('timeout was not reported')
time.sleep(0.7)
assert not pathlib.Path(sys.argv[2]).exists(), 'timed-out child left a running descendant'
'''
    result = subprocess.run([sys.executable, '-B', '-c', code, kind, str(marker)],
                            cwd=ROOT, start_new_session=True, capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_check_restored_ctrl_c_reports_cancelled_without_path_failure(monkeypatch, capsys, tmp_path):
    def interrupt(*args):
        raise KeyboardInterrupt()
    monkeypatch.setattr(restore, 'check_restored', interrupt)
    assert restore.main(['--install', str(tmp_path/'install'), '--backup', str(tmp_path/'backup'), '--check-restored']) == 2
    output = capsys.readouterr()
    assert 'restored check cancelled' in output.err.lower()
    assert 'local paths or backup could not be verified' not in output.err
    assert not output.out
