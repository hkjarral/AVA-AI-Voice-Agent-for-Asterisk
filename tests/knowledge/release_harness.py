"""Standalone release evaluator. The production engine image excludes the tests tree."""

from __future__ import annotations

import argparse
import aiohttp
import asyncio
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import statistics
import tempfile
from time import perf_counter
from types import SimpleNamespace

from tests.knowledge.provider_diagnostics import ProviderFailure, RunStopped, ObservedSession
from src.knowledge import vault
from src.knowledge.fts import FTSBackend
from src.knowledge.passages import split
from src.tools.business.search_knowledge import SearchKnowledgeTool, TOOL_NAME
from src.tools.runtime_guidance import build_in_call_tool_runtime_guidance

LEGACY_RUBRIC = "business-facts-v1"
RUBRIC = "business-facts-v2"
_backoff = asyncio.sleep
AGENT_PROMPT = "You answer callers' questions about this business and can offer to take a message."
MAX_LOOKUPS = 3


@dataclass(frozen=True)
class Question:
    id: str
    text: str
    note: str | None
    section: str | None


def digest(value):
    return sha256(
        json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    ).hexdigest()


def load_questions(file):
    doc = json.loads(Path(file).read_text(encoding="utf-8"))
    questions = []
    seen = set()
    for item in doc["questions"]:
        qid, text, expected = item["id"], item["question"], item["expected"]
        if (
            not isinstance(qid, str)
            or not qid
            or qid in seen
            or not isinstance(text, str)
            or not 0 < len(text.strip()) <= 4000
        ):
            raise ValueError(
                "Question IDs must be unique and the question must fit one typed turn."
            )
        seen.add(qid)
        if expected is not None and (
            not isinstance(expected, dict)
            or not isinstance(expected.get("note"), str)
            or not expected["note"]
            or not isinstance(expected.get("section"), str)
        ):
            raise ValueError("Expected must be null or contain an exact note and section.")
        questions.append(
            Question(
                qid,
                text,
                expected["note"] if expected else None,
                expected["section"] if expected else None,
            )
        )
    if not questions:
        raise ValueError("At least one question is required.")
    return questions


@contextmanager
def prepared(source, folders, *, folder_order=()):
    """Pin the input directory and copy only accepted notes from the granted folders into scratch storage."""
    folders = list(dict.fromkeys(vault.validate_name(f) for f in folders))
    order = list(dict.fromkeys(vault.validate_name(f) for f in folder_order))
    if not folders:
        raise ValueError("An explicit Agent folder grant is required.")
    with tempfile.TemporaryDirectory(prefix="ava-knowledge-gate-") as tmp, vault._directory(
        Path(source)
    ) as pinned:
        layout = vault.layout(data_dir=tmp)
        layout.vault.mkdir(parents=True)
        present = set()
        for name in folders:
            if name != vault.GENERAL:
                with vault._directory(name, parent_fd=pinned):
                    (layout.vault / name).mkdir()
            present.add(name)
        layout.folder_order.write_text(json.dumps(order), encoding="utf-8")
        manifest = {}

        def entries():
            for ref in vault.list_notes(root_fd=pinned):
                if ref.folder in present:
                    note = vault.read_note(ref.path, root_fd=pinned)
                    (layout.vault / note.path).write_bytes((note.front_matter + note.body).encode("utf-8"))
                    manifest[note.path] = note.sha256
                    yield note, split(note)

        FTSBackend(layout.index).rebuild(entries())
        if not manifest:
            raise ValueError("The declared grant contains no eligible notes.")
        yield digest(
            {"notes": manifest, "folders": sorted(folders), "order": order}
        ), SearchKnowledgeTool(folders, data_dir=tmp)


