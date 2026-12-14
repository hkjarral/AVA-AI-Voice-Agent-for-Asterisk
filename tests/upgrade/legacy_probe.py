"""Test-side oracle for the unmodified engine. Uses its real route and persona readers."""
import ast
import asyncio
from contextlib import closing
import hashlib
import json
import os
import sys
import inspect
from pathlib import Path
import sqlite3
from textwrap import dedent

from src.core.agent_store import EngineAgentStore
from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.core.transport_orchestrator import TransportOrchestrator
from src.engine import Engine, logger
from src.pipelines.orchestrator import PipelineOrchestrator, PipelineOrchestratorError


class ObservedAgentStore(EngineAgentStore):
    """Observe the exact active row returned by the original selector SQL."""
    chosen = None

    def _conn(self):
        conn = super()._conn()
        def identify(cursor, fields):
            row = sqlite3.Row(cursor, fields)
            if {"slug", "display_name", "is_active"} <= set(row.keys()):
                self.chosen = (row["slug"], row["display_name"], row["source_file"])
            return row
        conn.row_factory = identify
        return conn


class Variables:
    asterisk_version = None

    def __init__(self):
        self.values = {}

    async def send_command(self, method, resource, *, params, **options):
        assert method == "GET" and resource.endswith("/variable")
        return {"value": self.values.get(params["variable"], "")}


class ProbeEngine(Engine):
    """Only persistence, call media IO and adapter connectivity are replaced."""
    async def _save_session(self, session, *, new=False, require_current=False):
        await self.session_store.upsert_call(session, require_current=require_current)

    async def _start_connection_audio(self, *args, **kwargs):
        pass

    async def _start_background_music(self, *args, **kwargs):
        pass

    async def _ensure_pipeline_runner(self, *args, **kwargs):
        pass

    async def _handle_pipeline_resolution_failure(self, session):
        session.context_resolution_error = "pipeline unavailable"


def baseline_pipeline_branch():
    tree = ast.parse(dedent(inspect.getsource(Engine._handle_caller_stasis_start_hybrid)))
    chains = [node for node in ast.walk(tree) if isinstance(node, ast.If)
              and ast.unparse(node.test) == "ai_provider_value" and any(
                  isinstance(x, ast.Assign) and ast.unparse(x.targets[0]) == "context_pipeline"
                  for x in node.orelse)]
    assert len(chains) == 1, "The original Stasis routing block moved"
    func = ast.parse("async def choose(self, session, caller_channel_id): pass").body[0]
    func.body = chains[0].orelse
    module = ast.fix_missing_locations(ast.Module(body=[func], type_ignores=[]))
    scope = {"logger":logger}
    exec(compile(module, "baseline-Stasis-default-branch", "exec"), scope)
    return scope["choose"]


ENGINE_HASH = "064d2bfc823fc0f19c95cffcb3051f6646d91fa4b9bb3cdce61cb189aa687c91"
OPENAI_HASH = "e25a99f457bd3e9afbed61c2e3905a424b62e08fa68da830879bd5019b506c3c"


def pinned_lines(path, digest, first, last, scope):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Published 7.7.4 source differs from the audited image")
    lines = data.decode().splitlines()
    exec(compile(dedent("\n".join(lines[first - 1:last])), str(path), "exec"), scope)


def observe(engine, session, row):
    from src import engine as runtime
    engine_path = Path(runtime.__file__)
    scope = dict(vars(runtime), self=engine, session=session, call_id=session.call_id)
    if row["pipeline"]:
        pipeline = engine.pipeline_orchestrator._build_resolution(
            session.call_id, row["pipeline"], engine.config.pipelines[row["pipeline"]])
        scope["pipeline"] = pipeline
        # v7.7.4 embeds these two blocks in the media loop. Execute its expressions
        # against the actual selected session, stopping before any adapter starts.
        pinned_lines(engine_path, ENGINE_HASH, 17533, 17588, scope)
        pinned_lines(engine_path, ENGINE_HASH, 17764, 17809, scope)
        if "error" in (scope["prompt_source"], scope["greeting_source"]):
            raise RuntimeError("Legacy pipeline persona could not be observed")
        prompt = scope["llm_options"].get("system_prompt")
    else:
        name = row["provider"]
        if engine.provider_kinds[name] != "openai_realtime":
            raise ValueError("The five rehearsed fixtures support only OpenAI Realtime or pipelines")
        instance = engine.provider_factories[name]()
        engine._apply_provider_overrides(instance, session)
        path = engine_path.parent / "providers" / "openai_realtime.py"
        scope.update(self=instance, session={}, audio_forcing_prefix="")
        pinned_lines(path, OPENAI_HASH, 1329, 1332, scope)
        pinned_lines(path, OPENAI_HASH, 1369, 1369, scope)
        prompt = scope["session"].get("instructions")
    return scope["greeting"] or None, hashlib.sha256(prompt.encode()).hexdigest() if prompt else None




