"""Synthetic fixed socket operations; no real PBX or outside effects."""

import pytest
from pbx_helper import member_actions as actions, ctl

CHANNEL = "PJSIP/test-00000001"
UID = "1732500000.17"


def concise(channel=CHANNEL, uid=UID):
    return (
        "!".join(
            (
                channel,
                "from-internal",
                "100",
                "1",
                "Ringing",
                "Dial",
                "",
                "PRIVATE_CALLER",
                "",
                "",
                "3",
                "22320",
                "bridge",
                uid,
            )
        )
        + "\n"
    )


def queue(paused=False, member="PJSIP/100"):
    status = " (paused was 3 secs ago)" if paused else ""
    return f"support has 0 calls (max unlimited) in 'ringall' strategy (0s holdtime, 0s talktime), W:0, C:0, A:0, SL:0.0%, SL2:0.0% within 0s\n   Members:\n      {member} (ringinuse disabled){status} (Not in use) has taken no calls yet (login was 300 secs ago)\n   No Callers\n"


@pytest.fixture
def pbx(monkeypatch):
    state = {
        "channels": concise(),
        "paused": False,
        "instance": "a" * 64,
        "version": "20.20.1",
        "commands": [],
        "hide_after": True,
    }
    monkeypatch.setattr(
        actions,
        "socket_instance",
        lambda rx: {"instance": state["instance"], "version": state["version"]},
    )

    def rx(command, arg=None):
        state["commands"].append((command, arg))
        if command is ctl.Command.MEMBER_CHANNELS:
            return state["channels"]
        if command is ctl.Command.CHANNELS:
            return f"{int(bool(state['channels']))} active channels\n0 active calls\n1 calls processed\n"
        if command is ctl.Command.MEMBER_QUEUE_SHOW:
            return queue(state["paused"])
        if command is ctl.Command.MEMBER_HANGUP:
            if state["hide_after"]:
                state["channels"] = ""
            return "Requested Hangup on channel 'PRIVATE'\n"
        if command in (ctl.Command.MEMBER_PAUSE, ctl.Command.MEMBER_UNPAUSE):
            state["paused"] = command is ctl.Command.MEMBER_PAUSE
            return "acknowledgement must never prove a postcondition"
        raise AssertionError(command)

    return state, rx


def test_hangup_dispatches_bound_uid_not_reusable_name(pbx):
    state, rx = pbx
    proof = actions.inspect("hangup", {"channel": CHANNEL}, rx)
    assert proof["uniqueid"] == UID and "PRIVATE_CALLER" not in str(proof)
    assert actions.execute(proof, rx) == {
        "dispatched": True,
        "verified": True,
        "state": "ended",
    }
    assert [
        arg
        for command, arg in state["commands"]
        if command is ctl.Command.MEMBER_HANGUP
    ] == [UID]


def test_name_reuse_socket_change_and_unreviewed_version_refuse_before_command(pbx):
    state, rx = pbx
    proof = actions.inspect("hangup", {"channel": CHANNEL}, rx)
    for key, value in [
        ("channels", concise(uid="1732500000.18")),
        ("instance", "b" * 64),
        ("version", "22.0.0"),
    ]:
        old = state[key]
        state[key] = value
        with pytest.raises(actions.Refused):
            actions.execute(proof, rx)
        state[key] = old
    assert not any(
        command is ctl.Command.MEMBER_HANGUP for command, _ in state["commands"]
    )


def test_hangup_ack_is_not_completion_and_observe_never_reexecutes(pbx):
    state, rx = pbx
    proof = actions.inspect("hangup", {"channel": CHANNEL}, rx)
    state["hide_after"] = False
    assert actions.execute(proof, rx) == {
        "dispatched": True,
        "verified": False,
        "state": "unknown",
    }
    assert actions.observe(proof, rx) is None
    state["channels"] = ""
    assert actions.observe(proof, rx) == "ended"
    assert (
        sum(command is ctl.Command.MEMBER_HANGUP for command, _ in state["commands"])
        == 1
    )


@pytest.mark.parametrize(
    "uid", ["all", "/PJSIP.*/", "1732500000.17;", "caller-id", "x y"]
)
def test_non_native_uid_cannot_become_hangup_operand(pbx, uid):
    state, rx = pbx
    state["channels"] = concise(uid=uid)
    with pytest.raises(actions.Refused):
        actions.inspect("hangup", {"channel": CHANNEL}, rx)


def test_queue_member_binds_explicit_queue_interface_and_prior_state(pbx):
    state, rx = pbx
    proof = actions.inspect(
        "queue_pause", {"queue": "support", "member": "PJSIP/100", "paused": True}, rx
    )
    assert proof["before"] is False and proof["paused"] is True
    assert actions.execute(proof, rx) == {
        "dispatched": True,
        "verified": True,
        "state": "paused",
    }
    assert [
        arg for cmd, arg in state["commands"] if cmd is ctl.Command.MEMBER_PAUSE
    ] == [{"queue": "support", "member": "PJSIP/100"}]
    with pytest.raises(actions.Refused):
        actions.execute(proof, rx)
    resume = actions.inspect(
        "queue_pause", {"queue": "support", "member": "PJSIP/100", "paused": False}, rx
    )
    assert actions.execute(resume, rx)["state"] == "unpaused"


