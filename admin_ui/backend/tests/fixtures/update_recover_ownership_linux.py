"""Synthetic root fixtures; execute shipped functions, never the update workflow."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SOURCES = Path(sys.argv.pop())
RECOVERY_BYTES = (SOURCES / "recovery").read_bytes()
RUNNER_BYTES = (SOURCES / "runner").read_bytes()
recovery = RECOVERY_BYTES.decode()
main_invocation = '\nmain "$@"\n'
assert recovery.count(main_invocation) == 1
SOURCE_BYTES = recovery.replace(main_invocation, "\n").encode()
assert SOURCE_BYTES + b'main "$@"\n' == RECOVERY_BYTES
start = RUNNER_BYTES.index(b"drop_to_project_owner() {\n")
end_marker = b'\n}\n\ndrop_to_project_owner "$@"'
end = RUNNER_BYTES.index(end_marker, start) + len(b"\n}")
GUARD_BYTES = RUNNER_BYTES[start:end]
print(json.dumps({"recovery_source_sha256": hashlib.sha256(RECOVERY_BYTES).hexdigest(),
                  "sourced_without_final_main_sha256": hashlib.sha256(SOURCE_BYTES).hexdigest(),
                  "only_final_main_removed": True,
                  "runner_source_sha256": hashlib.sha256(RUNNER_BYTES).hexdigest(),
                  "actual_guard_slice_sha256": hashlib.sha256(GUARD_BYTES).hexdigest(),
                  "guard_slice_bytes": [start, end]}, sort_keys=True))


class RecoveryOwnership(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir="/opt")
        self.addCleanup(self.temp.cleanup)
        self.scratch = Path(self.temp.name)
        self.scratch.chmod(0o711)  # Host recovery must not need ACLs for fixture ancestors.
        self.repo = self.scratch / "project"
        self.repo.mkdir()
        self.source = self.scratch / "recover-source.sh"
        self.source.write_bytes(SOURCE_BYTES)
        self.guard = self.scratch / "guard.sh"
        self.guard.write_bytes(b'#!/bin/bash\nset -euo pipefail\nPROJECT_ROOT="$1"\n' +
                               GUARD_BYTES + b'\ndrop_to_project_owner "$@"\n'
                               b'printf "guard_owner_uid=%s\\n" "$(id -u)"\n')
        self.guard.chmod(0o755)

    def git(self, *args, input=None):
        return subprocess.run(["git", "-c", "safe.directory=" + str(self.repo),
                               "-C", str(self.repo), *args], input=input,
                              capture_output=True, check=True)

    def repo_fixture(self):
        self.git("init", "--quiet")
        self.git("config", "user.name", "Synthetic fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        (self.repo / "README").write_bytes(b"Synthetic tracked file\n")
        self.git("add", "README")
        self.git("commit", "--quiet", "-m", "fixture")
        for directory, dirs, files in os.walk(self.repo):
            os.chown(directory, 1000, 1000)
            for name in files:
                os.chown(Path(directory) / name, 1000, 1000)

    def repair(self, fd_limit=None):
        prefix = f"ulimit -n {fd_limit}; " if fd_limit else ""
        return subprocess.run(["bash", "-c", prefix + 'source "$1"; REPO="$2"; '
                               'repair_git_metadata_ownership', "bash", str(self.source), str(self.repo)],
                              capture_output=True, text=True, timeout=15)

    def guard_result(self):
        return subprocess.run(["bash", str(self.guard), str(self.repo)],
                              capture_output=True, text=True, timeout=15)

    def file_bytes_and_identity(self):
        return {str(p.relative_to(self.repo)): (hashlib.sha256(p.read_bytes()).hexdigest(),
                p.stat().st_dev, p.stat().st_ino, p.stat().st_mode)
                for p in self.repo.rglob("*") if p.is_file() and not p.is_symlink()}

    def test_full_metadata_repair_then_actual_guard(self):
        self.repo_fixture()
        self.git("repack", "-ad")
        self.git("update-ref", "refs/tags/v8.0.0", "HEAD")
        loose = self.git("hash-object", "-w", "--stdin", input=b"new synthetic loose object").stdout.decode().strip()
        (self.repo / ".git/FETCH_HEAD").write_bytes(b"synthetic fetch metadata\n")
        selected = [self.repo / ".git/index", self.repo / ".git/FETCH_HEAD",
                    self.repo / ".git/refs/tags/v8.0.0",
                    self.repo / ".git/objects" / loose[:2] / loose[2:]]
        selected += list((self.repo / ".git/objects/pack").glob("*.pack"))
        selected += list((self.repo / ".git/objects/pack").glob("*.idx"))
        self.assertGreaterEqual(len(selected), 6)
        for p in selected:
            os.chown(p, 0, 0)
        before = self.file_bytes_and_identity()
        refused = self.guard_result()
        self.assertEqual(2, refused.returncode, refused.stdout + refused.stderr)
        self.assertIn("differs from Git metadata owner UID 0", refused.stderr)
        self.assertNotIn("guard_owner_uid=", refused.stdout)
        result = self.repair()
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(before, self.file_bytes_and_identity())
        mismatched = [p for p in [self.repo / ".git", *(self.repo / ".git").rglob("*")]
                      if p.lstat().st_uid != 1000 or p.lstat().st_gid != 1000]
        self.assertEqual([], mismatched)
        passed = self.guard_result()
        self.assertEqual(0, passed.returncode, passed.stdout + passed.stderr)
        self.assertEqual("guard_owner_uid=1000", passed.stdout.strip())
        print(json.dumps({"guard_before_refused": True, "guard_before_exit": refused.returncode,
                          "guard_after_owner_uid": 1000, "metadata_mismatches_after": 0,
                          "selected_root_files": len(selected), "metadata_bytes_inode_mode_preserved": True}))

    def ownership_witness(self):
        return {str(p.relative_to(self.repo)): (p.lstat().st_uid, p.lstat().st_gid,
                p.lstat().st_ino, p.lstat().st_mode, p.lstat().st_ctime_ns)
                for p in [self.repo, *self.repo.rglob("*")]}

    def assert_shared_metadata_refused(self, path):
        os.chown(path, 0, 0)
        os.chown(self.repo / ".git/index", 0, 0)
        outside = self.scratch / "outside-alias"
        os.link(path, outside)
        before = self.ownership_witness()
        alias_before = outside.stat()
        result = self.repair()
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("shared", result.stderr)
        self.assertEqual(before, self.ownership_witness())
        self.assertEqual((alias_before.st_uid, alias_before.st_gid, alias_before.st_ino,
                          alias_before.st_ctime_ns),
                         (outside.stat().st_uid, outside.stat().st_gid, outside.stat().st_ino,
                          outside.stat().st_ctime_ns))
        print(json.dumps({"shared_metadata_refused_before_phase_write": True,
                          "outside_alias_unchanged": True}))

    def test_hardlinked_pack_refused_before_any_phase_write(self):
        self.repo_fixture()
        self.git("repack", "-ad")
        self.assert_shared_metadata_refused(next((self.repo / ".git/objects/pack").glob("*.pack")))

    def test_hardlinked_index_refused_before_any_phase_write(self):
        self.repo_fixture()
        self.assert_shared_metadata_refused(self.repo / ".git/index")

    def tracked_repair(self, names, fd_limit=None):
        listing = self.scratch / "tracked.nul"
        listing.write_bytes(b"\0".join(n.encode() for n in names) + b"\0")
        prefix = f"ulimit -n {fd_limit}; " if fd_limit else ""
        return subprocess.run(["bash", "-c", prefix + 'source "$1"; REPO="$2"; '
                               'TARGET_UID=1000; TARGET_GID=1000; TARGET_GROUPS=1000; '
                               'TRAVERSAL_STATE="$4"; safe_chown_tracked_paths "$3"',
                               "bash", str(self.source), str(self.repo), str(listing),
                               str(self.scratch / "traversal-state")],
                              capture_output=True, text=True, timeout=15)

    def test_hardlinked_tracked_leaf_refused_before_parent_or_earlier_leaf_write(self):
        self.repo_fixture()
        parent = self.repo / "src"
        parent.mkdir()
        safe = parent / "a-safe"
        safe.write_bytes(b"synthetic safe tracked file")
        shared = parent / "z-shared"
        shared.write_bytes(b"synthetic shared tracked file")
        outside = self.scratch / "outside-tracked-alias"
        os.link(shared, outside)
        before = self.ownership_witness()
        alias_before = outside.stat()
        result = self.tracked_repair(["src/a-safe", "src/z-shared"])
        self.assertNotEqual(0, result.returncode, result.stdout + result.stderr)
        self.assertIn("shared", result.stderr)
        self.assertEqual(before, self.ownership_witness())
        self.assertEqual((alias_before.st_uid, alias_before.st_gid, alias_before.st_ino,
                          alias_before.st_ctime_ns),
                         (outside.stat().st_uid, outside.stat().st_gid, outside.stat().st_ino,
                          outside.stat().st_ctime_ns))
        self.assertFalse((self.scratch / "traversal-state").exists())

    def test_normal_tracked_leaf_is_pinned_and_repaired(self):
        self.repo_fixture()
        path = self.repo / "README"
        os.chown(path, 0, 0)
        before = (path.read_bytes(), path.stat().st_ino, path.stat().st_mode)
        result = self.tracked_repair(["README"])
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(1000, path.stat().st_uid)
        self.assertEqual(before, (path.read_bytes(), path.stat().st_ino, path.stat().st_mode))

    def test_symlinked_metadata_root_refuses_without_target_change(self):
        self.repo_fixture()
        real = self.scratch / "outside-git"
        (self.repo / ".git").rename(real)
        (self.repo / ".git").symlink_to(real, target_is_directory=True)
        os.chown(real / "index", 0, 0)
        before = (real / "index").stat()
        result = self.repair()
        self.assertEqual(2, result.returncode)
        self.assertIn("refusing automatic repair", result.stderr)
        after = (real / "index").stat()
        self.assertEqual((before.st_uid, before.st_gid, before.st_ino),
                         (after.st_uid, after.st_gid, after.st_ino))
        print(json.dumps({"symlink_git_root_refused": True, "outside_target_unchanged": True}))

    def test_wrong_owned_internal_symlink_refuses_before_phase_write(self):
        self.repo_fixture()
        outside = self.scratch / "outside-objects"
        outside.mkdir()
        victim = outside / ("b" * 38)
        victim.write_bytes(b"synthetic outside object\n")
        link = self.repo / ".git/objects/aa"
        link.symlink_to(outside, target_is_directory=True)
        before = self.ownership_witness()
        result = self.repair()
        self.assertNotEqual(0, result.returncode)
        self.assertIn("symlink", result.stderr)
        self.assertEqual(before, self.ownership_witness())
        self.assertEqual(0, victim.stat().st_uid)

    def test_owner_matching_internal_symlink_is_untouched_not_followed(self):
        self.repo_fixture()
        outside = self.scratch / "outside-objects"
        outside.mkdir()
        victim = outside / ("b" * 38)
        victim.write_bytes(b"synthetic outside object\n")
        link = self.repo / ".git/objects/aa"
        link.symlink_to(outside, target_is_directory=True)
        os.chown(link, 1000, 1000, follow_symlinks=False)
        before = link.lstat()
        result = self.repair()
        self.assertEqual(0, result.returncode, result.stderr)
        after = link.lstat()
        self.assertEqual((before.st_uid, before.st_gid, before.st_ino, before.st_ctime_ns),
                         (after.st_uid, after.st_gid, after.st_ino, after.st_ctime_ns))
        self.assertEqual(0, victim.stat().st_uid)

    def test_wrong_owned_tracked_symlink_refuses_before_phase_write(self):
        self.repo_fixture()
        os.chown(self.repo / "README", 0, 0)
        outside = self.scratch / "outside-file"
        outside.write_bytes(b"synthetic outside")
        link = self.repo / "linked"
        link.symlink_to(outside)
        before = self.ownership_witness()
        result = self.tracked_repair(["README", "linked"])
        self.assertNotEqual(0, result.returncode)
        self.assertIn("symlink", result.stderr)
        self.assertEqual(before, self.ownership_witness())
        self.assertEqual(0, outside.stat().st_uid)

    def test_owner_matching_tracked_symlink_is_untouched(self):
        self.repo_fixture()
        link = self.repo / "linked"
        link.symlink_to(self.scratch / "missing")
        os.chown(link, 1000, 1000, follow_symlinks=False)
        before = link.lstat()
        result = self.tracked_repair(["README", "linked"])
        self.assertEqual(0, result.returncode, result.stderr)
        after = link.lstat()
        self.assertEqual((before.st_uid, before.st_gid, before.st_ino, before.st_ctime_ns),
                         (after.st_uid, after.st_gid, after.st_ino, after.st_ctime_ns))

    def test_tracked_symlink_parent_refuses_without_chowning_link(self):
        self.repo_fixture()
        outside = self.scratch / "outside-directory"
        outside.mkdir()
        (outside / "file").write_bytes(b"outside")
        (self.repo / "linked").symlink_to(outside, target_is_directory=True)
        before = self.ownership_witness()
        result = self.tracked_repair(["linked/file"])
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(before, self.ownership_witness())
        self.assertEqual(0, (outside / "file").stat().st_uid)

    def test_later_tracked_refusal_reports_completed_git_phase_and_rerun(self):
        self.repo_fixture()
        os.chown(self.repo / ".git/index", 0, 0)
        path = self.repo / "README"
        os.chown(path, 0, 0)
        outside = self.scratch / "outside-tracked-alias"
        os.link(path, outside)
        args = ["bash", "-c", 'source "$1"; REPO="$2"; '
                'prepare_owner_execution; repair_git_metadata_ownership; repair_tracked_paths_ownership',
                "bash", str(self.source), str(self.repo)]
        result = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertNotEqual(0, result.returncode)
        self.assertIn("Git metadata ownership repair completed", result.stdout, result.stdout + result.stderr)
        self.assertIn("earlier", result.stderr)
        self.assertEqual(1000, (self.repo / ".git/index").stat().st_uid)
        self.assertEqual(0, path.stat().st_uid)
        self.assertEqual(0, outside.stat().st_uid)
        outside.unlink()
        rerun = subprocess.run(args, capture_output=True, text=True, timeout=15)
        self.assertEqual(0, rerun.returncode, rerun.stdout + rerun.stderr)
        self.assertEqual(1000, path.stat().st_uid)

    def test_multiple_tracked_leaves_share_normal_and_protected_parents(self):
        self.repo_fixture()
        names = ["src/nested/one", "src/nested/two", "data/secrets/one", "data/secrets/two"]
        for name in names:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"synthetic tracked")
        for path in [self.repo / "data", self.repo / "data/secrets"]:
            os.chown(path, 0, 1000)
            path.chmod(0o700)
        result = self.tracked_repair(names)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(all((self.repo / name).stat().st_uid == 1000 for name in names))
        self.assertEqual(1000, (self.repo / "src/nested").stat().st_uid)
        for path in [self.repo / "data", self.repo / "data/secrets"]:
            self.assertEqual(0, path.stat().st_uid)
            self.assertEqual(0o770, path.stat().st_mode & 0o777)
        self.assertTrue((self.scratch / "traversal-state").is_file())

    def test_shared_later_leaf_prevents_protected_parent_mode_grants(self):
        self.repo_fixture()
        first = self.repo / "data/secrets/safe"
        first.parent.mkdir(parents=True)
        first.write_bytes(b"safe")
        for path in [self.repo / "data", first.parent]:
            os.chown(path, 0, 1000)
            path.chmod(0o700)
        shared = self.repo / "z-shared"
        shared.write_bytes(b"shared")
        os.link(shared, self.scratch / "outside-alias")
        before = self.ownership_witness()
        result = self.tracked_repair(["data/secrets/safe", "z-shared"])
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(before, self.ownership_witness())
        self.assertFalse((self.scratch / "traversal-state").exists())

    def test_thousands_of_entries_with_low_fd_limit(self):
        self.repo_fixture()
        metadata = self.repo / ".git/many"
        tracked = self.repo / "src"
        metadata.mkdir()
        tracked.mkdir()
        names = []
        for number in range(1100):
            (metadata / str(number)).write_bytes(b"metadata")
            name = "src/" + str(number)
            (self.repo / name).write_bytes(b"tracked")
            names.append(name)
        repaired = self.repair(fd_limit=64)
        self.assertEqual(0, repaired.returncode, repaired.stderr)
        result = self.tracked_repair(names, fd_limit=64)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertTrue(all(path.stat().st_uid == 1000 for path in metadata.iterdir()))
        self.assertTrue(all(path.stat().st_uid == 1000 for path in tracked.iterdir()))

    def test_fifo_refuses_without_blocking_or_earlier_write(self):
        self.repo_fixture()
        os.chown(self.repo / ".git/index", 0, 0)
        fifo = self.repo / ".git/FETCH_HEAD"
        os.mkfifo(fifo)
        before = self.ownership_witness()
        result = self.repair()
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(before, self.ownership_witness())
        fifo.unlink()
        tracked_fifo = self.repo / "fifo"
        os.mkfifo(tracked_fifo)
        before = self.ownership_witness()
        result = self.tracked_repair(["README", "fifo"])
        self.assertNotEqual(0, result.returncode)
        self.assertEqual(before, self.ownership_witness())



if __name__ == "__main__":
    assert os.geteuid() == 0
    unittest.main(verbosity=2)