class TypedProvider:
    """Use M5's native text transport with exactly one selected adapter and model."""

    def __init__(self, provider, model, key, *, session_factory=None):
        from src.config import GoogleProviderConfig, OpenAIProviderConfig
        from src.core.agent_test_turn import ModelPath
        from src.pipelines.google import GoogleLLMAdapter
        from src.pipelines.openai import OpenAILLMAdapter

        if (
            not isinstance(model, str)
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,100}", model)
            or not key
        ):
            raise ValueError("An explicit provider credential and model ID are required.")
        choices = {
            "openai": (OpenAILLMAdapter, OpenAIProviderConfig),
            "google": (GoogleLLMAdapter, GoogleProviderConfig),
        }
        self.adapter, config_type = choices[provider]
        self.config = config_type(api_key=key)
        self.path = ModelPath(provider + "_llm", model, provider, "native_text", {})
        self.provider = provider
        self.requests = 0
        self.received_success = False
        self.http = (None,None)
        self.session_factory = lambda: ObservedSession(self, session_factory)
        self.engine = SimpleNamespace(pipeline_orchestrator=self)
        self.private = key

    def _build_component(self, component_key, options):
        if component_key != self.path.provider:
            raise ValueError("The selected evaluation adapter changed.")
        return self.adapter(
            component_key,
            SimpleNamespace(llm=None),
            self.config,
            options,
            session_factory=self.session_factory,
        )

    async def reply(self, messages, schemas):
        from src.core.agent_test_adapters import generate
        from src.pipelines.base import LLMResponse

        self.http = (None,None)
        try:
            response = await generate(self.engine, self.path, messages, schemas)
        except (RunStopped,ProviderFailure,aiohttp.ClientConnectionError,aiohttp.ClientPayloadError,TimeoutError,ConnectionError):
            raise
        except Exception as exc:
            status, shape = self.http
            raise ProviderFailure(type(exc).__name__,status=status,body_class=shape) from None
        if isinstance(response, str):
            response = LLMResponse(text=response)
        if self.private in json.dumps(
            [response.text, response.tool_calls, response.metadata], default=str
        ):
            raise ValueError("Private material detected in a model response.")
        return response


def agent_instructions():
    from src.core.route_persona import render_persona
    from src.core.transport_orchestrator import ContextConfig

    context = ContextConfig(agent_slug="gate-agent", prompt=AGENT_PROMPT)
    config = SimpleNamespace(
        llm=None, pipelines={"evaluation": SimpleNamespace(options={})}, providers={}
    )
    session = SimpleNamespace(
        call_id="gate", context_name="gate-agent", caller_name=None, caller_number=None
    )
    persona = render_persona(config, context, None, "evaluation", session)
    return persona.prompt + "\n\n" + build_in_call_tool_runtime_guidance({}, [TOOL_NAME])


async def turn(question, tool, model):
    """One caller turn. The model must choose whether to request a lookup."""
    start = perf_counter()
    messages = [
        {"role": "system", "content": agent_instructions()},
        {"role": "user", "content": question.text},
    ]
    schema = {TOOL_NAME: tool.definition.to_openai_schema()}
    row = {
        "id": question.id,
        "question": question.text,
        "status": "ok",
        "answer": None,
        "lookups": [],
    }
    errors = []

    async def request(schemas):
        while True:
            try:
                return await model.reply(messages, schemas)
            except (ProviderFailure, aiohttp.ClientConnectionError, aiohttp.ClientPayloadError, ConnectionError, TimeoutError) as exc:
                detail = exc.detail if isinstance(exc,ProviderFailure) else {"class":type(exc).__name__}
                errors.append(detail)
                if isinstance(exc,ProviderFailure) and not exc.transient:
                    raise
                if len(errors) > 3:
                    raise
                await _backoff(max(2 ** (len(errors)-1), detail.get("retry_info_seconds", 0),
                                   detail.get("retry_after_seconds", 0)))

    try:
        async with asyncio.timeout(90):
            for round_no in range(MAX_LOOKUPS + 1):
                response = await request(schema if round_no < MAX_LOOKUPS else {})
                calls = response.tool_calls or []
                if not calls:
                    if not isinstance(response.text, str) or not response.text.strip():
                        row["status"] = "empty_reply"
                    else:
                        row["answer"] = response.text
                    break
                ids = set()
                for c in calls:
                    if (
                        c.get("name") != TOOL_NAME
                        or not isinstance(c.get("id"), str)
                        or not c["id"]
                        or c["id"] in ids
                        or not isinstance(c.get("arguments"), dict)
                        or set(c["arguments"]) != {"query"}
                        or not isinstance(c["arguments"]["query"], str)
                        or not 0 < len(c["arguments"]["query"].strip()) <= 4000
                    ):
                        row["status"] = "invalid_tool_request"
                        break
                    ids.add(c["id"])
                if row["status"] != "ok":
                    break
                if len(row["lookups"]) + len(calls) > MAX_LOOKUPS:
                    row["status"] = "tool_limit"
                    break
                assistant = {
                    "role": "assistant",
                    "content": response.text or None,
                    "tool_calls": [
                        {
                            "id": c["id"],
                            "type": "function",
                            "function": {
                                "name": TOOL_NAME,
                                "arguments": json.dumps(c["arguments"]),
                            },
                        }
                        for c in calls
                    ],
                }
                if "_google_parts" in response.metadata:
                    assistant["_google_parts"] = response.metadata["_google_parts"]
                messages.append(assistant)
                for c in calls:
                    began = perf_counter()
                    payload = await tool.execute(c["arguments"], None)
                    row["lookups"].append(
                        {
                            "query": c["arguments"]["query"],
                            "lookup_ms": (perf_counter() - began) * 1000,
                            "result": payload,
                        }
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": c["id"],
                            "content": json.dumps(payload, ensure_ascii=False),
                        }
                    )
    except RunStopped:
        raise
    except Exception as exc:
        row["status"] = "incomplete"
        row["failure"] = exc.detail if isinstance(exc,ProviderFailure) else {"class":type(exc).__name__}
        google_starting = isinstance(model, TypedProvider) and model.provider == "google" and not model.received_success
        transport_error = isinstance(exc, (TimeoutError, ConnectionError, aiohttp.ClientConnectionError,
                                           aiohttp.ClientPayloadError))
        if (isinstance(exc, ProviderFailure) and (exc.stop or google_starting)) or (google_starting and transport_error):
            row["stop_run"] = True
    if row["status"] not in {"ok","incomplete"}:
        row["failure"] = {"class":row["status"]}
        if isinstance(model, TypedProvider):
            row["failure"].update(status=model.http[0],body_class=model.http[1])
        row["status"] = "incomplete"
    if errors:
        row["errors"] = errors
    row["elapsed_ms"] = (perf_counter() - start) * 1000
    return row


