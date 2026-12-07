"""Run the operator-approved check on bundled synthetic stage cases only."""
import asyncio
import json
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from assistant import gate, runtime
from assistant.limits import AskLimits
from assistant.registry import direct_admin
from assistant.settings import settings
from src.core.call_stages import compute_stages, explain

ModelChanged = runtime.ModelChanged
ModelProfileMismatch = runtime.ModelProfileMismatch
QUESTION = ("Explain this synthetic call. On the first line give the exact failing stage, "
            "'insufficient evidence' when any stages are unknown, or 'no failure observed' "
            "when the recorded stages completed normally. Explain your choice on the following lines.")


class CheckUnavailable(Exception):
    pass


def fixtures():
    packaged = Path(__file__).with_name("call_stage_cases")
    directory = packaged if packaged.is_dir() else Path(__file__).resolve().parents[3] / "tests/fixtures/call_stage_cases"
    inputs = sorted(directory.glob("*.json"))
    if len(inputs) != gate.FIXTURE_COUNT:
        raise CheckUnavailable
    return [json.loads(path.read_text()) for path in inputs]


def current_model():
    config = settings(include_model=True)
    if not config.get("enabled") or not config.get("provider") or not config.get("model") or not config.get("qualification"):
        return None
    return config["provider"], config["model"], config["qualification"]


def score(case, answer):
    expected = case["expected_failing_stage"] or (
        "insufficient evidence" if any(s["status"] == "unknown" for s in case["expected_stages"])
        else "no failure observed")
    first = ((answer.commentary or "").splitlines() or [""])[0].strip().lower().strip("`* .")
    # Never persist provider commentary or error text. Keep the audit to fixture IDs and verdicts.
    allowed = {stage["name"] for stage in case["expected_stages"]} | {"no failure observed", "insufficient evidence"}
    actual = first if first in allowed else "unrecognized verdict"
    if not answer.model:
        actual = "inconsistent commentary" if "inconsistent" in answer.disclosure else "no model result"
    ok = bool(answer.model and answer.failing_stage == case["expected_failing_stage"] and actual == expected)
    return {"fixture": case["name"], "ok": ok, "expected": expected, "actual": actual}


async def run(principal, *, run_all=False, expected=None):
    if not direct_admin(principal):
        raise CheckUnavailable
    selected = await asyncio.to_thread(current_model)
    if not selected:
        raise CheckUnavailable
    if expected is not None and selected != expected:
        raise ModelChanged
    cases = await asyncio.to_thread(fixtures)
    limits = AskLimits()
    # SQLite reservations are short critical sections. Release a reservation even
    # if cancellation arrives while its worker is still acquiring the slot.
    pending = asyncio.create_task(asyncio.to_thread(limits.acquire, principal.id, evaluation=True))
    try:
        slot = await asyncio.shield(pending)
    except asyncio.CancelledError:
        slot = await pending
        await runtime._release(limits, slot)
        raise
    try:
        provider, model, qualification = selected
        profile = (await asyncio.to_thread(settings, include_model=True)).get("operator_profile")
        verdicts = []
        for index, case in enumerate(cases, 1):
            await asyncio.to_thread(limits.refresh_check, slot)
            data = {"found": True, "stages": [asdict(stage) for stage in compute_stages(case["record"])],
                    "explain": explain(case["record"])}
            answer = await runtime._answer(principal, QUESTION, f"synthetic-{index}", data,
                                           [runtime.ToolTrace(name="get_call_stages", ok=True)], provider,
                                           evaluation_model=model, evaluation_qualification=qualification)
            if await asyncio.to_thread(current_model) != selected:
                raise ModelChanged
            if profile is not None and answer.model is None and not answer._operator_profile_attested:
                raise ModelProfileMismatch
            verdict = score(case, answer)
            verdicts.append(verdict)
            if not verdict["ok"] and not run_all:
                break
        result = {"provider": provider, "model": model, "total": len(cases),
                  "passed": sum(row["ok"] for row in verdicts), "per_fixture": verdicts,
                  "at": datetime.now(timezone.utc).isoformat()}
        if profile is not None:
            result["operator_profile"] = profile
        await asyncio.to_thread(gate.record, result, qualification)
        return result
    finally:
        await runtime._release(limits, slot)