def test_duplicate_or_incomplete_queue_evidence_is_not_authority():
    member = "      PJSIP/100 (ringinuse disabled) (Not in use) has taken no calls yet (login was 300 secs ago)\n"
    for text in (
        queue().replace("   No Callers", ""),
        queue().replace(member, member + member),
        "No such queue: support\n",
        queue().replace("PJSIP/100", "PJSIP/other"),
    ):
        with pytest.raises(actions.Refused):
            actions.parse_queue(text, "support", "PJSIP/100")


def test_detectable_membership_replacement_login_epoch_refuses(pbx, monkeypatch):
    state, rx = pbx
    clock = [1800000000.0]
    monkeypatch.setattr(actions, "_wall", lambda: clock[0])
    proof = actions.inspect(
        "queue_pause", {"queue": "support", "member": "PJSIP/100", "paused": True}, rx
    )
    clock[0] += 10  # same printed login age now describes a replacement membership
    with pytest.raises(actions.Refused):
        actions.execute(proof, rx)
    assert not any(cmd is ctl.Command.MEMBER_PAUSE for cmd, _ in state["commands"])


def test_post_dispatch_exception_is_unknown_not_safe_refusal(pbx):
    state, rx = pbx
    proof = actions.inspect("hangup", {"channel": CHANNEL}, rx)

    def interrupted(command, arg=None):
        if command is ctl.Command.MEMBER_HANGUP:
            raise TimeoutError("private diagnostic")
        return rx(command, arg)

    assert actions.execute(proof, interrupted) == {
        "dispatched": True,
        "verified": False,
        "state": "unknown",
    }


def test_ansi_member_status_and_named_interface_are_parsed_without_returning_name(
    monkeypatch,
):
    text = (
        queue(True)
        .replace("PJSIP/100", "PRIVATE NAME (PJSIP/100 from hint:100@ext-local)")
        .replace("(paused was", "\x1b[33m(paused was")
        .replace("3 secs ago)", "3 secs ago)\x1b[0m")
    )
    parsed = actions.parse_queue(text, "support", "PJSIP/100")
    assert parsed["before"] is True and "PRIVATE" not in str(parsed)


def test_closed_helper_protocol_rechecks_and_has_no_generic_command_operand(
    pbx, monkeypatch
):
    from pbx_helper import ops

    state, rx = pbx
    monkeypatch.setattr(
        ctl, "run", lambda command, arg=None, **kwargs: rx(command, arg)
    )
    prepared = ops.dispatch(
        {"op": "member_inspect", "operation": "hangup", "inputs": {"channel": CHANNEL}}
    )["proof"]
    result = ops.dispatch(
        {"op": "member_execute", "run_id": "a" * 32, "proof": prepared}
    )
    assert result["dispatched"] is True and result["verified"] is True
    count = len(state["commands"])
    for req in (
        {"op": "member_execute", "proof": prepared},
        {
            "op": "member_execute",
            "run_id": "a" * 32,
            "proof": prepared,
            "command": "core stop now",
        },
        {"op": "member_inspect", "operation": "hangup", "inputs": {"channel": "all"}},
        {
            "op": "member_inspect",
            "operation": "queue_pause",
            "inputs": {
                "queue": "support queue other",
                "member": "PJSIP/100",
                "paused": True,
            },
        },
        {
            "op": "member_inspect",
            "operation": "queue_pause",
            "inputs": {"queue": "support", "member": "PJSIP/100", "paused": "toggle"},
        },
    ):
        with pytest.raises(ops.OperationError):
            ops.dispatch(req)
    assert len(state["commands"]) == count


def test_queue_complete_caller_section_is_required_but_never_projected():
    text = (
        queue()
        .replace("has 0 calls", "has 1 calls", 1)
        .replace(
            "   No Callers",
            "   Callers: \n      1. PJSIP/PRIVATE-0001 (wait: 0:20, prio: 0)",
        )
    )
    assert "PRIVATE" not in str(actions.parse_queue(text, "support", "PJSIP/100"))
    for invalid in (
        text.replace("has 1 calls", "has 2 calls", 1),
        text.replace(" (wait: 0:20, prio: 0)", ""),
        queue() + "support has unexpected second output\n",
    ):
        with pytest.raises(actions.Refused):
            actions.parse_queue(invalid, "support", "PJSIP/100")


