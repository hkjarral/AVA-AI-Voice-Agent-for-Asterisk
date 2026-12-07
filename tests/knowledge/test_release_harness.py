"""All vaults, questions, model replies and credentials below are invented fixtures."""

import json
from types import SimpleNamespace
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
        assert refused["status"] == "incomplete" and refused["failure"]["class"] == "invalid_tool_request" and not refused["lookups"]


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
async def test_failed_turn_is_recorded_and_later_questions_continue(tmp_path):
    source, q = inputs(tmp_path)
    other = gate.Question("other", "Another fixture?", None, None)
    class Broken:
        calls = 0
        async def reply(self, messages, schemas):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("invented sensitive provider reply")
            return SimpleNamespace(text="Unknown.",tool_calls=[],metadata={})
    model = Broken()
    path = tmp_path / "turns.jsonl"
    await gate.record_run("google", "fixture", model, source, [q, other], ["Desk"], [], path)
    first, second = gate.read_run(path)["turns"]
    assert model.calls == 2 and first["status"] == "incomplete" and second["status"] == "ok"
    assert first["failure"]["class"] == "RuntimeError"
    assert "sensitive provider reply" not in path.read_text()


@pytest.mark.asyncio
async def test_transient_retries_share_the_turn_budget_and_first_google_503_stops(tmp_path,monkeypatch):
    source,q = inputs(tmp_path)
    async def no_wait(_): pass
    monkeypatch.setattr(gate,"_backoff",no_wait)
    class Unavailable:
        calls = 0
        async def reply(self, messages, schemas):
            self.calls += 1
            raise gate.ProviderFailure("http_error", status=503, body_class="UNAVAILABLE",
                                       stop=self.stop)
    for fatal in (False, True):
        model = Unavailable()
        model.stop = fatal
        path = tmp_path / f"case-{fatal}.jsonl"
        if fatal:
            with pytest.raises(gate.RunStopped):
                await gate.record_run("google","fixture",model,source,[q],["Desk"],[],path)
            assert model.calls == 4 and '"body_class": "UNAVAILABLE"' in path.read_text()
        else:
            await gate.record_run("openai","fixture",model,source,[q],["Desk"],[],path)
            turn = gate.read_run(path)["turns"][0]
            assert turn["status"] == "incomplete" and model.calls == 4
            assert turn["failure"]["status"] == 503 and len(turn["errors"]) == 4


@pytest.mark.parametrize("missing,void", [(6,False),(7,True)])
def test_frozen_incomplete_scoring_skips_unknowns_and_counts_answerable_misses(missing,void):
    qs = [gate.Question(str(i),f"fixture {i}", None if i==0 else "f.md", None if i==0 else "f") for i in range(122)]
    rows = [{"id":q.id,"question":q.text,"elapsed_ms":1,"status":"incomplete" if i<missing else "ok",
             "answer":None if i<missing else "fixture","lookups":[{"lookup_ms":1,"result":{"passages":[{"note":"f.md","section":"f"}]}}]}
            for i,q in enumerate(qs)]
    run={"provider":"google","model":"fixture","rubric":gate.RUBRIC,"vault_hash":"v","questions_hash":gate.question_hash(qs),"turns":rows}
    report=gate.grade(run,qs,[])
    assert report["void"] is void and report["incomplete"] == missing
    assert report["retrieved_expected"] == 122-missing and report["answerable"] == 121
    assert report["unanswerable"] == 1 and report["graded_unanswerable"] == 0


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


@pytest.mark.parametrize(("body","expected"), [
    (b"<html>temporarily unavailable</html>", "invalid_json"),
    (b'{"error":{"status":"UNAVAILABLE","message":"do not retain this"}}', "UNAVAILABLE"),
    (b'{"choices":[{"message":{"refusal":"do not retain this"}}]}', "refusal"),
    (b'{"choices":[{"message":{"tool_calls":[{"function":{"arguments":"not-json"}}]}}]}', "malformed_tool_call"),
    (b'{"candidates":[{"finishReason":"MAX_TOKENS"}]}', "output_limited"),
])
def test_private_failures_record_body_class_without_provider_text(body, expected):
    from tests.knowledge.provider_diagnostics import classify
    assert classify(body) == expected


