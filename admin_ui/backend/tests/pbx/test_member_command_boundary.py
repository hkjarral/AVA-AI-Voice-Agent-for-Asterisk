"""Actual ctl frame builder, synthetic transport only."""

import stat
from types import SimpleNamespace
import pytest
from pbx_helper import ctl


@pytest.fixture
def wire(monkeypatch):
    sent = []

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def settimeout(self, value):
            assert value > 0

        def connect(self, path):
            assert path == ctl.SOCKET_PATH

        def sendall(self, frame):
            sent.append(frame)

        def recv(self, size):
            return chunks.pop(0)

    chunks = [b"fixture/123/20.20.1\n", b"bounded result\n", b""]
    monkeypatch.setattr(ctl.socket, "socket", lambda *args: Socket())
    monkeypatch.setattr(
        ctl,
        "lstat",
        lambda _: SimpleNamespace(
            st_mode=stat.S_IFSOCK | 0o755, st_uid=991, st_gid=990
        ),
    )
    monkeypatch.setattr(ctl, "geteuid", lambda: 991)
    monkeypatch.setattr(ctl, "getegid", lambda: 990)
    return sent


@pytest.mark.parametrize(
    "command,arg,expected",
    [
        (
            ctl.Command.MEMBER_HANGUP,
            "1732500000.17",
            "channel request hangup 1732500000.17",
        ),
        (
            ctl.Command.MEMBER_PAUSE,
            {"queue": "support", "member": "PJSIP/100"},
            "queue pause member PJSIP/100 queue support",
        ),
        (
            ctl.Command.MEMBER_UNPAUSE,
            {"queue": "support", "member": "Local/100@from-queue/n"},
            "queue unpause member Local/100@from-queue/n queue support",
        ),
    ],
)
def test_literal_single_target_frames(wire, command, arg, expected):
    ctl.run(command, arg, timeout_s=3)
    assert wire == [("cli quit after " + expected).encode() + b"\0"]


@pytest.mark.parametrize(
    "command,arg",
    [
        (ctl.Command.MEMBER_HANGUP, "all"),
        (ctl.Command.MEMBER_HANGUP, "/PJSIP.*/"),
        (ctl.Command.MEMBER_HANGUP, "1732500000.17\ncore stop now"),
        (ctl.Command.MEMBER_PAUSE, {"member": "PJSIP/100"}),
        (
            ctl.Command.MEMBER_PAUSE,
            {"queue": "support queue other", "member": "PJSIP/100"},
        ),
        (ctl.Command.MEMBER_PAUSE, {"queue": "support", "member": "PJSIP/*"}),
        (
            ctl.Command.MEMBER_PAUSE,
            {"queue": "support", "member": "PJSIP/100", "reason": "unreviewed"},
        ),
    ],
)
def test_injection_and_all_queue_variants_never_open_transport(wire, command, arg):
    with pytest.raises(ValueError):
        ctl.run(command, arg)
    assert wire == []


def test_named_queue_is_distinct_from_argument_free_queue_listing(wire):
    assert ctl.Command.MEMBER_QUEUE_SHOW is not ctl.Command.QUEUES
    assert ctl.Command.MEMBER_QUEUE_SHOW.value == "queue show {queue}"
    with pytest.raises(ValueError):
        ctl.run(ctl.Command.QUEUES, "support")
    assert wire == []
    ctl.run(ctl.Command.MEMBER_QUEUE_SHOW, "support", timeout_s=3)
    assert wire == [b"cli quit after queue show support\0"]
