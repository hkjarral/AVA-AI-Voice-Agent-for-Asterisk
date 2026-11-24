"""Byte-preserving managed blocks. All file targets belong to pytest's private directory."""
import hashlib
import os
import stat

import pytest

from pbx_helper.blocks import BlockError, apply_block, find_block, remove_block, write_target

BEGIN = b'; BEGIN AVA (managed by AVA; edit in AVA, not here)'
END = b'; END AVA'
BODY = b'; synthetic managed line\n'
EDITED_BODY = b'; revised managed line\n'


def digest(data):
    return hashlib.sha256(data).hexdigest()


@pytest.mark.parametrize('original', [
    b'', b'; operator', b'; operator\n', b'; operator\n\n',
    b'; legacy\xff', b'; first\r\n; second', b'; first\r\n; second\r\n',
])
def test_append_and_remove_exact_operator_bytes(original):
    assert find_block(original).kind == 'absent'
    result = apply_block(original, BODY)
    assert result.startswith(original)
    assert BEGIN in result.splitlines() and END in result.splitlines()
    state = find_block(result)
    assert state.kind == 'present'
    assert state.body_sha256 == digest(state.body)
    assert apply_block(result, BODY) == result
    if b'\r\n' in original:
        assert b'\n' not in result.replace(b'\r\n', b'')
    assert remove_block(result) == original


@pytest.mark.parametrize('damaged', [
    BEGIN + b'\n' + BODY,
    END + b'\n' + BEGIN + b'\n',
    (BEGIN + b'\n' + BODY + END + b'\n') * 2,
    BEGIN + b'\n' + BEGIN + b'\n' + END + b'\n',
    END + b'\n',
])
def test_ambiguous_markers_stop_both_rewrites(damaged):
    state = find_block(damaged)
    assert state.kind == 'damaged' and state.detail
    for transform, args in ((apply_block, (damaged, BODY)), (remove_block, (damaged,))):
        with pytest.raises(BlockError):
            transform(*args)


def test_replace_only_the_managed_body_and_surgically_remove_before_a_later_edit():
    prefix = b'; unrelated line\xff\n'
    suffix = b'; subsequently added operator comment\n[operator-tail]\n'
    first = prefix + BEGIN + b'\n' + BODY + END + b'\n' + suffix
    updated = apply_block(first, EDITED_BODY)
    assert updated == first.replace(BODY, EDITED_BODY)
    assert find_block(updated).body == EDITED_BODY
    assert remove_block(updated) == prefix + suffix


def test_manual_body_edit_changes_fingerprint_without_destroying_content():
    original = apply_block(b'; operator\n', BODY)
    changed = original.replace(BODY, EDITED_BODY)
    assert find_block(changed).body_sha256 != find_block(original).body_sha256


def test_matching_preimage_replaces_atomically_and_preserves_metadata(tmp_path):
    target = tmp_path / 'extensions_custom.conf'
    target.write_bytes(b'; original\n')
    target.chmod(0o640)
    before = target.stat()
    with target.open('rb') as previous_inode:
        write_target(target, digest(b'; original\n'), b'; replacement\n', stage_name='.ava-' + 'a'*32 + '-dialplan.tmp', kind='dialplan')
        assert previous_inode.read() == b'; original\n'
    after = target.stat()
    assert target.read_bytes() == b'; replacement\n'
    assert (after.st_uid, after.st_gid, stat.S_IMODE(after.st_mode)) == (before.st_uid, before.st_gid, 0o640)
    assert set(os.listdir(tmp_path)) == {target.name}


def test_stale_preimage_preserves_operator_bytes_and_inode(tmp_path):
    target = tmp_path / 'extensions_custom.conf'
    target.write_bytes(b'; newer operator edit\n')
    inode = target.stat().st_ino
    with pytest.raises(BlockError, match='stale'):
        write_target(target, digest(b'; old content\n'), b'; unwanted replacement\n', stage_name='.ava-' + 'a'*32 + '-dialplan.tmp', kind='dialplan')
    assert target.read_bytes() == b'; newer operator edit\n' and target.stat().st_ino == inode


def test_out_of_directory_symlink_writes_nothing(tmp_path):
    config = tmp_path / 'config'
    config.mkdir()
    outside = tmp_path / 'operator-owned-file'
    outside.write_bytes(b'; keep\n')
    link = config / 'extensions_custom.conf'
    link.symlink_to(outside)
    with pytest.raises(BlockError):
        write_target(link, digest(outside.read_bytes()), b'; unexpected\n', stage_name='.ava-' + 'a'*32 + '-dialplan.tmp', kind='dialplan')
    assert link.is_symlink() and outside.read_bytes() == b'; keep\n'


PROVENANCE = b'; AVA: this file had no final newline'


@pytest.mark.parametrize('newline', [b'\n', b'\r\n'])
@pytest.mark.parametrize('unterminated', [False, True])
def test_provenance_is_private_to_block_and_later_directive_remains_a_line(newline, unterminated):
    original = b'; head' + newline + b'; tail' + (b'' if unterminated else newline)
    written = apply_block(original, BODY)
    assert (BEGIN + newline + PROVENANCE + newline in written) is unterminated
    assert find_block(written).body == BODY
    assert find_block(written).body_sha256 == digest(BODY)
    assert remove_block(written) == original
    suffix = b'[later-section]' + newline + b'; operator text'
    assert remove_block(written + suffix) == original.rstrip(b'\r\n') + newline + suffix


def test_lost_provenance_leaves_one_line_break():
    written = apply_block(b'; original', BODY)
    assert remove_block(written.replace(PROVENANCE, b'; operator changed annotation')) == b'; original\n'


@pytest.mark.parametrize('body', [BEGIN + b'\n', END + b'\n', PROVENANCE + b'\n'])
def test_reject_ambiguous_marker_bytes_in_body(body):
    with pytest.raises(BlockError):
        apply_block(b'; safe\n', body)


def test_fails_closed_on_change_during_staging(tmp_path, monkeypatch):
    target = tmp_path / 'extensions_custom.conf'
    target.write_bytes(b'; old\n')
    real_fsync = os.fsync
    def edit_on_stage_sync(fd):
        real_fsync(fd)
        if stat.S_ISREG(os.fstat(fd).st_mode):
            target.write_bytes(b'; newer operator edit\n')
    monkeypatch.setattr(os, 'fsync', edit_on_stage_sync)
    with pytest.raises(BlockError, match='stale'):
        write_target(target, digest(b'; old\n'), b'; replacement\n', stage_name='.ava-' + 'a'*32 + '-dialplan.tmp', kind='dialplan')
    assert target.read_bytes() == b'; newer operator edit\n'
    assert set(os.listdir(tmp_path)) == {target.name}


def test_confined_target_symlink_is_refused(tmp_path):
    real = tmp_path / 'actual.conf'
    real.write_bytes(b'old')
    target = tmp_path / 'extensions_custom.conf'
    target.symlink_to(real.name)
    with pytest.raises(BlockError, match='unsafe_target'):
        write_target(target, digest(b'old'), b'new', stage_name='.ava-' + 'a'*32 + '-dialplan.tmp', kind='dialplan')
    assert target.is_symlink() and real.read_bytes() == b'old'
