#!/usr/bin/env python3
"""Narrow host preflight: prove the local daemon before adding socket owner-write.

No path override, config edits, ownership changes, service commands or persistence.
O_PATH pins the socket inode; chmod through its procfd never follows a replacement
pathname. Unsupported kernels/platforms or uncertain evidence refuse the change.
"""

import argparse
from dataclasses import dataclass, replace
import json
import os
import select
import socket
import stat
import struct
import sys
import time
import signal
import subprocess

SOCKET = "/run/asterisk/asterisk.ctl"
EXECUTABLES = ("/usr/sbin/asterisk", "/usr/local/sbin/asterisk")
GUIDANCE = "On the local PBX host, run sudo ./preflight.sh --apply-fixes. AVA must verify the running nonroot Asterisk owner and fixed control socket first. For remote/containerized or custom layouts, use the guided PBX setup; AVA never changes ownership, group/world access, PBX configuration or services."


class Unverified(Exception):
    pass


@dataclass(frozen=True)
class Evidence:
    socket_device: int
    socket_inode: int
    uid: int
    gid: int
    mode: int
    pid: int
    start: str
    executable_device: int
    executable_inode: int


def assess(system, *, apply=False):
    changed = False

    def result(status):
        return {"status": status, "guidance": GUIDANCE}

    try:
        before = system.evidence()
        if before.uid <= 0 or before.gid <= 0 or before.pid <= 0:
            return result("unverified")
        if before.mode & stat.S_IWUSR:
            return result(
                "ready"
                if system.owner_access(before) and system.evidence() == before
                else "unverified"
            )
        if not apply:
            return result("needs_owner_write")
        if not system.is_privileged():
            return result("needs_privilege")
        if system.evidence() != before:
            return result("changed")
        system.owner_write(before)
        changed = True
        expected = replace(before, mode=before.mode | stat.S_IWUSR)
        if (
            system.evidence() == expected
            and system.owner_access(expected)
            and system.evidence() == expected
        ):
            return result("corrected")
        return result("changed_unverified")
    except (
        OSError,
        ValueError,
        IndexError,
        Unverified,
        NotImplementedError,
        subprocess.SubprocessError,
    ):
        return result("changed_unverified" if changed else "unverified")