async def engine_for(config, db_path):
    engine = ProbeEngine.__new__(ProbeEngine)
    engine.config = config
    engine.audio_gating_manager = engine.streaming_playback_manager = None
    engine.session_store = SessionStore()
    engine.providers, engine.provider_factories, engine.provider_kinds = {}, {}, {}
    engine.provider_alignment_issues = {}
    engine.transport_orchestrator = TransportOrchestrator(config.dict())
    engine.transport_orchestrator.agent_store = ObservedAgentStore(str(db_path))
    engine.ari_client = Variables()
    engine._call_providers = {}
    await engine._load_providers()
    # Exercise selection with inert media leaves. A bare golden file may omit
    # site-specific adapter credentials or depend on the local-ai container.
    from types import SimpleNamespace
    def media_leaf(key, options):
        return SimpleNamespace(component_key=key)
    bindings = {key:media_leaf for pipeline in config.pipelines.values()
                for key in (pipeline.stt,pipeline.llm,pipeline.tts)}
    engine.pipeline_orchestrator = PipelineOrchestrator(config,registry=bindings)
    engine.pipeline_orchestrator._registry.update(bindings)
    async def skip_connectivity(name, entry):
        return {"healthy":True}
    engine.pipeline_orchestrator._validate_pipeline_connectivity = skip_connectivity
    try:
        await engine.pipeline_orchestrator.start()
    except PipelineOrchestratorError:
        if engine.pipeline_orchestrator.enabled and not engine.providers:
            raise
    return engine


def selector_matrix(config, store, extra):
    rows = []
    if store.available():
        with closing(store._conn()) as db:
            rows = list(db.execute("SELECT slug, display_name FROM agents ORDER BY slug"))
    cases = [(None, None)]
    for slug, name in rows:
        cases.extend([("AI_AGENT", slug), ("AI_AGENT", name), ("AI_AGENT", slug.upper().replace("_","-")), ("AI_CONTEXT", name)])
    for name in sorted(config.contexts or {}):
        cases.append(("AI_CONTEXT", name))
        if not rows:
            cases.append(("AI_AGENT", name))
    for names in extra.values():
        for name in names:
            cases.extend([("AI_AGENT",name),("AI_CONTEXT",name)])
    return list(dict.fromkeys(cases))


async def inspect_routes(config, db_path, extra):
    choose = baseline_pipeline_branch()
    engine = await engine_for(config, db_path)
    store = engine.transport_orchestrator.agent_store
    results = []
    for index, (key, value) in enumerate(selector_matrix(config, store, extra)):
        store.chosen = None
        engine.ari_client.values = {key: value} if key else {}
        ident = f"snapshot-{index}"
        session = CallSession(call_id=ident, caller_channel_id=ident, provider_name=config.default_provider)
        await engine.session_store.upsert_call(session)
        await engine._resolve_audio_profile(session, ident)
        if not session.context_resolution_error:
            await choose(engine, session, ident)
        rejected = bool(session.context_resolution_error or getattr(session, 'pipeline_resolution_error', None))
        row = {"selector": key or "default", "selector_value": value,
               "agent": store.chosen[0] if store.chosen and not rejected else None,
               "provider": None if rejected or session.pipeline_name else session.provider_name,
               "pipeline": None if rejected else session.pipeline_name,
               "outcome": "rejected" if rejected else ("resolved" if key else "fallback_default")}
        if rejected:
            row.update(greeting=None, prompt_sha256=None)
        else:
            row["greeting"], row["prompt_sha256"] = observe(engine, session, row)
        results.append(row)
    return results

if __name__ == "__main__":
    from src.config import load_config
    from src.core.legacy_agent_migration import ensure_legacy_contexts_imported

    cfg = load_config("/app/project/config/ai-agent.yaml")
    ensure_legacy_contexts_imported(
        cfg.dict().get("contexts") or {}, contexts_for_hash=getattr(cfg, "_legacy_contexts_for_hash", None))
    matrix = asyncio.run(inspect_routes(cfg, os.environ["AGENTS_DB_PATH"], json.load(sys.stdin)))
    print("E1_RESULT=" + json.dumps(matrix))
