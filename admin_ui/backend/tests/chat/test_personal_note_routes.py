import pytest

from .test_link_routes import site


def test_an_account_can_list_and_remove_only_its_own_notes(site, monkeypatch):
    from services import chat_memory

    client, who, actors = site
    notes = {actors["viewer"].id: [{"id": 3, "text": "Check Thursday pickups"}],
             actors["admin"].id: [{"id": 8, "text": "Friday dispatch meeting"}]}
    monkeypatch.setattr(chat_memory, "notes_for_account", lambda owner: notes[owner])

    def delete(owner, number):
        found = any(note["id"] == number for note in notes[owner])
        notes[owner] = [note for note in notes[owner] if note["id"] != number]
        return found

    monkeypatch.setattr(chat_memory, "delete_account_note", delete)
    path = "/api/chat/me/notes"
    response = client.get(path)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == notes[actors["viewer"].id]
    who[0] = "admin"
    assert client.delete(path + "/3").status_code == 404
    who[0] = "viewer"
    assert client.delete(path + "/3").status_code == 204
    assert client.delete(path + "/3").status_code == 404
    assert client.get(path).json() == []


@pytest.mark.parametrize("actor,expected", [("anonymous", 401), ("gateway", 403), ("assistant", 403),
                                            ("recovery", 403), ("api-token", 403)])
def test_personal_note_routes_require_named_browser_session(site, actor, expected):
    client, who, _ = site
    who[0] = actor
    assert client.get("/api/chat/me/notes").status_code == expected
    assert client.delete("/api/chat/me/notes/1").status_code == expected
