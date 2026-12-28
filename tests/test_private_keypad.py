"""Private keypad entry with a synthetic verifier and media. No caller data, network or PBX."""

import asyncio

import pytest

from src.core.caller_identity import (
    AccessRequest,
    CallerIdentity,
    CallScope,
    Decision,
    Requirement,
    Trust,
    VerificationPolicy,
    VerificationSession,
)
from src.core.private_keypad import KeypadResult, PrivateKeypadEntry

PIN = "024680"
IDENTITY = CallerIdentity("tenant-a", "opaque-subject", Trust.PIN)
POLICY = VerificationPolicy(enabled=True, tool=Requirement.PIN)


class Media:
    """Records what is running. ``script`` holds the keys pressed during each prompt."""

    def __init__(self, *script):
        self.script = list(script)
        self.before = {"recording": True, "transcription": True, "upstream": False}
        self.state = dict(self.before)
        self.owned = True
        self.isolates = True
        self.prompts = []
        self.stopped_prompts = 0
        self.log = []
        self.entry = None
        self.prompt_result = True
        self.hang_prompt = False
        self.restore_error = None
        self.restoring = None

    async def isolate(self):
        self.log.append("isolate")
        self.state["recording"] = False
        if self.isolates is True:
            self.state = dict.fromkeys(self.state, False)
        return self.isolates

    def private(self):
        return self.owned and not any(self.state.values())

    async def prompt(self, *, retry):
        assert self.private(), "prompted before the call was private"
        self.prompts.append(retry)
        keys = self.script.pop(0) if self.script else ""
        try:
            for key in keys:
                assert self.entry.digit(key) is True
            if self.hang_prompt or keys:
                await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.stopped_prompts += 1
            raise
        return self.prompt_result

    async def restore(self):
        self.log.append("restore")
        if self.restoring:
            await self.restoring()
        if self.restore_error:
            raise self.restore_error
        if self.owned:
            self.state = dict(self.before)


class Call:
    def __init__(self, *script, verify=None, timeout=5.0, gap=0.02, **options):
        scope = CallScope(IDENTITY.tenant, "call-a", "agent-a")
        self.session = VerificationSession(scope, challenge_seconds=timeout, ttl_seconds=60)
        self.request = AccessRequest(scope, "lookup", "resource-a", IDENTITY)
        self.media = Media(*script)
        self.policy, self.permitted = POLICY, True
        self.submitted = []
        self.entry = PrivateKeypadEntry(
            self.session, self.request, self.media, verify or self.verify,
            lambda: (self.policy, self.permitted), timeout=timeout, key_gap=gap, **options,
        )
        self.media.entry = self.entry

    async def verify(self, request, pin):
        assert request is self.request and self.media.private()
        self.submitted.append(pin)
        return IDENTITY if pin == PIN else None

    async def run(self):
        return await asyncio.wait_for(self.entry.run(), 3)

    def assert_ended(self, verified=False):
        assert self.media.log == ["isolate", "restore"]
        assert self.media.state == self.media.before
        assert self.entry.digit("1") is False
        assert not self.entry._digits
        assert (self.session.verified_identity == IDENTITY) is verified
        assert self.session._pending is None, "the ticket is consumed"
        assert asyncio.all_tasks() == {asyncio.current_task()}, "nothing is left running"


async def until(condition):
    async with asyncio.timeout(2):
        while not condition():
            await asyncio.sleep(0)


@pytest.mark.asyncio
@pytest.mark.parametrize("keys", [PIN + "#", PIN], ids=["hash", "pause"])
async def test_correct_pin_verifies_and_restores_the_call(keys):
    call = Call(keys)
    assert await call.run() is KeypadResult.VERIFIED
    assert call.submitted == [PIN]
    assert call.media.stopped_prompts == 1, "a key press stops the prompt"
    call.assert_ended(verified=True)
    assert call.session.check(call.request, POLICY, permitted=True) is Decision.ALLOW


