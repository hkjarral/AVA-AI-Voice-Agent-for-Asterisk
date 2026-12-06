"""Run the provider development guide's event callback through the engine."""
import inspect
from pathlib import Path
from textwrap import dedent

import pytest

from src.core.models import CallSession
from src.core.session_store import SessionStore
from src.engine import Engine


class ExampleTranscriber:
    def __init__(self, on_event):
        self.on_event = on_event

    async def on_recognition(self, call_id, text, *, final):
        await self.on_event({
            "type": "Transcript",
            "role": "user",
            "call_id": call_id,
            "text": text,
            "is_final": final,
        })


@pytest.mark.asyncio
async def test_documented_provider_callback_records_only_the_first_final_result():
    guide = Path(__file__).resolve().parents[1] / "docs/contributing/provider-development.md"
    assert dedent(inspect.getsource(ExampleTranscriber.on_recognition)).strip() in guide.read_text()
    engine = Engine.__new__(Engine)
    engine.session_store = SessionStore()
    engine.conversation_coordinator = None
    session = CallSession("fixture-call", "fixture-call")
    await engine._save_session(session, new=True)
    adapter = ExampleTranscriber(engine.on_provider_event)
    await adapter.on_recognition(session.call_id, "partial", final=False)
    event = "user_transcript_first_final"
    assert event not in session.stage_events.to_dict()["events"]
    await adapter.on_recognition(session.call_id, "synthetic first", final=True)
    observation = session.stage_events.to_dict()["events"][event]
    await adapter.on_recognition(session.call_id, "synthetic second", final=True)
    assert session.stage_events.to_dict()["events"][event] == observation
    assert observation["source"] == "provider" and observation["detail"] is None
