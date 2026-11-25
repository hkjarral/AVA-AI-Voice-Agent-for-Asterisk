import sqlite3
import pytest

from assistant.dispatcher import call_tool
from services import contact_candidates as candidates
from services.chat_authority import ChatPrincipal
from services.principal import Principal
from assistant.dispatcher import ToolError

MASKED = Principal('user','fixture','fixture',frozenset({'calls.read'}),False)
ADMIN = Principal('user','admin','admin',frozenset({'calls.read','calls.content'}),True)
CONTENT = Principal('user','fixture','fixture',frozenset({'calls.read','calls.content'}),False)


@pytest.fixture
def contacts(tmp_path, monkeypatch):
    path = tmp_path / 'history.db'
    monkeypatch.setenv('CALL_HISTORY_DB_PATH',str(path))
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE call_records(caller_name TEXT,caller_number TEXT,start_time TEXT,conversation_history TEXT)')
        db.execute('CREATE TABLE outbound_leads(name TEXT,phone_number TEXT,created_at_utc TEXT,custom_vars_json TEXT)')
        db.execute('INSERT INTO call_records VALUES(?,?,?,?)',('Jean Rivera','+12025550141','2026-11-01T12:00:00Z','Private transcript mentions Jules Zebra +12025550999'))
        db.execute('INSERT INTO outbound_leads VALUES(?,?,?,?)',('Jean East','+12025550142','2026-10-30T12:00:00Z','Private lead notes mention Jules Zebra'))
    return path


def sender(person, *, channel='telegram', identity='test-sender', group=None):
    return ChatPrincipal('service','gateway','gateway',person.capabilities,False,person,
                         channel,identity,group,'call_content' if group else 'direct','fixture-link',1)


@pytest.fixture(autouse=True)
def signed_peer(monkeypatch):
    monkeypatch.setattr('services.chat_authority.current', lambda _: True)


@pytest.mark.asyncio
@pytest.mark.parametrize(('account','count'), [(CONTENT,1), (ADMIN,2)])
async def test_only_matching_human_sees_stored_names_and_numbers(contacts, account,count):
    principal = sender(account)
    with candidates.conversation(principal, 'roomA', 'Find Jean') as lookup:
        model = await call_tool(principal, 'find_contact', {'name':'Jean'})
        assert model['count'] == count and not model['truncated']
        assert 'Jean' not in repr(model) and '0141' not in repr(model)
        assert all(set(m) == {'handle','source','observed_on','match'} for m in model['matches'])
        assert all(m['match'] == 'partial' for m in model['matches'])
        card = lookup.card()
        assert 'Jean Rivera' in repr(card) and '0141' in repr(card)
        assert ('+12025550141' in repr(card)) is account.has('calls.content')
        handle = model['matches'][0]['handle']
        assert lookup.resolve_selected(handle) is None
    for other, room in [(principal,'roomB'),(sender(account,identity='other'),'roomA')]:
        with candidates.conversation(other, room, '1') as other_lookup:
            assert other_lookup.pick('1') is None
            assert other_lookup.resolve_selected(handle) is None
    with candidates.conversation(principal, 'roomA', '1') as choice:
        picked = choice.pick('1')
        assert picked['card']['kind'] == 'contact_selected'
        assert choice.resolve_selected(handle).phone == '+12025550141'


@pytest.mark.asyncio
async def test_lookup_requires_human_wording_and_only_structured_columns(contacts):
    principal = sender(CONTENT)
    with pytest.raises(ToolError,match='forbidden'):
        await call_tool(principal,'find_contact',{'name':'Jean'})
    with candidates.conversation(principal,'roomB','Find Jules Zebra or %_ or Jean Rivera') as lookup:
        for invisible in ['Jules Zebra','%_']:
            assert (await call_tool(principal,'find_contact',{'name':invisible}))['count'] == 0
        with pytest.raises(ToolError,match='forbidden'):
            await call_tool(principal,'find_contact',{'name':'East'})
        result = await call_tool(principal,'find_contact',{'name':'Jean Rivera'})
        assert result['count'] == 1 and result['matches'][0]['match'] == 'exact'
        assert len(lookup.card()['card']['buttons']) == 1


@pytest.mark.asyncio
async def test_expired_replaced_and_unselected_handles_never_resolve(contacts,monkeypatch):
    principal = sender(ADMIN)
    now = [candidates._now()]
    monkeypatch.setattr(candidates, '_now', lambda: now[0])
    with candidates.conversation(principal, 'expiry-room','Find Jean') as lookup:
        model = await call_tool(principal,'find_contact',{'name':'Jean','limit':1})
        assert model['truncated']
        old = model['matches'][0]['handle']
        model = await call_tool(principal,'find_contact',{'name':'Jean','limit':1})
        handle = model['matches'][0]['handle']
        assert lookup.pick('pick ' + old) is None
        with candidates.conversation(principal, 'expiry-room', 'pick ' + handle) as choice:
            assert choice.pick('pick ' + handle)
            assert choice.resolve_selected(handle).phone == '+12025550141'
            now[0] += candidates.TTL + 1
            assert choice.resolve_selected(handle) is None
            assert choice.pick('pick ' + handle) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(("account","count"), [(CONTENT,1), (ADMIN,2)])
async def test_contact_candidates_exclude_internal_phone_history(contacts, account, count):
    with sqlite3.connect(contacts) as db:
        db.execute("ALTER TABLE call_records ADD COLUMN routing_method TEXT")
        db.execute(
            "INSERT INTO call_records VALUES (?,?,?,?,?)",
            ("Jean Operator", "7001", "2026-11-02T12:00:00Z", "Synthetic private note", "system_phone"),
        )
    principal = sender(account)
    with candidates.conversation(principal, "contact-room", "Find Jean") as lookup:
        result = await call_tool(principal, "find_contact", {"name": "Jean"})
        assert result["count"] == count
        fields = lookup.card()["card"]["fields"]
        assert len(fields) == count
        assert not any("Operator" in value or "7001" in value for _, value in fields)

@pytest.mark.asyncio
async def test_read_only_viewer_cannot_search_or_infer_known_caller_or_lead(contacts):
    principal = sender(MASKED)
    with candidates.conversation(principal, 'private', 'Find Jean and East') as lookup:
        for name in ('Jean', 'East'):
            with pytest.raises(ToolError, match='forbidden'):
                await call_tool(principal, 'find_contact', {'name': name})
        assert lookup.card() is None


@pytest.mark.asyncio
async def test_content_group_cannot_search_the_admin_only_lead_directory(contacts):
    principal = sender(ADMIN, group='group')
    with candidates.conversation(principal, 'group', 'Find East') as lookup:
        result = await call_tool(principal, 'find_contact', {'name': 'East'})
        assert result['count'] == 0
        assert 'Jean East' not in repr(lookup.card())
