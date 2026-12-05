"""Core-only contracts: complete drafts and isolated, typed call edits."""
import pytest
from pydantic import ValidationError
from services.chat_call_action import CallInput


def test_call_input_rejects_incomplete_and_mixed_create_edit():
    for value in ({"number":"007"}, {"message":"Update"},
                  {"number":"007","message":"Update","field":"message","value":"Changed"}):
        with pytest.raises(ValidationError):
            CallInput.model_validate(value)


@pytest.mark.parametrize("field", ["number", "greeting", "message", "prompt"])
def test_call_input_accepts_only_one_typed_edit(field):
    edit=CallInput.model_validate({"job_id":"a"*32,"version":1,"content_hash":"b"*64,
                                   "field":field,"value":"New value"})
    assert edit.field==field


def test_call_input_verbatim_is_explicit_and_defaults_to_natural():
    assert not CallInput(number="007",message="Update").verbatim
    assert CallInput(number="007",message="Exact update",verbatim=True).verbatim


def test_schema50_database_upgrades_real_edit_table_without_losing_pending_state(tmp_path,monkeypatch):
    """Build with the actual integrated pre-change migrators, then open with 51."""
    import subprocess
    import types,sys
    from services import accounts,chat_call_flow
    def historical(path):
        source=subprocess.check_output(["git","show","7a448588:"+path],text=True)
        module=types.ModuleType("historical_"+path.rsplit("/",1)[-1].replace(".","_"))
        monkeypatch.setitem(sys.modules,module.__name__,module)
        exec(compile(source,path,"exec"),module.__dict__)
        return module
    old_accounts=historical("admin_ui/backend/services/accounts.py")
    old_flow=historical("admin_ui/backend/services/chat_call_flow.py")
    path=tmp_path/"accounts.db"
    with monkeypatch.context() as patch:
        patch.setattr(chat_call_flow,"create_tables",old_flow.create_tables)
        store=old_accounts.AccountStore(path)
    with store.transaction() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0]==50
        assert "field" not in {r[1] for r in db.execute("PRAGMA table_info(chat_call_edits)")}
        db.execute("INSERT INTO chat_call_edits(scope,job_id,version,digest,binding,expires) VALUES('scope','job',1,'digest','binding',9999999999)")
        db.execute("""INSERT INTO chat_action_intents(id,name,version,digest,account_id,payload,scope,link_id,room,channel,generation,binding,title,state,created,updated,deadline)
            VALUES('old-card','call.place',1,'digest','account','{}','scope','link','room','telegram',1,'binding','Call','draft',1,1,9999999999)""")
        db.execute("INSERT INTO chat_call_reviews VALUES('job',1,'digest',0,'scope','old-card')")
    upgraded=accounts.AccountStore(path)
    with upgraded.transaction() as db:
        assert db.execute("PRAGMA user_version").fetchone()[0]==51
        row=db.execute("SELECT job_id,field FROM chat_call_edits").fetchone()
        assert tuple(row)==("job",None)
        assert db.execute("SELECT 1 FROM schema_migrations WHERE version=51").fetchone()
        old=db.execute("SELECT state,result,notice FROM chat_action_intents WHERE id='old-card'").fetchone()
        assert tuple(old)==("replaced","Calling was updated. Request a fresh call review before approving.","due")
        assert not db.execute("SELECT 1 FROM chat_call_reviews WHERE intent_id='old-card'").fetchone()


from .test_call_model_grounding import caller
from .test_apply import people


def test_profile_default_is_resolved_and_custom_greeting_bypasses_missing_names(caller,monkeypatch):
    from services import business_profile,chat_call_action
    from src.core import oneshot_jobs as jobs
    _,person=caller
    room=person.external_id
    monkeypatch.setattr(business_profile,"for_assistant",lambda:business_profile.Profile(bot_name="Ava",business_name="Example"))
    def prepare(**changes):
        values={"number":"+00 123","message":"The work is complete.",**changes}
        return chat_call_action.prepare(person,CallInput.model_validate(values),room=room,
            operator_quotes={"inputs.number":"Call +00 123"})
    bound=prepare()
    content=jobs.get(bound.job_id)["content"]
    assert content["number"]=="+00123"
    assert content["greeting"]=="Hi, I am Ava, calling from Example, and I have a message for you."
    monkeypatch.setattr(business_profile,"for_assistant",lambda:business_profile.Profile())
    refused=prepare()
    assert "Bot name" in refused.text and "Business name" in refused.text and "greeting for this call" in refused.text
    custom=prepare(greeting="Hello from my team.")
    assert jobs.get(custom.job_id)["content"]["greeting"]=="Hello from my team."


def test_core_refuses_ungrounded_destination_and_inexact_verbatim(caller):
    from services import chat_call_action
    _,person=caller
    inputs=CallInput(number="007",message="Exact text",greeting="Hello",verbatim=True)
    assert "destination" in chat_call_action.prepare(person,inputs,room=person.external_id,operator_quotes={"inputs.number":"Call 008"}).text
    assert "exact message" in chat_call_action.prepare(person,inputs,room=person.external_id,operator_quotes={"inputs.number":"Call 007","inputs.message":"Different text"}).text


def test_extra_instruction_cannot_replace_saved_background_and_is_on_card(caller):
    from services import chat_call_action
    from src.core import oneshot_jobs as jobs
    _,person=caller
    bound=chat_call_action.prepare(person,CallInput(number="007",message="Update",greeting="Hello",prompt="Also mention the opening time."),room=person.external_id,operator_quotes={"inputs.number":"Call 007"})
    job=jobs.get(bound.job_id)
    assert job["content"]["prompt"]=="Give the approved update."
    assert job["content"]["extra_instruction"]=="Also mention the opening time."
    assert ["Extra instruction","Also mention the opening time."] in chat_call_action.preview(bound)


@pytest.mark.parametrize("marker",["[REDACTED]","[IDENTITY_REDACTED]","[redacted]"])
def test_extra_instruction_refuses_redaction_markers(caller,marker):
    from services import chat_call_action
    _,person=caller
    refused=chat_call_action.prepare(person,CallInput(number="007",message="Update",greeting="Hello",prompt="Also mention "+marker),room=person.external_id,operator_quotes={"inputs.number":"Call 007"})
    assert "redaction" in refused.text.lower()


@pytest.mark.parametrize("helper_name",["pending_edit","keep_edit"])
def test_plain_admin_conversation_has_no_native_call_edit_context(people,monkeypatch,helper_name):
    from services import chat_call_flow,chat_links
    _,(linked,_,_)=people
    def forbidden():
        pytest.fail("Plain Admin requests must not open native edit state")
    monkeypatch.setattr(chat_links,"_store",forbidden)
    assert getattr(chat_call_flow,helper_name)(linked.on_behalf_of,linked.external_id) is None