@pytest.mark.asyncio
async def test_keys_after_the_prompt_are_collected():
    call = Call()
    task = asyncio.create_task(call.run())
    await until(lambda: call.media.prompts)
    await asyncio.sleep(0)
    for key in PIN + "#":
        assert call.entry.digit(key) is True
    assert await task is KeypadResult.VERIFIED


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", ["02468#", "02468", "", "#", "0246801#", "02*4680#", "024680*#"])
async def test_incomplete_input_asks_for_the_whole_pin_again_on_the_same_ticket(partial):
    call = Call(partial, PIN + "#")
    began = []
    begin = call.session.begin
    call.session.begin = lambda *a, **k: began.append(begin(*a, **k)) or began[-1]
    assert await call.run() is KeypadResult.VERIFIED
    assert call.submitted == [PIN], "the partial entry is discarded, never joined or submitted"
    assert call.media.prompts == [False, True]
    assert len(began) == 1
    call.assert_ended(verified=True)


@pytest.mark.asyncio
async def test_prompts_are_bounded():
    call = Call("1#", "2#", "3#", PIN + "#")
    assert await call.run() is KeypadResult.INCOMPLETE
    assert call.media.prompts == [False, True, True] and call.submitted == []
    call.assert_ended()


@pytest.mark.asyncio
async def test_wrong_pin_consumes_the_attempt():
    call = Call("111111#", PIN + "#")
    assert await call.run() is KeypadResult.REJECTED
    assert call.submitted == ["111111"] and len(call.media.prompts) == 1
    call.assert_ended()
    with pytest.raises(RuntimeError):
        await call.entry.run()


@pytest.mark.asyncio
async def test_a_second_prompt_does_not_extend_the_deadline():
    call = Call("1#", timeout=0.1, gap=5)
    call.media.hang_prompt = True
    started = asyncio.get_running_loop().time()
    assert await call.run() is KeypadResult.TIMED_OUT
    assert 0.09 <= asyncio.get_running_loop().time() - started < 1
    assert call.media.prompts == [False, True] and call.media.stopped_prompts == 2
    call.assert_ended()


@pytest.mark.asyncio
async def test_a_late_verifier_reply_grants_nothing():
    finished = []

    async def slow(request, pin):
        try:
            await asyncio.Event().wait()
        finally:
            finished.append(pin)

    call = Call(PIN + "#", verify=slow, timeout=0.1)
    assert await call.run() is KeypadResult.TIMED_OUT
    assert finished == [PIN], "the verifier request is cancelled, not left running"
    call.assert_ended()


@pytest.mark.asyncio
@pytest.mark.parametrize("isolated", [False, None, 1])
async def test_refuses_before_prompting_when_privacy_is_not_guaranteed(isolated):
    call = Call(PIN + "#")
    call.media.isolates = isolated
    assert await call.run() is KeypadResult.REFUSED
    assert call.media.prompts == [] and call.submitted == []
    call.assert_ended()


@pytest.mark.asyncio
async def test_losing_privacy_while_typing_discards_the_input_for_good():
    call = Call("024")
    task = asyncio.create_task(call.run())
    await until(lambda: call.entry._digits)
    call.media.state["recording"] = True
    assert call.entry.digit("6") is True, "still consumed, not passed on as an ordinary key"
    assert not call.entry._digits
    call.media.state["recording"] = False
    assert await task is KeypadResult.REFUSED
    assert call.submitted == [] and call.media.prompts == [False]
    call.assert_ended()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["privacy", "owner", "policy", "permission"])
async def test_changes_while_the_verifier_runs_grant_nothing(change):
    async def verify(request, pin):
        if change == "privacy":
            call.media.state["upstream"] = True
        elif change == "owner":
            call.media.owned = False
        elif change == "policy":
            call.policy = VerificationPolicy(enabled=True, tool=Requirement.EITHER)
        else:
            call.permitted = False
        return IDENTITY

    call = Call(PIN + "#", verify=verify)
    result = await call.run()
    assert result is (KeypadResult.REFUSED if change in ("privacy", "owner") else KeypadResult.REJECTED)
    assert call.session.verified_identity is None
    if change == "owner":
        assert not any(call.media.state.values()), "media now owned by another call is left alone"


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["transfer", "hangup"])
@pytest.mark.parametrize("stage", ["prompt", "typing", "verifying"])
async def test_transfer_or_hangup_discards_the_input(stage, ending):
    verifying = asyncio.Event()

    async def verify(request, pin):
        verifying.set()
        await asyncio.Event().wait()

    call = Call({"prompt": "", "typing": "024", "verifying": PIN + "#"}[stage], verify=verify, gap=5)
    call.media.hang_prompt = True
    task = asyncio.create_task(call.run())
    await until({
        "prompt": lambda: call.media.prompts,
        "typing": lambda: call.media.stopped_prompts,
        "verifying": verifying.is_set,
    }[stage])
    call.entry.cancel()
    call.session.close()
    if ending == "hangup":
        call.media.owned = False
    assert call.entry.digit("5") is True and not call.entry._digits
    assert await task is KeypadResult.CANCELLED
    assert call.media.log == ["isolate", "restore"]
    assert call.session.verified_identity is None
    assert call.entry.digit("5") is False


