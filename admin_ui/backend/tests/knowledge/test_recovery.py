"""A displaced editor's bytes remain discoverable and can be acknowledged independently."""
from dataclasses import asdict
import hashlib
import os
import pytest

from services import knowledge_recovery as recovery
from services import knowledge_writes as writes
from services.revisions import Actor
from src.knowledge import vault

ACTOR = Actor("operator","user","fixture")


@pytest.fixture
def site(tmp_path,monkeypatch):
    data=tmp_path/"data"
    data.mkdir()
    private=tmp_path/"private"
    private.mkdir(mode=0o700)
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(private))
    monkeypatch.setattr(writes,"_layout",lambda:vault.layout(data_dir=data))
    writes.ensure_layout()
    return vault.layout(data_dir=data)


def race(layout, path, monkeypatch):
    target=layout.vault/path
    previous=writes._read_note(path)
    native=writes._rename_at
    def two_publishes(srcfd, old, dstfd, new, **options):
        if new == target.name and options.get("exchange"):
            monkeypatch.setattr(writes,"_rename_at",native)
            first=target.with_name("first-outside")
            first.write_text("first outside edit")
            first.replace(target)
            native(srcfd,old,dstfd,new,**options)
            second=target.with_name("second-outside")
            second.write_text("second outside edit")
            second.replace(target)
        else:
            native(srcfd,old,dstfd,new,**options)
    monkeypatch.setattr(writes,"_rename_at",two_publishes)
    with pytest.raises(writes.ChangedOnDisk) as error:
        writes.save_note(path, "admin draft", expected_sha256=previous.sha256,actor=ACTOR)
    assert error.value.current_text==target.read_text()=="second outside edit"
    return error.value


def test_two_outside_writes_report_recovered_copy_on_exact_note_and_keep_latest(site,monkeypatch):
    writes.create_folder("Desk",actor=ACTOR)
    writes.create_note("Desk/Hours.md","initial",actor=ACTOR)
    writes.create_note("Hours.md","other note",actor=ACTOR)
    conflict=race(site,"Desk/Hours.md",monkeypatch)
    copies=recovery.list_copies("Desk/Hours.md")
    assert len(copies)==1 and conflict.recovered_copies==copies
    record=copies[0]
    assert record.path=="Desk/Hours.md" and "first outside edit" not in str(asdict(record))
    assert recovery.list_copies("Hours.md")==[]
    assert recovery.inspect_copy("Desk/Hours.md",record.id).text=="first outside edit"
    assert record.sha256==hashlib.sha256(b"first outside edit").hexdigest()
    with pytest.raises(FileNotFoundError):
        recovery.acknowledge_copy("Hours.md",record.id,expected_sha256=record.sha256)
    with pytest.raises(ValueError):
        recovery.acknowledge_copy("Desk/Hours.md",record.id,expected_sha256="0"*64)
    assert recovery.inspect_copy("Desk/Hours.md",record.id).text=="first outside edit"
    recovery.acknowledge_copy("Desk/Hours.md",record.id,expected_sha256=record.sha256)
    assert recovery.list_copies("Desk/Hours.md")==[] and (site.vault/"Desk/Hours.md").read_text()=="second outside edit"
    assert (site.vault/"Hours.md").read_text()=="other note"


def test_ack_during_another_edit_preserves_new_copy_and_refuses(site,monkeypatch):
    writes.create_note("Hours.md","initial",actor=ACTOR)
    race(site,"Hours.md",monkeypatch)
    record,=recovery.list_copies("Hours.md")
    native=writes._rename_at
    def edit_copy_at_ack(srcfd,old,dstfd,new,**kw):
        monkeypatch.setattr(writes,"_rename_at",native)
        with open(old,"wb",opener=lambda path, flags:os.open(path,flags,dir_fd=srcfd)) as f:
            f.write(b"newer recovery contents")
        native(srcfd,old,dstfd,new,**kw)
    monkeypatch.setattr(writes,"_rename_at",edit_copy_at_ack)
    with pytest.raises(ValueError):
        recovery.acknowledge_copy("Hours.md",record.id,expected_sha256=record.sha256)
    assert recovery.inspect_copy("Hours.md",record.id).text=="newer recovery contents"
    assert (site.vault/"Hours.md").read_text()=="second outside edit"


def test_no_recovered_copy_after_normal_edit_or_single_outside_edit(site,monkeypatch):
    before=writes.create_note("Hours.md","initial",actor=ACTOR)
    changed=writes.save_note("Hours.md","admin",expected_sha256=before.sha256,actor=ACTOR)
    assert recovery.list_copies("Hours.md")==[]
    native=writes._rename_at
    def first_outside(srcfd,old,dstfd,new,**kw):
        if new=="Hours.md" and kw.get("exchange"):
            monkeypatch.setattr(writes,"_rename_at",native)
            (site.vault/"Hours.md").write_text("one outside edit")
        native(srcfd,old,dstfd,new,**kw)
    monkeypatch.setattr(writes,"_rename_at",first_outside)
    with pytest.raises(writes.ChangedOnDisk):
        writes.save_note("Hours.md","draft",expected_sha256=changed.sha256,actor=ACTOR)
    assert recovery.list_copies("Hours.md")==[]
    assert (site.vault/"Hours.md").read_text()=="one outside edit"
    for ident in ("../Hours.md",".ava-arbitrary","e"*33):
        with pytest.raises(ValueError):
            recovery.inspect_copy("Hours.md",ident)


def test_distinct_outside_publication_matching_the_draft_bytes_is_not_unlinked(site,monkeypatch):
    created=writes.create_note("Hours.md","original",actor=ACTOR)
    target=site.vault/"Hours.md"
    native=writes._rename_at
    def edits(srcfd,old,dstfd,new,**opts):
        if new=="Hours.md" and opts.get("exchange"):
            monkeypatch.setattr(writes,"_rename_at",native)
            target.write_text("first outside edit")
            native(srcfd,old,dstfd,new,**opts)
            same=target.with_name("outside-publish")
            same.write_text("draft bytes")
            same.replace(target)
            return
        native(srcfd,old,dstfd,new,**opts)
    monkeypatch.setattr(writes,"_rename_at",edits)
    with pytest.raises(writes.ChangedOnDisk):
        writes.save_note("Hours.md","draft bytes",expected_sha256=created.sha256,actor=ACTOR)
    assert target.read_text()=="draft bytes"
    copy,=recovery.list_copies("Hours.md")
    assert recovery.inspect_copy("Hours.md",copy.id).text=="first outside edit"


def test_untrusted_recovery_link_is_reported_without_opening_or_removing_target(site,tmp_path):
    writes.create_note("Hours.md","original",actor=ACTOR)
    outside=tmp_path/"outside.txt"
    outside.write_text("private outside data")
    name,ident=recovery.staging_name("Hours.md")
    (site.vault/name).symlink_to(outside)
    record,=recovery.list_copies("Hours.md")
    assert not record.readable and record.sha256 is None
    with pytest.raises(ValueError):
        recovery.inspect_copy("Hours.md",ident)
    with pytest.raises(ValueError):
        recovery.acknowledge_copy("Hours.md",ident,expected_sha256="0"*64)
    assert (site.vault/name).is_symlink() and outside.read_text()=="private outside data"
