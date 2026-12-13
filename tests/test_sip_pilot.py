"""Offline checks for the isolated call pilot. Never launch Docker or originate from pytest."""

import asyncio
import json
import struct
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from tests.qualification.sip_pilot import caller, prepare


def completed():
    fixture = Path(__file__).parent / "fixtures/call_stage_cases/complete-no-tools.json"
    return dict(
        json.loads(fixture.read_text())["record"],
        context_name="default",
        provider_name="local_hybrid",
        outcome="completed",
        tool_calls="[]",
        conversation_history='[{"role":"user","content":"Blue is the color."}]',
    )


def receipt():
    return dict(control=False, greeting=True, reply=True, stage="hangup", clean=True)


@pytest.mark.parametrize(
    "field,value,stage",
    [
        ("reply", False, "received_reply"),
        ("greeting", False, "received_greeting"),
        ("clean", False, "cleanup"),
        ("error", "TimeoutError", "hangup"),
    ],
)
def test_completed_row_cannot_certify_receipt_or_cleanup(field, value, stage):
    assert caller.grade(receipt(), [completed()]) == "passed"
    assert caller.grade({**receipt(), field: value}, [completed()]) == stage


@pytest.mark.parametrize(
    "field,value,stage",
    [
        ("provider_name", "local", "route"),
        ("context_name", "other", "route"),
        ("tool_calls", "[{}]", "unexpected_action"),
        ("outcome", "abandoned", "outcome"),
        ("conversation_history", '[{"role":"user","content":"Blueberry"}]', "recognized_word"),
        ("diagnostics_snapshot", {}, "reached"),
    ],
)
def test_hybrid_must_match_expected_call_and_turn(field, value, stage):
    assert caller.grade(receipt(), [{**completed(), field: value}]) == stage


def test_history_and_marker_are_checked_separately():
    for rows in ([], [completed(), completed()]):
        assert caller.grade(receipt(), rows) == "history"
    control = dict(control=True, stage="marker", clean=True)
    assert caller.grade(control, []) == "marker"
    assert caller.grade(dict(control, marker=True, stage="hangup"), []) == "passed"
    assert caller.grade(control, [completed()]) == "unexpected_history"


async def test_caller_audio_requires_ordered_pcm_and_rejects_wrong_frame_type():
    def stream(data, kind=16):
        reader = asyncio.StreamReader()
        for i in range(0, len(data), 320):
            reader.feed_data(struct.pack("!BH", kind, 320) + data[i : i + 320])
        reader.feed_eof()
        return reader

    pcm = caller.marker_pcm(8000)
    assert await caller.receive(stream(pcm), {}, "marker")
    assert not await caller.receive(stream(bytes(160000)), {}, "marker")
    with pytest.raises(ValueError):
        await caller.receive(stream(pcm, kind=18), {}, "marker")