@pytest.mark.asyncio
async def test_real_google_adapter_first_503_preserves_status_and_error_class(tmp_path,monkeypatch):
    waits = []
    async def backoff(seconds): waits.append(seconds)
    monkeypatch.setattr(gate,"_backoff",backoff)
    source, q = inputs(tmp_path)
    class Response:
        status = 503
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        @property
        def content(self): return self
        async def iter_chunked(self,n):
            yield b'{"error":{"status":"UNAVAILABLE","message":"private upstream diagnostic"}}'
    class Session:
        closed = False
        def post(self,*args,**kwargs): return Response()
        async def close(self): self.closed = True
    model = gate.TypedProvider("google","fixture","fictional",session_factory=Session)
    out = tmp_path/"stopped.jsonl"
    with pytest.raises(gate.RunStopped):
        await gate.record_run("google","fixture",model,source,[q],["Desk"],[],out)
    assert model.requests == 4 and waits == [1,2,4]
    text = out.read_text()
    row = json.loads(text.splitlines()[1])["turn"]
    assert row["failure"] == {"class":"http_error","status":503,"body_class":"UNAVAILABLE"}
    assert "private upstream diagnostic" not in text


@pytest.mark.asyncio
async def test_startup_deadline_stops_google_before_question_two(tmp_path, monkeypatch):
    import asyncio
    source, question = inputs(tmp_path)
    model = gate.TypedProvider("google", "fixture", "fictional")
    waits = []
    async def unavailable(messages, schemas):
        waits.append(True)
        raise TimeoutError
    async def pause(_):
        await asyncio.sleep(1)
    timeout = asyncio.timeout
    monkeypatch.setattr(gate.asyncio, "timeout", lambda _: timeout(0.02))
    monkeypatch.setattr(model, "reply", unavailable)
    monkeypatch.setattr(gate, "_backoff", pause)
    with pytest.raises(gate.RunStopped):
        await gate.record_run("google", "fixture", model, source, [question,question],
                              ["Desk"], [], tmp_path/"deadline.jsonl")
    assert waits == [True]


@pytest.mark.asyncio
async def test_google_rate_limit_receipt_only_keeps_quota_and_retry_fields(tmp_path, monkeypatch):
    source, question = inputs(tmp_path)
    violation = {"quotaMetric":"generativelanguage.googleapis.com/generate_content_free_tier_requests",
                 "quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier",
                 "quotaValue":"20", "quotaDimensions":{"model":"fixture", "project":"private-project"}}
    body = {"error":{"status":"RESOURCE_EXHAUSTED", "message":"private provider detail",
                     "details":[{"@type":"type.googleapis.com/google.rpc.QuotaFailure",
                                 "violations":[violation,{"quotaMetric":"secret-metric","quotaId":"private-project"}]},
                                {"@type":"type.googleapis.com/google.rpc.RetryInfo","retryDelay":"3.5s"}]}}
    class Response:
        status = 429
        headers = {"Retry-After":"6","X-Debug":"private-header"}
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        @property
        def content(self): return self
        async def iter_chunked(self,n): yield json.dumps(body).encode()
    class Session:
        closed = False
        def post(self,*args,**kwargs): return Response()
        async def close(self): self.closed=True
    waits=[]
    async def wait(seconds): waits.append(seconds)
    monkeypatch.setattr(gate,"_backoff",wait)
    model = gate.TypedProvider("google","fixture","invented-key",session_factory=Session)
    path = tmp_path/"quota.jsonl"
    with pytest.raises(gate.RunStopped):
        await gate.record_run("google","fixture",model,source,[question],["Desk"],[],path)
    receipt=path.read_text()
    failure=json.loads(receipt.splitlines()[1])["turn"]["failure"]
    assert failure["quota"] == [{"metric":violation["quotaMetric"], "limit_id":violation["quotaId"], "limit":20}]
    assert failure["retry_info_seconds"] == 3.5 and failure["retry_after_seconds"] == 6
    assert waits == [6,6,6]
    assert all(word not in receipt for word in ("private-project","secret-metric","private provider detail","private-header"))
