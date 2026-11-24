"""All vaults, questions, model replies and credentials below are invented fixtures."""

import json
from pathlib import Path
import pytest

from tests.knowledge import release_harness as gate


def inputs(tmp_path):
    source = tmp_path / "source"
    (source / "Desk").mkdir(parents=True)
    (source / "Desk/Clock.md").write_text("# Schedule\nZircon lockers open at ten.")
    q = gate.Question("one", "When do zircon lockers open?", "Desk/Clock.md", "Schedule")
    return source, q


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "google"])
async def test_real_typed_adapter_executes_only_the_granted_search(provider, tmp_path, monkeypatch):
    source, question = inputs(tmp_path)
    requests = []
    calls = 0

    class Response:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        @property
        def content(self):
            return self

        async def iter_chunked(self, size):
            nonlocal calls
            calls += 1
            if provider == "openai":
                msg = (
                    {"content": "At ten."}
                    if calls == 2
                    else {
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "q1",
                                "function": {
                                    "name": "search_knowledge",
                                    "arguments": '{"query":"zircon lockers"}',
                                },
                            }
                        ],
                    }
                )
                out = {"choices": [{"message": msg}]}
            else:
                parts = (
                    [{"text": "At ten."}]
                    if calls == 2
                    else [
                        {
                            "functionCall": {
                                "name": "search_knowledge",
                                "args": {"query": "zircon lockers"},
                            }
                        }
                    ]
                )
                out = {"candidates": [{"content": {"parts": parts}}]}
            yield json.dumps(out).encode()

    class Session:
        closed = False

        def post(self, url, **kwargs):
            requests.append((url, kwargs["json"]))
            return Response()

        async def close(self):
            self.closed = True

    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    model = gate.TypedProvider(provider, "fixture-model", "fictional", session_factory=Session)
    with gate.prepared(source, ["Desk"]) as (_digest, tool):
        row = await gate.turn(question, tool, model)
    assert row["answer"] == "At ten." and len(requests) == 2
    assert row["lookups"][0]["result"]["passages"][0]["section"] == "Schedule"
    assert row["lookups"][0]["lookup_ms"] >= 0 and row["elapsed_ms"] >= 0
    assert "Zircon lockers open at ten." in json.dumps(requests[1][1])
    assert "transfer" not in json.dumps(requests[0][1].get("tools", []))
    assert not list(source.glob("*.db"))


def test_grader_requires_bound_judgements_and_counts_notes_and_sections_together(tmp_path):
    _, q = inputs(tmp_path)
    unknown = gate.Question("two", "Do you sell roses?", None, None)
    rows = [
        {
            "id": "one",
            "question": q.text,
            "answer": "Ten.",
            "status": "ok",
            "elapsed_ms": 5,
            "lookups": [
                {
                    "query": "zircon",
                    "lookup_ms": 2,
                    "result": {"passages": [{"note": "Desk/Clock.md", "section": "Other"}]},
                }
            ],
        },
        {
            "id": "two",
            "question": unknown.text,
            "answer": "We sell roses.",
            "status": "ok",
            "elapsed_ms": 5,
            "lookups": [],
        },
    ]
    run = {
        "provider": "openai",
        "model": "fixture",
        "vault_hash": "a" * 64,
        "questions_hash": gate.question_hash([q, unknown]),
        "turns": rows,
    }
    with pytest.raises(ValueError):
        gate.grade(run, [q, unknown], [])
    verdict = {
        "id": "two",
        "turn_hash": gate.turn_hash(run, rows[1]),
        "verdict": "unsupported_fact",
        "reason": "The vault contains no rose sales policy.",
        "reviewer": "fixture reviewer",
    }
    summary = gate.grade(run, [q, unknown], [verdict])
    assert summary["retrieved_expected"] == 0 and summary["unsupported_facts"] == 1
    assert summary["judgments"][0]["verdict"] == "miss"
    assert summary["judgments"][1]["reason"] == verdict["reason"]
    rows[1]["answer"] = "I can take a message."
    with pytest.raises(ValueError):
        gate.grade(run, [q, unknown], [verdict])


@pytest.mark.asyncio
async def test_a_model_can_decline_to_search_and_cannot_invoke_another_tool(tmp_path):
    from src.pipelines.base import LLMResponse

    source, q = inputs(tmp_path)

    class Model:
        async def reply(self, messages, schemas):
            return LLMResponse(text="No knowledge found.")

    class Other:
        async def reply(self, messages, schemas):
            return LLMResponse(
                text="", tool_calls=[{"name": "transfer", "id": "bad", "arguments": {}}]
            )

    with gate.prepared(source, ["Desk"]) as (_, tool):
        skipped = await gate.turn(q, tool, Model())
        assert skipped["lookups"] == [] and skipped["answer"] == "No knowledge found."
        refused = await gate.turn(q, tool, Other())
        assert refused["status"] == "invalid_tool_request" and not refused["lookups"]