@pytest.mark.asyncio
async def test_cancel_while_restoring_grants_nothing():
    call = Call(PIN + "#")

    async def restoring():
        assert call.session.verified_identity is None, "granted only once the media is back"
        assert call.entry.digit("9") is True, "a late key is still private"
        call.entry.cancel()

    call.media.restoring = restoring
    assert await call.run() is KeypadResult.CANCELLED
    call.assert_ended()


@pytest.mark.asyncio
async def test_cancelled_owner_task_still_restores_the_media():
    call = Call("024", gap=5)
    release = asyncio.Event()
    call.media.restoring = release.wait
    task = asyncio.create_task(call.entry.run())
    await until(lambda: call.media.stopped_prompts)
    task.cancel()
    await until(lambda: call.media.log == ["isolate", "restore"])
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    call.assert_ended()


@pytest.mark.asyncio
async def test_failed_restore_is_reported_and_grants_nothing():
    call = Call(PIN + "#")
    call.media.restore_error = OSError("media gone")
    with pytest.raises(RuntimeError) as raised:
        await call.run()
    assert isinstance(raised.value.__cause__, OSError)
    assert call.session.verified_identity is None
    assert call.entry.digit("1") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["prompt", "verifier"])
async def test_failures_refuse_without_exposing_the_input(failure, capfd, caplog):
    async def broken(request, pin):
        raise RuntimeError(f"cannot check {pin}")

    call = Call(PIN + "#" if failure == "verifier" else "", verify=broken)
    call.media.prompt_result = False
    assert await call.run() is KeypadResult.REFUSED
    call.assert_ended()
    output = "".join(capfd.readouterr()) + caplog.text + repr(vars(call.entry))
    assert PIN not in output


@pytest.mark.asyncio
async def test_no_ticket_means_no_prompt_and_untouched_media():
    call = Call(PIN + "#")
    call.permitted = False
    assert await call.run() is KeypadResult.REFUSED
    assert call.media.log == [] and call.entry.digit("1") is False


@pytest.mark.asyncio
async def test_a_newer_challenge_is_not_disturbed():
    call = Call("024", gap=5)
    task = asyncio.create_task(call.run())
    await until(lambda: call.media.stopped_prompts)
    newer = call.session.begin(call.request, POLICY, permitted=True)
    call.entry.cancel()
    assert await task is KeypadResult.CANCELLED
    assert call.session.complete(newer, call.request, IDENTITY, POLICY, permitted=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "options", [{"timeout": 0}, {"timeout": float("inf")}, {"gap": True}, {"max_prompts": 0}, {"max_prompts": True}]
)
async def test_invalid_limits_are_rejected(options):
    with pytest.raises(ValueError):
        if "timeout" in options:
            call = Call()
            PrivateKeypadEntry(call.session, call.request, call.media, call.verify, lambda: (POLICY, True), **options)
        else:
            Call(**options)


async def absorb_cancellation(result):
    """A bounded adapter whose reply lands together with the cancellation, as asyncio.wait_for can do."""
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        return result


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["cancel", "deadline"])
@pytest.mark.parametrize("stage", ["isolate", "verify"])
async def test_a_reply_that_lands_with_the_cancellation_is_too_late(stage, ending):
    waiting = asyncio.Event()

    async def verify(request, pin):
        waiting.set()
        return await absorb_cancellation(IDENTITY)

    call = Call(PIN + "#", verify=verify, timeout=0.1 if ending == "deadline" else 5.0)
    call.session._timeout = 60
    if stage == "isolate":
        isolate = call.media.isolate

        async def late():
            await isolate()
            waiting.set()
            return await absorb_cancellation(True)

        call.media.isolate = late
    task = asyncio.create_task(call.run())
    await waiting.wait()
    if ending == "cancel":
        call.entry.cancel()
    assert await task is (KeypadResult.CANCELLED if ending == "cancel" else KeypadResult.TIMED_OUT)
    assert len(call.media.prompts) == (stage == "verify")
    call.assert_ended()