def _open_chain(path, flags):
    """Open beneath / using bound directory descriptors, refusing all symlinks."""
    parts = path.split("/")[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise Unverified()
    dirs = []
    try:
        fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
        dirs.append(fd)
        for part in parts[:-1]:
            fd = os.open(
                part,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=fd,
            )
            dirs.append(fd)
        leaf = os.open(parts[-1], flags | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=fd)
        return leaf, dirs
    except BaseException:
        for fd in reversed(dirs):
            os.close(fd)
        raise


def _trusted_directories(dirs, uid):
    for fd in dirs:
        info = os.fstat(fd)
        if info.st_uid not in (0, uid) or info.st_mode & 0o022:
            raise Unverified()


def _host():
    """Require a positive bounded non-container check, not absent marker files."""
    fd, parents = _open_chain(
        "/usr/bin/systemd-detect-virt", os.O_RDONLY | os.O_NONBLOCK
    )
    try:
        _trusted_directories(parents, 0)
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise Unverified()
        command = "/proc/self/fd/" + str(fd)
        result = subprocess.run(
            [command, "--container"],
            pass_fds=(fd,),
            capture_output=True,
            timeout=2,
            check=False,
            env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"},
        )
        if (
            result.returncode != 1
            or result.stdout.strip() != b"none"
            or result.stderr.strip()
        ):
            raise Unverified()
    finally:
        os.close(fd)
        for parent in parents:
            os.close(parent)


class LocalSystem:
    def __init__(self):
        self.fd = None
        self.dirs = []
        self.pidfd = None
        self.pid = None

    def close(self):
        for fd in [self.fd, self.pidfd] + self.dirs:
            if fd is not None:
                os.close(fd)
        self.fd = None
        self.pidfd = None
        self.dirs = []

    def is_privileged(self):
        return os.geteuid() == 0

    def evidence(self):
        if (
            sys.platform != "linux"
            or not hasattr(os, "O_PATH")
            or not hasattr(os, "pidfd_open")
        ):
            raise Unverified()
        if os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv"):
            raise Unverified()
        # Rootless/container hosts can lack marker files. Reject known cgroup markers.
        with open("/proc/1/cgroup") as stream:
            if any(
                word in stream.read(65536)
                for word in ("docker", "kubepods", "libpod", "lxc")
            ):
                raise Unverified()
        pathfd, dirs = _open_chain(SOCKET, os.O_PATH)
        try:
            info = os.fstat(pathfd)
            if not stat.S_ISSOCK(info.st_mode) or info.st_uid <= 0 or info.st_gid <= 0:
                raise Unverified()
            _trusted_directories(dirs, info.st_uid)
            if self.fd is None:
                self.fd = pathfd
                self.dirs = dirs
                pathfd = None
                dirs = []
            elif (info.st_dev, info.st_ino) != (
                os.fstat(self.fd).st_dev,
                os.fstat(self.fd).st_ino,
            ):
                raise Unverified()
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(1.0)
                # No Asterisk command is sent. Root can establish the peer even
                # when the daemon owner's write bit is absent.
                client.connect("/proc/self/fd/" + str(self.fd))
                pid, uid, gid = struct.unpack(
                    "3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )
            if pid <= 0 or uid != info.st_uid or gid != info.st_gid:
                raise Unverified()
            if self.pidfd is None:
                self.pidfd = os.pidfd_open(pid)
                self.pid = pid
            if pid != self.pid or select.select([self.pidfd], [], [], 0)[0]:
                raise Unverified()
            for namespace in ("mnt", "net", "pid"):
                if os.readlink("/proc/self/ns/" + namespace) != os.readlink(
                    "/proc/" + str(pid) + "/ns/" + namespace
                ):
                    raise Unverified()
            proc = "/proc/" + str(pid)
            with open(proc + "/status") as stream:
                status = stream.read(65536)
            ids = {
                line.split(":", 1)[0]: line.split(":", 1)[1].split()
                for line in status.splitlines()
                if line.startswith(("Uid:", "Gid:"))
            }
            if ids.get("Uid") != [str(uid)] * 4 or ids.get("Gid") != [str(gid)] * 4:
                raise Unverified()
            exe = os.readlink(proc + "/exe")
            if exe not in EXECUTABLES:
                raise Unverified()
            executable, parents = _open_chain(exe, os.O_RDONLY | os.O_NONBLOCK)
            try:
                _trusted_directories(parents, 0)
                trusted = os.fstat(executable)
                running = os.stat(proc + "/exe")
                if (
                    not stat.S_ISREG(trusted.st_mode)
                    or trusted.st_uid != 0
                    or trusted.st_mode & 0o022
                ):
                    raise Unverified()
                if (trusted.st_dev, trusted.st_ino) != (running.st_dev, running.st_ino):
                    raise Unverified()
            finally:
                os.close(executable)
                for fd in parents:
                    os.close(fd)
            with open(proc + "/stat") as stream:
                # comm may contain spaces/parentheses; field22 follows last ')'.
                start = stream.read(65536).rsplit(")", 1)[1].split()[19]
            final = os.stat(SOCKET, follow_symlinks=False)
            if (
                final.st_dev,
                final.st_ino,
                final.st_uid,
                final.st_gid,
                final.st_mode,
            ) != (info.st_dev, info.st_ino, info.st_uid, info.st_gid, info.st_mode):
                raise Unverified()
            if select.select([self.pidfd], [], [], 0)[0]:
                raise Unverified()
            return Evidence(
                info.st_dev,
                info.st_ino,
                uid,
                gid,
                stat.S_IMODE(info.st_mode),
                pid,
                start,
                trusted.st_dev,
                trusted.st_ino,
            )
        finally:
            if pathfd is not None:
                os.close(pathfd)
            for fd in dirs:
                os.close(fd)

    def owner_access(self, evidence):
        """Bounded connection as the measured owner; no command or shell."""

        def connect():
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(1.0)
                client.connect(SOCKET)
                peer = struct.unpack(
                    "3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )
                if peer != (evidence.pid, evidence.uid, evidence.gid):
                    raise Unverified()

        if os.geteuid() == evidence.uid and os.getegid() == evidence.gid:
            connect()
            return True
        if not self.is_privileged():
            return False
        pid = os.fork()
        if pid == 0:
            try:
                os.setgroups([])
                os.setgid(evidence.gid)
                os.setuid(evidence.uid)
                connect()
            except BaseException:
                os._exit(1)
            os._exit(0)
        deadline = time.monotonic() + 2.0
        reaped = False
        try:
            while time.monotonic() < deadline:
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    reaped = True
                    return os.WIFEXITED(status) and os.WEXITSTATUS(status) == 0
                time.sleep(0.01)
            return False
        finally:
            if not reaped:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    os.waitpid(pid, 0)
                except ChildProcessError:
                    pass

    def owner_write(self, evidence):
        if not self.is_privileged() or self.fd is None:
            raise Unverified()
        _host()
        if self.evidence() != evidence:
            raise Unverified()
        # O_PATH descriptors cannot be fchmod'ed. procfd resolves the already
        # pinned inode, not a newly substituted socket at the public pathname.
        os.chmod("/proc/self/fd/" + str(self.fd), evidence.mode | stat.S_IWUSR)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply-fixes", action="store_true")
    args = parser.parse_args()
    system = LocalSystem()
    try:
        result = assess(system, apply=args.apply_fixes)
    finally:
        system.close()
    print(json.dumps(result))
    return 0 if result["status"] in ("ready", "corrected") else 1


if __name__ == "__main__":
    raise SystemExit(main())
