"""Synthetic proc/socket ownership evidence; no daemon or host services are changed."""
import os
import stat
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest
from scripts.upgrade_recovery import backup, common, restore


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    proc=tmp_path/'proc';(proc/'net').mkdir(parents=True)
    run=tmp_path/'run';run.mkdir();selected=run/'docker.sock';selected.touch()
    (tmp_path/'var').mkdir();(tmp_path/'var/run').symlink_to(run, target_is_directory=True)
    def process(pid, name, inode=None):
        folder=proc/str(pid);folder.mkdir(exist_ok=True);(folder/'comm').write_text(name+'\n')
        (folder/'fd').mkdir(exist_ok=True)
        if inode is not None:(folder/'fd/3').symlink_to('socket:['+str(inode)+']')
    process(1,'systemd');process(42,'dockerd',4242)
    table=proc/'net/unix'
    header='Num       RefCount Protocol Flags    Type St Inode Path\n'
    row='0000000000000000: 00000002 00000000 00010000 0001 01 4242 '+str(selected)+'\n'
    table.write_text(header+row)
    monkeypatch.setattr(backup,'_PROC_ROOT',proc,raising=False)
    return SimpleNamespace(proc=proc,selected=selected,alias=tmp_path/'var/run/docker.sock',table=table,header=header,row=row,process=process)


def test_direct_dockerd_peer_does_not_need_socket_activation_evidence(evidence):
    evidence.table.unlink()
    assert backup._dockerd_peer_pid(evidence.selected,42,1000)==42


@pytest.mark.parametrize('alias',[False,True])
def test_pid1_systemd_requires_exact_listener_inode_held_by_dockerd(evidence,alias):
    assert evidence.selected.stat().st_ino!=4242  # Filesystem inode is NOT the socket:[inode].
    assert backup._dockerd_peer_pid(evidence.alias if alias else evidence.selected,1,0)==42


@pytest.mark.parametrize('problem',['missing_listener','malformed_table','ambiguous_listener','nonlistener','missing_holder','multiple_holders','foreign_peer','user_systemd','nonroot_pid1','malformed_inode','malformed_holder'])
def test_unproven_or_ambiguous_socket_ownership_is_refused(evidence,problem):
    pid,uid=1,0
    if problem=='missing_listener':evidence.table.write_text(evidence.header)
    elif problem=='malformed_table':evidence.table.write_text(evidence.header+'bad row\n')
    elif problem=='ambiguous_listener':evidence.table.write_text(evidence.header+evidence.row+evidence.row)
    elif problem=='nonlistener':evidence.table.write_text((evidence.header+evidence.row).replace('00010000','00000000'))
    elif problem=='missing_holder':(evidence.proc/'42/fd/3').unlink()
    elif problem=='multiple_holders':evidence.process(43,'dockerd',4242)
    elif problem=='foreign_peer':evidence.process(7,'proxy');pid=7
    elif problem=='user_systemd':evidence.process(7,'systemd');pid=7
    elif problem=='nonroot_pid1':uid=1000
    elif problem=='malformed_inode':evidence.table.write_text((evidence.header+evidence.row).replace(' 4242 ', ' invalid '))
    else:(evidence.proc/'42/comm').write_text('dockerd'+'x'*65)
    with pytest.raises(common.Refused):backup._dockerd_peer_pid(evidence.selected,pid,uid)


def test_holder_fd_change_during_proof_is_refused(evidence,monkeypatch):
    real=os.readlink;reads=[]
    def readlink(path,*args,**kwargs):
        if Path(path)==evidence.proc/'42/fd/3':
            reads.append(path)
            if len(reads)>1:return 'socket:[9999]'
        return real(path,*args,**kwargs)
    monkeypatch.setattr(backup.os,'readlink',readlink)
    with pytest.raises(common.Refused):backup._dockerd_peer_pid(evidence.selected,1,0)


def test_unreadable_dockerd_holder_is_refused(evidence,monkeypatch):
    real=os.scandir
    def scandir(path):
        if Path(path)==evidence.proc/'42/fd':raise PermissionError('synthetic denied')
        return real(path)
    monkeypatch.setattr(backup.os,'scandir',scandir)
    with pytest.raises(common.Refused):backup._dockerd_peer_pid(evidence.selected,1,0)


@pytest.mark.parametrize('caller',['backup','restore'])
@pytest.mark.parametrize('peer_pid',[1,42])
def test_actual_callers_use_proven_dockerd_pid(evidence,monkeypatch,caller,peer_pid):
    real_stat=os.stat
    def path_stat(path,*args,**kwargs):
        value=real_stat(path,*args,**kwargs)
        if Path(path) in (evidence.selected,evidence.alias):
            fields=list(value);fields[0]=stat.S_IFSOCK|0o660
            return os.stat_result(fields)
        return value
    monkeypatch.setattr(backup.os,'stat',path_stat)
    class Peer:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def connect(self,path):assert Path(path)==evidence.alias
        def settimeout(self,value):assert value==3
        def getsockopt(self,*args):return struct.pack('3i',peer_pid,0,0)
    monkeypatch.setattr(backup.socket,'socket',lambda *args:Peer())
    monkeypatch.setattr(backup.socket,'SO_PEERCRED',17,raising=False)
    monkeypatch.setattr(backup.sys,'platform','linux')
    host='unix://'+str(evidence.alias)
    if caller=='backup':
        monkeypatch.setenv('DOCKER_HOST',host);monkeypatch.delenv('DOCKER_CONTEXT',raising=False)
        runtime=backup.Runtime();monkeypatch.setattr(runtime,'docker_json',lambda *args:{'ID':'synthetic-daemon','OSType':'linux'})
        assert runtime.local_daemon()==(host,'synthetic-daemon')
        assert runtime._daemon_pid==42
    else:
        runtime=restore.Runtime.__new__(restore.Runtime);runtime.host=host
        runtime.assert_platform()
        assert runtime._daemon_pid==42
