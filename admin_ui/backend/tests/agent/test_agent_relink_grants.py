"""An administrator's chat actions follow the account across a relink; People shows them per person."""
from contextlib import closing

from api.agent_gateway import _authority
from services import agent_turns, bot_control, chat_action_settings, chat_actions, chat_authority, chat_links, chat_memory

from chat.installations import source


class _Admin:
    id = "fixture-admin"
    name = "fixture-admin"


def _switch_all_on():
    for row in chat_action_settings.read()["actions"]:
        if row["editable"] and not row["enabled"]:
            chat_action_settings.configure_action(row["name"], True, expected=row["version"], actor=_Admin())


def _offers(person, room):
    authority, _ = _authority(person, room)
    return [a["name"] for a in authority["actions_available"]], [a["name"] for a in authority["actions_off"]]


def _relink(store, account, external_id):
    """Unlink, reinstall the bot (a new installation generation) and link again with a fresh code."""
    chat_links.remove_link(chat_links.list_links(account.id)[0]["id"])
    with closing(store._connect()) as db:
        generation = db.execute("SELECT generation FROM bot_install").fetchone()[0]
    settings = bot_control.configure({"expected": generation, "enabled": True,
                                      "telegram_token": "123456789:offline_test_token_material"}, actor="fixture")
    bot_control.control({"op": "connected", "api_version": 2, "channel": "telegram", "install_id": settings["install_id"],
                         "generation": settings["generation"], "bot_id": "123456789"})
    assert chat_links.redeem("telegram", external_id, chat_links.issue(account.id, "telegram")["code"], **source())
    person = chat_authority.resolve("telegram", external_id, **source())
    return person, chat_memory.snapshot(person, external_id).epoch


def test_a_relinked_administrator_keeps_the_same_actions(chat_site):
    store, operator, person, _ = chat_site
    _switch_all_on()
    before = _offers(person, "desk")
    assert "service.restart" in before[0] and "proposal.apply" in before[0]
    fresh, room = _relink(store, operator, "desk")
    assert not chat_authority.current(person) and chat_authority.current(fresh)
    assert _offers(fresh, "desk") == before
    # The same through an admitted agent turn, as /context computes it.
    turn = agent_turns.admit_turn(fresh, room, "after-relink").turn
    _, actor = agent_turns.resolve(turn.turn_id, turn.investigation, turn.conversation_epoch)
    assert _offers(actor, turn.room) == before


def test_a_viewer_gets_no_actions(chat_site):
    store, _, _, _ = chat_site
    _switch_all_on()
    viewer = store.create("front-viewer", "fixture-password", "viewer", ())
    assert chat_links.redeem("telegram", "viewer", chat_links.issue(viewer.id, "telegram")["code"], **source())
    person = chat_authority.resolve("telegram", "viewer", **source())
    assert _offers(person, "viewer") == ([], [])


def test_undo_and_the_switch_defaults_are_reported_truthfully(chat_site):
    _, _, person, _ = chat_site
    available, off = _offers(person, "desk")
    # Every operational action ships switched off; Undo is on but offered only right after a change.
    assert available == ["proposal.apply"] and "service.restart" in off and "proposal.undo" not in off


def test_people_lists_what_each_linked_chat_can_propose(chat_site):
    from api import chat as chat_api
    _switch_all_on()
    titles = chat_api.all_links()[0]["chat_actions"]
    assert chat_actions.ACTIONS["service.restart"].title in titles and "Apply a proposed change" in titles
    assert "Undo your own applied change" not in titles
