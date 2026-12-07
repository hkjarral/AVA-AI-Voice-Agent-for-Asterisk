"""Exercise reviewed fixed operations through the packaged helper and real Asterisk."""

import time
from uuid import uuid4

import pytest

from runner import fixture


def local_channels(command):
    lines = command("asterisk", "-rx", "core show channels concise").splitlines()
    return {
        line.split("!", 1)[0]: line.rsplit("!", 1)[1]
        for line in lines
        if line.startswith("Local/") and "!" in line
    }


def operate(command, operation, **inputs):
    proof = command.helper(
        {"op": "member_inspect", "operation": operation, "inputs": inputs}
    )["proof"]
    if operation == "hangup":
        # Only this invented Local fixture leg is deliberately confirmed. The
        # signed card test separately proves real operator-word/approval binding.
        assert inputs["channel"].startswith("Local/42@ava-test-")
        proof["risk_ack"] = True
    result = command.helper(
        {"op": "member_execute", "proof": proof, "run_id": uuid4().hex}
    )
    assert result["dispatched"] is True
    # A hangup request may return before the channel actually ends.
    for _ in range(5):
        state = command.helper({"op": "member_observe", "proof": proof})["state"]
        if state:
            return state
        time.sleep(0.1)
    pytest.fail("No positive native evidence for the reviewed operation")


@pytest.mark.slow
def test_reviewed_operations_preserve_an_independent_call():
    with fixture("yes") as command:

        def cli(line):
            return command("asterisk", "-rx", line)

        command(
            "sh",
            "-c",
            'printf "%s" "$1" > /etc/asterisk/queues.conf',
            "fixture",
            "[general]\n[fixture]\nstrategy=ringall\nmember => Local/42@ava-test/n\n",
        )
        command(
            "sh",
            "-c",
            'printf "%s" "$1" >> /etc/asterisk/extensions_custom.conf',
            "fixture",
            "\n[ava-test]\nexten => _4X,1,Answer()\n same => n,Wait(150)\n same => n,Hangup()\n",
        )
        cli("module load app_queue.so")
        cli("module load res_clioriginate.so")
        cli("queue reload all")

        reload_request = {"kind": "dialplan_reload", "endpoint": None}
        proof = command.helper({"op": "curated_inspect", **reload_request})
        assert proof["idle"] is True
        result = command.helper(
            {
                "op": "curated_execute",
                **reload_request,
                "expected": proof,
                "run_id": uuid4().hex,
            }
        )
        assert (result["dispatch"], result["acceptance"], result["postcondition"]) == (
            "sent",
            "unknown",
            "unknown",
        )

        # Only synthetic Local legs inside this network-disabled PBX.
        for extension in ("42", "43"):
            cli(f"channel originate Local/{extension}@ava-test/n application Wait 140")
        for _ in range(25):
            channels = local_channels(command)
            if len(channels) == 4:
                break
            time.sleep(0.1)
        assert len(channels) == 4
        unrelated = {
            name: uid
            for name, uid in channels.items()
            if name.startswith("Local/43@ava-test-")
        }
        assert len(unrelated) == 2
        busy = command.helper(
            {
                "op": "curated_execute",
                **reload_request,
                "expected": proof,
                "run_id": uuid4().hex,
            }
        )
        assert busy["dispatch"] == "refused" and busy["reason"] == "busy"

        for paused, state in ((True, "paused"), (False, "unpaused")):
            assert (
                operate(
                    command,
                    "queue_pause",
                    queue="fixture",
                    member="Local/42@ava-test/n",
                    paused=paused,
                )
                == state
            )
        target = next(
            name
            for name in channels
            if name.startswith("Local/42@ava-test-") and name.endswith(";2")
        )
        assert operate(command, "hangup", channel=target) == "ended"
        remaining = local_channels(command)
        assert channels[target] not in remaining.values()
        assert unrelated.items() <= remaining.items()