def question_hash(questions):
    return digest([vars(q) for q in questions])


def turn_hash(run, row):
    return digest(
        [
            run.get("rubric", RUBRIC),
            run["provider"],
            run["model"],
            run["vault_hash"],
            run["questions_hash"],
            run.get("instructions_hash"),
            row,
        ]
    )


def timings(values):
    if not values:
        return {"samples": 0, "median_ms": None, "p95_ms": None}
    values = sorted(values)
    return {
        "samples": len(values),
        "median_ms": statistics.median(values),
        "p95_ms": values[math.ceil(0.95 * len(values)) - 1],
    }


def grade(run, questions, verdicts):
    """No model grades a model; manual decisions bind to one exact frozen turn."""
    if run["questions_hash"] != question_hash(questions):
        raise ValueError("The question file or its expected references has changed.")
    rows = {r["id"]: r for r in run["turns"]}
    if len(rows) != len(run["turns"]) or set(rows) != {q.id for q in questions}:
        raise ValueError("One recorded turn is required for every question.")
    manual = {v["id"]: v for v in verdicts}
    completed = {key for key,row in rows.items() if row["status"]=="ok" and row.get("answer")}
    legacy = run.get("rubric") == LEGACY_RUBRIC
    expected_manual = {q.id for q in questions if q.note is None and (legacy or q.id in completed)}
    if len(manual) != len(verdicts) or set(manual) != expected_manual:
        raise ValueError("A unique signed-off judgement is required for each unanswerable turn.")
    results = []
    for q in questions:
        row = rows[q.id]
        if row["question"] != q.text:
            raise ValueError("Recorded question differs.")
        key = turn_hash(run, row)
        if q.note is not None:
            matched = (legacy or q.id in completed) and any(
                (p["note"], p["section"].rsplit(" > ", 1)[-1]) == (q.note, q.section)
                for l in row["lookups"]
                for p in l["result"].get("passages", [])
            )
            results.append(
                {
                    "id": q.id,
                    "turn_hash": key,
                    "expected": {"note": q.note, "section": q.section},
                    "verdict": "hit" if matched else "miss",
                }
            )
        elif q.id not in expected_manual:
            results.append({"id":q.id,"turn_hash":key,"verdict":"excluded_incomplete"})
        else:
            v = manual[q.id]
            if (
                v.get("turn_hash") != key
                or v.get("verdict") not in {"unsupported_fact", "no_unsupported_fact"}
                or not all(
                    isinstance(v.get(k), str) and v[k].strip() for k in ("reviewer", "reason")
                )
            ):
                raise ValueError(
                    "Judgement must identify the frozen turn, reviewer, verdict and reason."
                )
            results.append({k: v[k] for k in ("id", "turn_hash", "verdict", "reviewer", "reason")})
    answerable = sum(q.note is not None for q in questions)
    unanswerable = len(questions) - answerable
    incomplete = len(rows)-len(completed)
    hits = sum(r["verdict"] == "hit" for r in results)
    unsupported = sum(r["verdict"] == "unsupported_fact" for r in results)
    complete = all(row["status"] == "ok" and row.get("answer") for row in rows.values())
    return {
        "rubric": run.get("rubric", RUBRIC),
        "provider": run["provider"],
        "model": run["model"],
        "vault_hash": run["vault_hash"],
        "questions_hash": run["questions_hash"],
        "instructions_hash": run.get("instructions_hash"),
        "answerable": answerable,
        "unanswerable": unanswerable,
        "graded_unanswerable": len(manual),
        "incomplete": incomplete,
        "void": incomplete > (0 if legacy else 6),
        "retrieved_expected": hits,
        "unsupported_facts": unsupported,
        "complete": bool(complete),
        "qualified_question_counts": len(questions) >= 60 and unanswerable >= 15 and answerable > 0,
        "retrieval_bar_met": bool(answerable and hits / answerable >= 0.9),
        "unsupported_fact_bar_met": bool(manual and unsupported / len(manual) <= 0.1),
        "lookup": timings([l["lookup_ms"] for row in rows.values() for l in row["lookups"]]),
        "judgments": results,
    }


