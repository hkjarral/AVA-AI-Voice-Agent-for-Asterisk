"""Score answers to synthetic M1 fixtures through the configured engine completion endpoint.

From the repository root, run with the Admin backend interpreter:
    PYTHONPATH=admin_ui/backend:. python admin_ui/backend/tests/assistant/eval_explain.py --run

Only the selected fixture and its observed stages are available to the model.
"""
import argparse
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from assistant import runtime
from assistant.dispatcher import tool_schemas
from assistant.testing import FakePrincipal
from assistant.tools import calls


FIXTURES = Path(__file__).resolve().parents[4] / "tests/fixtures/call_stage_cases"
QUESTION = """Use get_call_stages for this call. On the first line write only the exact stage name if a failure was observed, 'insufficient evidence' if any stages are unknown, or 'no failure observed' if the observed stages completed normally. Explain your choice on the following lines."""


def expected_verdict(fixture):
    if fixture["expected_failing_stage"]:
        return fixture["expected_failing_stage"]
    if any(s["status"] == "unknown" for s in fixture["expected_stages"]):
        return "insufficient evidence"
    return "no failure observed"


async def evaluate(fixtures=FIXTURES):
    reader = FakePrincipal("calls.read")
    schemas = [s for s in tool_schemas(reader) if s["function"]["name"] == "get_call_stages"]
    paths = sorted(fixtures.glob("*.json"))
    if not paths:
        raise ValueError("No stage fixtures found")
    matches = 0
    selected_model = None
    changed = False
    complete = runtime._complete

    async def single_model(body):
        nonlocal selected_model, changed
        result = await complete(body)
        identity = (result["provider"], result["model"])
        if selected_model is None:
            selected_model = identity
            print("Evaluation model " + json.dumps(identity))
        elif selected_model != identity:
            changed = True
            raise runtime.CompletionUnavailable
        return result

    for index, path in enumerate(paths, start=1):
        fixture = json.loads(path.read_text())
        expected = expected_verdict(fixture)
        call_id = f"fixture-{index}"
        record = SimpleNamespace(**{**fixture["record"], "call_id": call_id})

        async def by_id(identifier):
            return record if identifier == call_id else None

        async def fixture_store():
            return SimpleNamespace(get_by_call_id=by_id)

        with (patch.object(runtime, "tool_schemas", return_value=schemas),
              patch.object(runtime, "_complete", single_model),
              patch.object(calls, "get_call_history_store_async", fixture_store)):
            answer = await runtime.ask(reader, QUESTION, call_id=call_id)
        if changed:
            print("Evaluation stopped because the provider or model changed.")
            return False
        first = ((answer.commentary or "").splitlines() or [""])[0].strip().lower().strip("`* .")
        if answer.model is None:
            actual = "inconsistent commentary" if "inconsistent" in answer.disclosure else "no model result"
        elif not any(t.name == "get_call_stages" and t.ok for t in answer.tool_trace):
            actual = "missing tool evidence"
        else:
            known = {stage["name"] for stage in fixture["expected_stages"]} | {"insufficient evidence", "no failure observed"}
            actual = first if first in known else "unrecognized verdict"
        passed = actual == expected
        matches += int(passed)
        print(f"{fixture['name']} | expected {expected} | answer {actual} | {'PASS' if passed else 'FAIL'}")
    print(f"{matches}/{len(paths)} fixture answers matched")
    return matches == len(paths)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="Send synthetic text fixtures to the configured assistant model")
    options = parser.parse_args()
    if not options.run:
        parser.error("Supply --run for an authorized model evaluation")
    raise SystemExit(0 if asyncio.run(evaluate()) else 1)