def test_visible_member_label_and_repause_event_changes_refuse_before_unpause(
    pbx, monkeypatch
):
    state, rx = pbx
    state["paused"] = True
    monkeypatch.setattr(actions, "_wall", lambda: 1800000000.0)
    proof = actions.inspect(
        "queue_pause", {"queue": "support", "member": "PJSIP/100", "paused": False}, rx
    )
    for text in (
        queue(True).replace("PJSIP/100", "CHANGED MEMBER (PJSIP/100)"),
        queue(True).replace("paused was 3 secs ago", "paused was 0 secs ago"),
    ):

        def changed(command, arg=None):
            return (
                text if command is ctl.Command.MEMBER_QUEUE_SHOW else rx(command, arg)
            )

        with pytest.raises(actions.Refused):
            actions.execute(proof, changed)
    assert not any(cmd is ctl.Command.MEMBER_UNPAUSE for cmd, _ in state["commands"])


def test_hangup_proof_keeps_state_age_and_masked_caller(pbx):
    state, rx = pbx
    line = concise().strip().split('!')
    line[4], line[7], line[11] = 'Up', '+14155550199', '40'
    state['channels'] = '!'.join(line) + '\n'
    proof = actions.inspect('hangup', {'channel': CHANNEL}, rx)
    assert proof['state'] == 'Up' and proof['duration_seconds'] == 40
    assert '0199' in proof['caller_masked'] and '+14155550199' not in str(proof)
    with pytest.raises(actions.Refused, match='connected_confirmation'):
        actions.execute(proof, rx)
    assert not any(command is ctl.Command.MEMBER_HANGUP for command, _ in state['commands'])


def test_ambiguous_bang_caller_does_not_hide_other_target_or_duplicate(pbx):
    other = concise(channel='PJSIP/other-00000002', uid='1732500000.18').replace('PRIVATE_CALLER', 'Invented!Name')
    rows = actions.parse_channels(concise() + other, 2)
    assert len(rows) == 2
    assert rows[1]['details_verified'] is False
    with pytest.raises(actions.Refused):
        actions.parse_channels(concise() + concise().replace('PRIVATE_CALLER', 'Invented!Name'), 2)


def test_supported_major_requires_exact_reviewed_shape(pbx):
    state, rx = pbx
    state['version'] = '20.21.0'
    proof = actions.inspect('hangup', {'channel': CHANNEL}, rx)
    assert proof['version'] == '20.21.0'
    state['channels'] = state['channels'].replace('!Ringing!', '!InventedState!')
    with pytest.raises(actions.Refused):
        actions.inspect('hangup', {'channel': CHANNEL}, rx)


def test_recent_connected_exact_ack_allows_one_uid_only_and_natural_age_advance(pbx, monkeypatch):
    state, rx = pbx
    clock = [1732500040]
    monkeypatch.setattr(actions, '_wall', lambda: clock[0])
    fields = concise().strip().split('!')
    fields[4], fields[7], fields[11] = 'Up', '+14155550199', '40'
    state['channels'] = '!'.join(fields) + '\n'
    proof = actions.inspect('hangup', {'channel': CHANNEL}, rx)
    proof['risk_ack'] = True
    fields[11] = '45'; clock[0] += 5
    state['channels'] = '!'.join(fields) + '\n'
    assert actions.execute(proof, rx)['dispatched'] is True
    assert [arg for command,arg in state['commands'] if command is ctl.Command.MEMBER_HANGUP] == [UID]


def test_unreadable_other_row_keeps_selected_target_usable_but_same_target_refuses(pbx):
    _, rx = pbx
    normal = concise()
    malformed = concise(channel='PJSIP/other-00000002', uid='1732500000.18').replace('PRIVATE_CALLER', 'Invented!Name')
    def mixed(command, arg=None):
        if command is ctl.Command.MEMBER_CHANNELS:return normal+malformed
        if command is ctl.Command.CHANNELS:return '2 active channels\n0 active calls\n1 calls processed\n'
        return rx(command,arg)
    assert actions.inspect('hangup', {'channel':CHANNEL}, mixed)['channel'] == CHANNEL
    with pytest.raises(actions.Refused, match='target_details_unverified'):
        actions.inspect('hangup', {'channel':'PJSIP/other-00000002'}, mixed)


def test_channel_age_boundary_keeps_ack_and_changed_caller_is_rechecked(pbx, monkeypatch):
    state,rx=pbx
    clock=[1732500599]
    monkeypatch.setattr(actions,'_wall',lambda:clock[0])
    fields=concise().strip().split('!')
    fields[4],fields[7],fields[11]='Up','+14155550199','599'
    state['channels']='!'.join(fields)+'\n'
    proof=actions.inspect('hangup',{'channel':CHANNEL},rx)
    proof['risk_ack']=True
    fields[11]='600';clock[0]+=1
    state['channels']='!'.join(fields)+'\n'
    from pbx_helper.action_evidence import same_hangup
    assert same_hangup(proof,actions.inspect('hangup',{'channel':CHANNEL},rx))
    fields[11]='599';clock[0]-=1;fields[7]='+14156660199'
    state['channels']='!'.join(fields)+'\n'
    with pytest.raises(actions.Refused,match='target_changed'):
        actions.execute(proof,rx)
    assert not any(command is ctl.Command.MEMBER_HANGUP for command,_ in state['commands'])