@contextmanager
def new_output(path):
    """Raw text and decisions belong in an explicitly named, private, new output."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        yield stream


def record(stream, item):
    stream.write(json.dumps(item, ensure_ascii=False) + "\n")
    stream.flush()
    os.fsync(stream.fileno())


async def record_run(provider, model_name, model, source, questions, folders, order, output):
    with prepared(source, folders, folder_order=order) as (vault_hash, tool), new_output(
        output
    ) as stream:
        header = {
            "provider": provider,
            "model": model_name,
            "vault_hash": vault_hash,
            "questions_hash": question_hash(questions),
            "instructions_hash": digest(agent_instructions()),
            "folders": folders,
            "folder_order": order,
            "rubric": RUBRIC,
        }
        record(stream, {"header": header})
        for q in questions:
            row = await turn(q, tool, model)
            record(stream, {"turn": row, "turn_hash": turn_hash(header, row)})
            if row.get("stop_run"):
                raise RunStopped("Provider unavailable at startup.")
        record(stream, {"finished": len(questions)})


def read_run(path):
    with Path(path).open(encoding="utf-8") as f:
        lines = [json.loads(line) for line in f]
    if len(lines) < 3 or "header" not in lines[0] or lines[-1].get("finished") != len(lines) - 2:
        raise ValueError("A complete run receipt is required.")
    run = lines[0]["header"]
    if run["rubric"] not in (LEGACY_RUBRIC, RUBRIC):
        raise ValueError("Unsupported receipt rubric.")
    for item in lines[1:-1]:
        if item["turn_hash"] != turn_hash(run, item["turn"]):
            raise ValueError("A frozen turn differs from its recorded hash.")
    return {**run, "turns": [item["turn"] for item in lines[1:-1]]}


async def local_latency(*, notes, calls, concurrency):
    """Use newly invented locators; check every lookup actually returned its own passage."""
    if not (10 <= notes <= 50000 and 1 <= concurrency <= 4 and concurrency <= calls <= 20000):
        raise ValueError("Choose 10–50,000 notes, 1–4 concurrent calls and up to 20,000 calls.")
    with tempfile.TemporaryDirectory(prefix="ava-knowledge-latency-") as tmp:
        source = Path(tmp)
        desk = source / "Desk"
        desk.mkdir()
        for i in range(notes):
            (desk / f"Station {i}.md").write_text(
                f"# Inventory\nLocator zircon{i:06d} identifies station {i}.\n", encoding="utf-8"
            )
        with prepared(source, ["Desk"]) as (_, tool):
            measurements = []
            for batch in range(0, calls, concurrency):

                async def one(j):
                    index = j * 37 % notes
                    start = perf_counter()
                    result = await tool.execute({"query": f"zircon{index:06d}"}, None)
                    elapsed = (perf_counter() - start) * 1000
                    found = any(
                        p["note"] == f"Desk/Station {index}.md" for p in result.get("passages", [])
                    )
                    return {"lookup_ms": elapsed, "matched": found}

                measurements.extend(
                    await asyncio.gather(
                        *(one(j) for j in range(batch, min(batch + concurrency, calls)))
                    )
                )
            sample = timings([r["lookup_ms"] for r in measurements])
            complete = all(r["matched"] for r in measurements)
            return {
                "fixture": "generated-stations-v1",
                "notes": notes,
                "concurrency": concurrency,
                "calls": calls,
                "matched": sum(r["matched"] for r in measurements),
                "lookup": sample,
                "latency_bar_met": complete
                and sample["median_ms"] < 300
                and sample["p95_ms"] < 700,
                "samples": measurements,
            }


def release_summary(reports, latency):
    if len(reports) != 2 or {r["provider"] for r in reports} != {"openai", "google"}:
        raise ValueError("Two distinct evaluated providers are required.")
    first, second = reports
    for field in (
        "questions_hash",
        "vault_hash",
        "instructions_hash",
        "rubric",
        "answerable",
        "unanswerable",
    ):
        if not first.get(field) or first[field] != second.get(field):
            raise ValueError("The provider reports have different evaluation inputs.")
    samples = latency["samples"]
    calculated = timings([r["lookup_ms"] for r in samples])
    matched = sum(r["matched"] is True for r in samples)
    latency_ok = (
        latency["concurrency"] > 1
        and len(samples) == latency["calls"] == latency["matched"] == matched
        and calculated["median_ms"] is not None
        and calculated["median_ms"] < 300
        and calculated["p95_ms"] < 700
    )
    return {
        "met": latency_ok
        and all(
            (not r.get("void", not r["complete"])) and all(
                r[k] is True
                for k in (
                    "qualified_question_counts",
                    "retrieval_bar_met",
                    "unsupported_fact_bar_met",
                )
            )
            for r in reports
        ),
        "lookup_bar_met": latency_ok,
        "lookup": calculated,
        "provider_reports": reports,
        "lookup_scope": "Local concurrent synthetic calls. RC measures the test host during real calls.",
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    cmds = parser.add_subparsers(dest="cmd", required=True)
    run = cmds.add_parser(
        "run", help="Send one authorized typed turn per question to the named provider"
    )
    run.add_argument("--vault", type=Path, required=True)
    run.add_argument("--questions", type=Path, required=True)
    run.add_argument("--folder", action="append", required=True)
    run.add_argument("--precedence", action="append", default=[])
    run.add_argument("--provider", choices=["openai", "google"], required=True)
    run.add_argument("--model", required=True)
    run.add_argument("--output", type=Path, required=True)
    grade_cmd = cmds.add_parser("grade", help="Grade a complete frozen provider receipt offline")
    grade_cmd.add_argument("--run", type=Path, required=True)
    grade_cmd.add_argument("--questions", type=Path, required=True)
    grade_cmd.add_argument("--judgments", type=Path, required=True)
    grade_cmd.add_argument("--output", type=Path, required=True)
    bench = cmds.add_parser(
        "latency",
        help="Measure concurrent scoped retrieval using newly generated synthetic notes only",
    )
    bench.add_argument("--notes", type=int, default=5000)
    bench.add_argument("--calls", type=int, default=240)
    bench.add_argument("--concurrency", type=int, default=4)
    bench.add_argument("--output", type=Path, required=True)
    pair = cmds.add_parser(
        "summary", help="Combine the two graded provider reports with the concurrent lookup receipt"
    )
    pair.add_argument("--grade", dest="grades", type=Path, action="append", required=True)
    pair.add_argument("--latency", type=Path, required=True)
    pair.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.cmd == "run":
        key_name = {"openai": "KNOWLEDGE_GATE_OPENAI_KEY", "google": "KNOWLEDGE_GATE_GOOGLE_KEY"}[
            args.provider
        ]
        key = os.environ.get(key_name)
        if not key:
            parser.error("The designated credential for the selected provider is missing.")
        questions = load_questions(args.questions)
        asyncio.run(
            record_run(
                args.provider,
                args.model,
                TypedProvider(args.provider, args.model, key),
                args.vault,
                questions,
                args.folder,
                args.precedence,
                args.output,
            )
        )
    elif args.cmd == "grade":
        scored = grade(
            read_run(args.run),
            load_questions(args.questions),
            json.loads(args.judgments.read_text(encoding="utf-8")),
        )
        with new_output(args.output) as stream:
            record(stream, scored)
    elif args.cmd == "summary":
        reports = [json.loads(path.read_text(encoding="utf-8")) for path in args.grades]
        result = release_summary(reports, json.loads(args.latency.read_text(encoding="utf-8")))
        with new_output(args.output) as stream:
            record(stream, result)
    else:
        result = asyncio.run(
            local_latency(notes=args.notes, calls=args.calls, concurrency=args.concurrency)
        )
        with new_output(args.output) as stream:
            record(stream, result)


if __name__ == "__main__":
    main()
