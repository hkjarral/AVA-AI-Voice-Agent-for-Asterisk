from dataclasses import replace

from services import chat_actions, chat_action_settings
from .test_apply import people


def test_calls_require_an_explicit_current_grant_even_for_admin(people):
    store, (owner, _, viewer) = people
    call = chat_actions.ACTIONS["call.place"]
    assert not call.default_enabled
    chat_action_settings.configure_action(
        call.name, True, expected=1, actor=owner.on_behalf_of
    )
    for actor in (owner, viewer, replace(owner, audience="counts", group_id="crew")):
        with store.transaction() as db:
            assert not chat_actions.permitted_in(db, actor, call, approve=True)
        assert not chat_actions.request(
            actor, actor.external_id, call.name, {"number": "7", "message": "Hello"}
        )