def test_sandbox_rejects_real_interfaces(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(prepare.socket, "if_nameindex", lambda: [(1, "lo"), (2, "eth0")])
    with pytest.raises(SystemExit):
        prepare.prepare("websocket")
    assert not list(tmp_path.iterdir())


async def test_failed_cleanup_retains_the_attempt_and_stops(monkeypatch, tmp_path):
    results = []
    monkeypatch.setattr(caller, "receipt", results.append)
    config = tmp_path / "config"
    config.write_text("audio_transport: websocket\nbarge_in: {pipeline_talk_detect_enabled: true}")
    monkeypatch.setattr(caller, "CONFIG", config)
    monkeypatch.setattr(caller, "idle", lambda _: True)
    monkeypatch.setattr(caller, "history", dict)
    monkeypatch.setattr(caller, "exercise", AsyncMock(side_effect=TimeoutError))
    monkeypatch.setattr(caller, "settle", AsyncMock(side_effect=OSError))
    assert not await caller.attempt(True)
    start, end = results
    assert start["starting"] == end["id"]
    assert end["error"] == "TimeoutError" and end["observation_error"] == "OSError"
    assert not end["clean"]


def test_reply_needs_a_word_the_caller_did_not_send():
    assert not caller.matches("bicycle", "Blue is the color of my bicycle.")
    assert caller.matches("bicycle", "Your bicycle is ready for pick up.")
    assert caller.matches("bicycle", "Your bicycle is ready for pickup.")


@pytest.mark.parametrize("failure", ["none", "busy", "models", "startup", "call"])
def test_launcher_bounds_children_and_stops_only_its_own_containers(tmp_path, failure):
    """Exercise the supervisor with no daemon, no root and no host PBX."""
    import os
    import subprocess
    import shutil

    if not shutil.which("bash"):
        pytest.skip("requires bash")
    script = Path(caller.__file__).with_name("run.sh").read_text()
    script = script.replace("9</usr/sbin/asterisk", "9<run.sh").replace("/tmp/ava-sip.", "./ava-sip.")
    (tmp_path / "run.sh").write_text(script)
    (tmp_path / "stt/faster_whisper_cache").mkdir(parents=True)
    (tmp_path / "tts").mkdir()
    (tmp_path / "tts/en_US-lessac-medium.onnx").touch()
    # Inject shell functions before any external calls. Never consult Docker or a real checkout.
    fake = r"""
flock() { return 0; }
realpath() { echo "$PWD"; }
git() { echo "$PILOT_HEAD"; }
docker() {
    echo "$*" >> calls
    shift 2
    case "$1" in
        info) echo mock ;;
        ps) if [[ "$FAIL" == busy ]]; then echo busy; fi ;;
        run)
            if [[ "$*" == *'--network none'* ]]; then echo pbx-id
            elif [[ "$FAIL" == models ]]; then return 1
            else echo models-id
            fi ;;
        exec)
            if [[ "$*" == *"models-id timeout"* && "$FAIL" == startup ]]; then
                echo "model initialization failed" >&2
                return 1
            fi
            if [[ "$*" == *inside.sh* && ( "$FAIL" == call || "$FAIL" == startup ) ]]; then return 1; fi ;;
        stop|logs) return 0 ;;
        *) return 9 ;;
    esac
}
"""
    env = dict(
        os.environ,
        PILOT_HEAD="1" * 40,
        PILOT_DAEMON="mock",
        PILOT_MODELS=str(tmp_path),
        PILOT_ENGINE="sha256:" + "a" * 64,
        PILOT_LOCAL="sha256:" + "b" * 64,
        FAIL=failure,
    )
    run = subprocess.run(["bash", "-c", fake + "\nsource run.sh websocket"], cwd=tmp_path, env=env, timeout=8)
    assert (run.returncode == 0) == (failure == "none")
    calls = (tmp_path / "calls").read_text().splitlines()
    stops = [line.split()[-1] for line in calls if " stop " in line]
    if failure == "busy":
        assert not stops and not any(" run " in line for line in calls)
    else:
        assert stops == (["pbx-id"] if failure == "models" else ["models-id", "pbx-id"])
        runs = [line for line in calls if " run " in line]
        assert "--network none" in runs[0] and "--network container:pbx-id" in runs[1]
        for line in runs:
            assert "--pull never" in line and "--cap-drop ALL" in line and "--read-only" in line
            assert "/var/run/docker.sock:" not in line and "--privileged" not in line

    if failure == "startup":
        assert "model initialization failed" in next(tmp_path.glob("ava-sip.*/local-ai.log")).read_text()


@pytest.mark.parametrize("count", [0, 1, None, False])
def test_session_store_playbacks_override_placeholder_in_health(monkeypatch, count):
    from io import BytesIO

    health = dict(
        status="healthy",
        ari_connected=True,
        audio_transport="audiosocket",
        pipelines={"local_hybrid": {"healthy": True, "tools": []}},
        audiosocket_listening=True,
        audiosocket={"active_connections": 0},
        active_sessions=0,
        active_playbacks=0,
        active_calls=0,
        pending_timers=0,
        asterisk_channels=0,
    )
    stats = dict(active_calls=0, active_playbacks=count, provider_sessions=0)

    def snapshot(url, timeout):
        return BytesIO(
            json.dumps(
                {"http://127.0.0.1:15000/health": health, "http://127.0.0.1:15000/sessions/stats": stats}[url]
            ).encode()
        )

    monkeypatch.setattr(caller.urllib.request, "urlopen", snapshot)
    monkeypatch.setattr(
        caller, "ast", lambda cmd: "Bridge-ID" if cmd.startswith("bridge") else "0 active channels"
    )
    assert caller.idle("audiosocket") is (type(count) is int and count == 0)
    stats.update(active_playbacks=0, provider_sessions=1)
    assert not caller.idle("audiosocket")