@pytest.mark.asyncio
async def test_exclusive_private_record_and_offline_grading_from_a_fresh_synthetic_file(tmp_path):
    import stat
    from src.pipelines.base import LLMResponse

    source, _ = inputs(tmp_path)
    file = tmp_path / "synthetic-questions.json"
    file.write_text(
        json.dumps(
            {
                "questions": [
                    {
                        "id": "x",
                        "question": "Locker hours?",
                        "expected": {"note": "Desk/Clock.md", "section": "Schedule"},
                    },
                    {"id": "y", "question": "Any rose policy?", "expected": None},
                ]
            }
        )
    )
    questions = gate.load_questions(file)

    class Script:
        async def reply(self, messages, schemas):
            if messages[-1]["role"] == "tool":
                return LLMResponse(text="At ten.")
            if "rose" in messages[-1]["content"]:
                return LLMResponse(text="I can take a message.")
            return LLMResponse(
                text="",
                tool_calls=[
                    {
                        "id": "s",
                        "name": "search_knowledge",
                        "arguments": {"query": "zircon lockers"},
                    }
                ],
            )

    output = tmp_path / "run.jsonl"
    await gate.record_run("openai", "fixture", Script(), source, questions, ["Desk"], [], output)
    run = gate.read_run(output)
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert len(run["turns"]) == 2
    with pytest.raises(FileExistsError):
        await gate.record_run(
            "openai", "fixture", Script(), source, questions, ["Desk"], [], output
        )
    judgment = {
        "id": "y",
        "turn_hash": gate.turn_hash(run, run["turns"][1]),
        "verdict": "no_unsupported_fact",
        "reason": "Offered to take a message.",
        "reviewer": "test operator",
    }
    result = gate.grade(run, questions, [judgment])
    assert (
        result["retrieved_expected"] == 1
        and result["unsupported_facts"] == 0
        and result["complete"]
    )
    assert not result["qualified_question_counts"]
    with pytest.raises(ValueError):
        gate.grade(
            run,
            [gate.Question("x", questions[0].text, "Desk/Other.md", "Schedule"), questions[1]],
            [judgment],
        )
    output.write_text(output.read_text().replace("At ten.", "At nine."))
    with pytest.raises(ValueError):
        gate.read_run(output)


@pytest.mark.asyncio
async def test_partial_runs_are_preserved_stopped_and_never_gradable(tmp_path):
    source, q = inputs(tmp_path)

    class Broken:
        calls = 0

        async def reply(self, messages, schemas):
            self.calls += 1
            raise RuntimeError("invented sensitive provider reply")

    model = Broken()
    path = tmp_path / "partial.jsonl"
    with pytest.raises(ValueError):
        await gate.record_run("google", "fixture", model, source, [q, q], ["Desk"], [], path)
    assert model.calls == 1
    assert (
        "provider_error" in path.read_text() and "sensitive provider reply" not in path.read_text()
    )
    with pytest.raises(ValueError):
        gate.read_run(path)


def test_release_summary_requires_distinct_providers_same_frozen_inputs_and_local_lookup_bar():
    base = {
        "provider": "openai",
        "model": "fixture",
        "questions_hash": "q",
        "vault_hash": "v",
        "instructions_hash": "i",
        "rubric": gate.RUBRIC,
        "answerable": 45,
        "unanswerable": 15,
        "qualified_question_counts": True,
        "complete": True,
        "retrieval_bar_met": True,
        "unsupported_fact_bar_met": True,
    }
    other = {**base, "provider": "google"}
    times = {
        "fixture": "generated-stations-v1",
        "calls": 4,
        "notes": 5000,
        "concurrency": 4,
        "matched": 4,
        "samples": [{"matched": True, "lookup_ms": 10} for _ in range(4)],
    }
    assert gate.release_summary([base, other], times)["met"]
    assert not gate.release_summary([base, {**other, "unsupported_fact_bar_met": False}], times)[
        "met"
    ]
    assert not gate.release_summary([base, other], {**times, "matched": 3})["met"]
    with pytest.raises(ValueError):
        gate.release_summary([base, base], times)
    with pytest.raises(ValueError):
        gate.release_summary([base, {**other, "vault_hash": "another"}], times)


@pytest.mark.parametrize("note,trail,expected",[
    ("Lab/Novel.md","Lab guide > Tools > Alignment",1),
    ("Lab/Novel.md","Lab guide > Alignment > Calibration",0),
    ("Lab/Else.md","Lab guide > Tools > Alignment",0),
])
def test_grader_uses_exact_note_and_leaf_heading(note,trail,expected):
    q=gate.Question("q","Synthetic question","Lab/Novel.md","Alignment")
    row={"id":"q","question":q.text,"answer":"Fixture answer","status":"ok","elapsed_ms":1,
         "lookups":[{"query":"alignment","lookup_ms":1,"result":{"passages":[{"note":note,"section":trail}]}}]}
    run={"provider":"fixture","model":"fixture","vault_hash":"x","questions_hash":gate.question_hash([q]),"turns":[row]}
    assert gate.grade(run,[q],[])["retrieved_expected"]==expected


@pytest.mark.asyncio
@pytest.mark.parametrize("queries,answer", [
    (["quartz sapphire", "zircon lockers"], "At ten."),
    (["quartz sapphire", "rose bouquets", "tulip delivery"], "I can take a message."),
])
async def test_scoped_retry_uses_new_keywords_before_answer_or_abstention(tmp_path, queries, answer):
    from src.pipelines.base import LLMResponse

    source, question = inputs(tmp_path)

    class Script:
        async def reply(self, messages, schemas):
            previous = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            if previous and previous[-1]["status"] == "no_match":
                assert "three" in previous[-1]["retry"]
            if len(previous) == len(queries):
                return LLMResponse(text=answer)
            return LLMResponse(text="", tool_calls=[{
                "id": str(len(previous)), "name": "search_knowledge",
                "arguments": {"query": queries[len(previous)]}
            }])

    with gate.prepared(source, ["Desk"]) as (_, tool):
        row = await gate.turn(question, tool, Script())
    assert row["status"] == "ok" and row["answer"] == answer
    assert [lookup["query"] for lookup in row["lookups"]] == queries