@pytest.mark.asyncio
async def test_cancel_before_the_start_wins():
    call = Call(PIN + "#")
    task = asyncio.create_task(call.entry.run())
    call.entry.cancel()
    assert await task is KeypadResult.CANCELLED
    assert call.media.log == [] and call.session._pending is None


@pytest.mark.asyncio
@pytest.mark.parametrize("ending", ["cancel", "restore error"])
async def test_cleanup_after_a_correct_pin_leaves_a_newer_challenge_alone(ending):
    call = Call(PIN + "#")
    newer = []

    async def restoring():
        newer.append(call.session.begin(call.request, POLICY, permitted=True))
        if ending == "cancel":
            call.entry.cancel()
        else:
            raise OSError("media gone")

    call.media.restoring = restoring
    if ending == "cancel":
        assert await call.run() is KeypadResult.CANCELLED
    else:
        with pytest.raises(RuntimeError):
            await call.run()
    assert call.session.complete(newer[0], call.request, IDENTITY, POLICY, permitted=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [RuntimeError("no state"), None, 1])
async def test_an_unclear_privacy_answer_counts_as_lost(answer):
    call = Call("024")
    task = asyncio.create_task(call.run())
    await until(lambda: call.entry._digits)
    private = call.media.private

    def unclear():
        if isinstance(answer, Exception):
            raise answer
        return answer

    call.media.private = unclear
    assert call.entry.digit("6") is True and not call.entry._digits
    call.media.private = private
    assert await task is KeypadResult.REFUSED
    call.assert_ended()


@pytest.mark.asyncio
@pytest.mark.parametrize("restore_error", [None, OSError("media gone")])
async def test_owner_task_cancelled_while_restoring_grants_nothing(restore_error):
    call = Call(PIN + "#")
    call.media.restore_error = restore_error
    restoring, release = asyncio.Event(), asyncio.Event()

    async def hold():
        restoring.set()
        await release.wait()

    call.media.restoring = hold
    task = asyncio.create_task(call.entry.run())
    await restoring.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError) as raised:
        await task
    assert raised.value.__cause__ is restore_error
    assert call.session.verified_identity is None and call.session._pending is None


@pytest.mark.asyncio
async def test_playback_has_stopped_before_the_media_is_restored():
    call = Call()
    stopping, release = asyncio.Event(), asyncio.Event()

    async def prompt(*, retry):
        try:
            await asyncio.Event().wait()
        finally:
            stopping.set()
            await release.wait()
            call.media.log.append("stopped")

    call.media.prompt = prompt
    task = asyncio.create_task(call.run())
    await until(lambda: call.entry._collecting)
    await asyncio.sleep(0)
    call.entry.cancel()
    await stopping.wait()
    call.entry.cancel()
    await asyncio.sleep(0)
    release.set()
    assert await task is KeypadResult.CANCELLED
    assert call.media.log == ["isolate", "stopped", "restore"]


@pytest.mark.asyncio
@pytest.mark.parametrize("answer", [False, None, 1])
async def test_an_unconfirmed_prompt_refuses(answer):
    call = Call("")
    call.media.prompt_result = answer
    assert await call.run() is KeypadResult.REFUSED
    call.assert_ended()


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["policy", "permission", "error"])
async def test_access_is_checked_again_after_the_restore(change):
    call = Call(PIN + "#")

    async def restoring():
        if change == "policy":
            call.policy = VerificationPolicy()
        elif change == "permission":
            call.permitted = False
        else:
            call.entry._access = lambda: 1 / 0

    call.media.restoring = restoring
    assert await call.run() is KeypadResult.REJECTED
    call.assert_ended()


@pytest.mark.asyncio
async def test_a_pin_is_not_submitted_if_recording_returns_during_the_final_pause():
    submitted = []

    async def verify(request, pin):
        submitted.append(pin)

    call = Call(PIN, verify=verify, gap=0.1)
    task = asyncio.create_task(call.run())
    await until(lambda: call.media.stopped_prompts)
    call.media.state["recording"] = True
    assert await task is KeypadResult.REFUSED
    assert submitted == []
    call.assert_ended()


