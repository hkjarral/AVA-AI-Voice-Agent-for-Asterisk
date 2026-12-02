"""Core's stored restart outcome crosses the real optional-package decoder boundary."""
from pathlib import Path
import sys

BACKEND = Path(__file__).resolve().parents[1] / 'admin_ui' / 'backend'
sys.path.insert(0, str(BACKEND))

from admin_ui.backend.tests.chat.test_apply import people
from admin_ui.backend.tests.chat.test_call_native_controls import call_card
from admin_ui.backend.tests.chat.test_call_boot_notice import _restart, _cmd, REFUSAL
from services import chat_action_dispatch as dispatch
from ava_bot.channels.action_result import decode


def test_authorized_stored_call_refusal_decodes_in_the_real_package(call_card, monkeypatch):
    store, owner, job, proof = _restart(call_card, monkeypatch)
    with store.transaction() as db:
        claim = dispatch.notice_exchange(db, store, _cmd(owner, op='claim', handle=proof['id']))
        attempt = dispatch.notice_exchange(db, store, _cmd(owner, op='attempt', receipt=claim['receipt']))
        decoded = decode(attempt['card'])
        assert decoded.kind == 'action_result'
        assert decoded.fields == (('Action', 'Place an outbound call'), ('Status', REFUSAL))
        assert attempt['destination'] == owner.external_id
        assert attempt['destination_kind'] == 'direct'
        assert 'text' not in attempt
        assert job['job_id'] not in str(attempt['card'])
