#!/usr/bin/env python3
"""Root-only disposable Linux qualification of the shipped host repair template.

Run on a disposable CI runner: sudo python3 tests/rigs/update_index_repair.py
No Docker, installed checkout mutations, network access or operator files.
"""
import os
from pathlib import Path
import pwd
import re
import shutil
import stat
import subprocess
import tempfile
import unittest

SOURCE = Path(__file__).resolve().parents[2] / 'admin_ui/frontend/src/utils/updateOwnershipRecovery.ts'
TEMPLATE = re.search(r"export const isolatedIndexRepairTemplate = String.raw`(.*?)`;", SOURCE.read_text(), re.S).group(1)
PROGRAM = TEMPLATE.split("<<'PY'\n", 1)[1].removesuffix('\nPY')


@unittest.skipUnless(os.name == 'posix' and os.geteuid() == 0 and os.uname().sysname == 'Linux',
                     'requires a disposable native Linux root runner')
class ShippedIndexRepair(unittest.TestCase):
    def setUp(self):
        self.owner = next(entry for entry in pwd.getpwall() if entry.pw_name == 'nobody')
        self.temporary = Path(tempfile.mkdtemp(prefix='ava-index-repair-'))
        self.temporary.chmod(0o755)
        self.repo = self.temporary / 'checkout'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True)
        (self.repo / 'tracked').write_text('preserve tracked bytes\n')
        (self.repo / 'nested').mkdir()
        (self.repo / 'nested/tracked').write_text('preserve nested bytes\n')
        subprocess.run(['git', '-C', str(self.repo), 'add', 'tracked', 'nested/tracked'], check=True)
        (self.repo / '.agent').mkdir()
        (self.repo / '.agent/state').write_text('preserve operator state\n')
        for directory, dirs, files in os.walk(self.repo):
            for path in [Path(directory), *(Path(directory) / name for name in dirs + files)]:
                os.chown(path, self.owner.pw_uid, self.owner.pw_gid, follow_symlinks=False)
        self.index = self.repo / '.git/index'
        os.chown(self.index, 0, 0)
        self.contents = self.index.read_bytes()
        self.outside = self.temporary / 'outside'
        self.outside.write_text('outside must remain root owned\n')

    def tearDown(self):
        shutil.rmtree(self.temporary)

    def run_repair(self, *, unprivileged=False, account=None):
        def drop():
            os.setgroups([])
            os.setgid(self.owner.pw_gid)
            os.setuid(self.owner.pw_uid)
        return subprocess.run(
            ['python3', '-', str(self.repo), account or self.owner.pw_name],
            input=PROGRAM, text=True, capture_output=True, timeout=10,
            preexec_fn=drop if unprivileged else None,
        )

    def assert_refused(self, **kwargs):
        before = self.index.lstat()
        result = self.run_repair(**kwargs)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual((self.index.lstat().st_uid, self.index.lstat().st_gid),
                         (before.st_uid, before.st_gid))
        self.assertEqual(self.outside.stat().st_uid, 0)
        self.assertEqual(self.outside.read_text(), 'outside must remain root owned\n')
        self.assertNotIn('Repaired only', result.stdout)
        return result

    def test_regular_isolated_index_is_only_repaired_object(self):
        paths = [self.repo, self.repo / '.git', self.repo / '.agent', self.repo / '.agent/state', self.repo / 'tracked', self.outside]
        before = [(p.stat().st_uid, p.stat().st_gid) for p in paths]
        result = self.run_repair()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('Repaired only .git/index', result.stdout)
        self.assertEqual((self.index.stat().st_uid, self.index.stat().st_gid),
                         (self.owner.pw_uid, self.owner.pw_gid))
        self.assertEqual(self.index.read_bytes(), self.contents)
        self.assertEqual([(p.stat().st_uid, p.stat().st_gid) for p in paths], before)

    def test_nonroot_cannot_repair_root_index(self):
        self.assert_refused(unprivileged=True)

    def test_symlink_index_cannot_change_external_target(self):
        self.index.unlink()
        self.index.symlink_to(self.outside)
        self.assert_refused()

    def test_hardlink_index_cannot_change_external_target(self):
        self.index.unlink()
        os.link(self.outside, self.index)
        self.assert_refused()

    def test_linked_git_directory_outside_checkout_is_refused(self):
        moved = self.temporary / 'external-git'
        (self.repo / '.git').rename(moved)
        (self.repo / '.git').symlink_to(moved)
        self.assert_refused()
        self.assertEqual((moved / 'index').stat().st_uid, 0)

    def test_git_worktree_pointer_outside_checkout_is_refused(self):
        moved = self.temporary / 'external-git'
        (self.repo / '.git').rename(moved)
        (self.repo / '.git').write_text(f'gitdir: {moved}\n')
        result = self.run_repair()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((moved / 'index').stat().st_uid, 0)

    def test_tracked_file_mismatch_refuses_partial_repair(self):
        os.chown(self.repo / 'tracked', 0, 0)
        self.assertIn('extends beyond', self.assert_refused().stderr)

    def test_tracked_parent_mismatch_refuses_partial_repair(self):
        os.chown(self.repo / 'nested', 0, 0)
        self.assertIn('extends beyond', self.assert_refused().stderr)

    def test_updater_state_symlink_refuses_partial_repair(self):
        shutil.rmtree(self.repo / '.agent')
        (self.repo / '.agent').symlink_to(self.temporary)
        self.assertIn('symlink', self.assert_refused().stderr)

    def test_other_git_metadata_mismatch_refuses_partial_repair(self):
        os.chown(self.repo / '.git/HEAD', 0, 0)
        self.assertIn('extends beyond', self.assert_refused().stderr)

    def test_updater_state_mismatch_refuses_partial_repair(self):
        os.chown(self.repo / '.agent/state', 0, 0)
        self.assertIn('extends beyond', self.assert_refused().stderr)

    def test_wrong_confirmed_account_is_refused(self):
        self.assertIn('confirmed non-root', self.assert_refused(account='root').stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