@pytest.mark.asyncio
async def test_untouched_media_is_not_restored():
    call = Call(PIN + "#")
    task = asyncio.create_task(call.entry.run())
    await asyncio.sleep(0)
    call.entry.cancel()
    assert await task is KeypadResult.CANCELLED
    assert call.media.log == [] and call.session._pending is None


@pytest.mark.asyncio
async def test_partly_isolated_media_is_restored_after_a_cancel():
    call = Call(PIN + "#")

    async def partial():
        call.media.log.append("isolate")
        call.media.state["recording"] = False
        await asyncio.Event().wait()

    call.media.isolate = partial
    task = asyncio.create_task(call.run())
    await until(lambda: call.media.log)
    call.entry.cancel()
    assert await task is KeypadResult.CANCELLED
    call.assert_ended()


@pytest.mark.asyncio
async def test_a_cancelled_restore_counts_as_failed():
    call = Call(PIN + "#")
    call.media.restore_error = asyncio.CancelledError()
    with pytest.raises(RuntimeError):
        await call.run()
    assert call.session.verified_identity is None and call.session._pending is None


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["isolate", "prompt", "verify"])
async def test_an_adapter_that_cancels_itself_is_a_refusal_not_a_timeout(source):
    async def stops(*args, **kwargs):
        raise asyncio.CancelledError

    call = Call("" if source == "prompt" else PIN + "#", verify=stops if source == "verify" else None)
    if source != "verify":
        setattr(call.media, source, stops)
    assert await call.run() is KeypadResult.REFUSED
    assert call.media.log[-1] == "restore" and call.media.state == call.media.before
    assert call.session.verified_identity is None and call.session._pending is None


@pytest.mark.asyncio
@pytest.mark.parametrize("requirement", [Requirement.EXTERNAL, Requirement.EITHER])
@pytest.mark.parametrize("trust", [Trust.EXTERNAL, None])
@pytest.mark.parametrize("granted", [False, True], ids=["challenge", "grant"])
async def test_only_a_pin_candidate_starts_an_entry(requirement, trust, granted):
    call = Call(PIN + "#")
    current = AccessRequest(call.request.scope, "lookup", "resource-b", IDENTITY)
    ticket = call.session.begin(current, POLICY, permitted=True)
    if granted:
        assert call.session.complete(ticket, current, IDENTITY, POLICY, permitted=True)
    candidate = trust and CallerIdentity(IDENTITY.tenant, IDENTITY.subject, trust)
    call.entry._request = AccessRequest(call.request.scope, "lookup", "resource-a", candidate)
    call.policy = VerificationPolicy(enabled=True, tool=requirement)
    assert await call.run() is KeypadResult.REFUSED
    assert call.media.log == [] and call.media.prompts == [] and call.submitted == []
    assert call.entry.digit("1") is False
    if granted:
        assert call.session.verified_identity == IDENTITY
    else:
        assert call.session.complete(ticket, current, IDENTITY, POLICY, permitted=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["false", "error", "shutdown", "shutdown_false", "self_cancel"])
async def test_input_cannot_mask_a_prompt_failure(failure):
    call = Call()

    async def prompt(*, retry):
        for key in PIN + "#":
            assert call.entry.digit(key)
        if failure == "false":
            return False
        if failure == "self_cancel":
            raise asyncio.CancelledError
        if failure.startswith("shutdown"):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                if failure == "shutdown_false":
                    return False
        raise RuntimeError("prompt failed")

    call.media.prompt = prompt
    assert await call.run() is KeypadResult.REFUSED
    assert call.submitted == []
    call.assert_ended()


@pytest.mark.asyncio
async def test_prompt_shutdown_cannot_join_two_partial_entries():
    call = Call(gap=0.01, max_prompts=1)

    async def prompt(*, retry):
        for key in PIN[:3]:
            assert call.entry.digit(key)
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await asyncio.sleep(0.03)
            for key in PIN[3:] + "#":
                assert call.entry.digit(key)
            raise

    call.media.prompt = prompt
    assert await call.run() is KeypadResult.INCOMPLETE
    assert call.submitted == []
    call.assert_ended()
