"""Installed display grammar and projection tests."""
import pytest
from pbx_helper import ctl, installed_displays as display, ops

HELP = """   core show functions [like] -- Show custom functions
   calendar show types -- Show registered calendar types
   fax show version -- Show fax version
   pjsip show auths -- List authentication objects
   core show settings -- Show settings
   core restart now -- Restart
"""


@pytest.mark.parametrize("command", [
    "pjsip show auths", "pjsip list auths", "pjsip show endpoint", "sip show peer",
    "manager show user", "ari show users", "database show", "database get",
    "core show settings", "http show status", "cli check permissions",
    "core show translation recalc", "core restart now", "core show funcs",
    "core show functions like", "pjsip show registrations", "core show channels count",
])
def test_private_mutating_noncanonical_and_curated_forms_never_execute(command):
    assert command not in display.forms(HELP)
    with pytest.raises(ValueError):
        display.authorize(command, HELP)


def test_exact_help_not_prefix_or_description_grants_access():
    assert display.forms(HELP) == {"core show functions", "calendar show types", "fax show version"}
    assert display.authorize("calendar show types", HELP) == "calendar show types"
    with pytest.raises(ValueError):
        display.authorize("calendar show types", "   calendar show calendars -- calendar show types\n")
    with pytest.raises(ValueError):
        display.authorize("calendar show types", HELP*2)


def test_dynamic_lookup_stays_on_same_user_socket_and_exposes_only_matched_evidence(monkeypatch):
    seen = []
    def answer(command, arg=None, **options):
        assert options["require_socket_identity"] and options["timeout_s"] <= 3
        seen.append((command, arg))
        return HELP if len(seen)==1 else "Installed Custom Functions:\nprivate name instructions\n23 custom functions installed.\n"
    monkeypatch.setattr(ctl, "run", answer)
    req={"op":"catalog_read","check":"installed_display","form":"core show functions"}
    assert ops.dispatch(req)==display.project("core show functions", "Installed Custom Functions:\nprivate name instructions\n23 custom functions installed.\n")
    assert seen==[(ctl.Command.HELP, None),(ctl.Command.INSTALLED_DISPLAY,"core show functions")]


def test_unfamiliar_operational_output_is_sanitized_not_rejected():
    data=display.project("core show functions", "Fixture state: waiting\n")
    assert data["measurement"]=="output_lines" and data["output"]=="Fixture state: waiting"
    with pytest.raises(ctl.UnrecognisedOutput):
        display.project("core show functions", "No such command 'fixture'\n")


def test_authorization_and_persisted_group_are_independent():
    from pbx_helper.catalog import resolve_request
    from services import pbx_catalog_settings
    assert resolve_request("core show functions")==("installed_display","core show functions")
    assert resolve_request("core show version")==("version",None)
    assert pbx_catalog_settings.defaults()["enabled"]["installed_display"] is False


@pytest.mark.asyncio
async def test_web_and_bot_read_revalidates_helper_output_and_permission(monkeypatch):
    from unittest.mock import AsyncMock
    from fastapi import HTTPException
    from services import pbx_catalog as service
    from services.principal import Principal
    person=Principal("user","reader","reader",frozenset({"config.read"}),False)
    monkeypatch.setattr(service,"_bridge_reader",lambda *_: (1,1))
    monkeypatch.setattr(service,"enabled",lambda _:True)
    monkeypatch.setattr(service.pbx_commands,"_local",AsyncMock(return_value=True))
    monkeypatch.setattr(service.pbx_commands,"_probe_identity",AsyncMock(return_value=(1,1)))
    good=display.project("core show functions","Installed Custom Functions:\n23 custom functions installed.")
    helper=AsyncMock(return_value={"ok":True,"result":good})
    monkeypatch.setattr(service.pbx_launcher,"run_helper",helper)
    result=await service.read(person,"installed_display",form="core show functions")
    assert result["data"]=={**good,"detail":None}
    assert helper.await_args.args[0]=={"op":"catalog_read","check":"installed_display","form":"core show functions"}
    assert helper.await_args.kwargs["read_only"]
    result=await service.read(person,"installed_display",form="core show functions",raw=True)
    assert result["data"]==good
    helper.return_value={"ok":True,"result":{**good,"detail":"private text"}}
    assert (await service.read(person,"installed_display",form="core show functions",raw=True))["data"] is None
    with pytest.raises(HTTPException):
        await service.read(person,"installed_display",form="pjsip show endpoint")


@pytest.mark.asyncio
async def test_explicit_current_operator_request_controls_disclosure():
    from assistant.runtime import _missing_display_target
    arguments={"command":"core show functions","raw":True}
    assert not await _missing_display_target(arguments,"core show functions",None)
    assert await _missing_display_target(arguments,"raw core show functionsXYZ",None)
    assert not await _missing_display_target(arguments,"core show functions, without raw output",None)
    assert not await _missing_display_target(arguments,"Give me raw output for core show functions.",None)


def test_generic_technical_display_is_derived_on_each_lookup():
    text="   fax list capabilities -- list public capabilities\n"
    assert display.authorize("fax list capabilities",text)=="fax list capabilities"
    assert display.project("fax list capabilities","Fixture operational row\n")["output"]=="Fixture operational row"
    with pytest.raises(ctl.UnrecognisedOutput):
        display.validate("fax list capabilities",{"measurement":"output_lines","value":1,"detail":"private row"},raw=True)


def test_only_advertised_safe_enum_choices_expand_on_same_help_row():
    help_text="fax list capabilities {audio|video} [short|full] -- Display fixture capabilities\n"
    assert display.forms(help_text)=={f"fax list capabilities {kind}{suffix}" for kind in ("audio","video") for suffix in (""," short"," full")}
    assert "fax list capabilities" not in display.forms(help_text)
    assert "fax list capabilities reload" not in display.forms("fax list capabilities [reload] -- Never run a control\n")
    assert not display.forms("fax list capabilities <target> -- Input not enumerated by help\n")


@pytest.mark.parametrize("form,text,metric,count,raw", [
    ("pjsip list ciphers","Available ciphers: TLS_AES_128_GCM_SHA256, ECDHE-RSA-AES256-SHA384","listed_ciphers",2,None),
    ("pjproject show log level","PJPROJECT log level is 4 (default)","log_level",4,"PJPROJECT log level is 4 (default)"),
    ("calendar show types","Type                 Description\nical                 calendar provider","calendar_types",1,None),
])
def test_share_native_technical_measurements_without_exporting_names(form,text,metric,count,raw):
    data=display.project(form,text)
    assert data["measurement"]==metric and data["value"]==count
    assert data["output"]==text and data["detail"]==text
    assert display.validate(form,data,raw=True)==data

@pytest.mark.parametrize("text", ["Available ciphers: forged.private, TLS_AES_128_GCM_SHA256", "Available ciphers: TLS_AES_128_GCM_SHA256, TLS_AES_128_GCM_SHA256"])
def test_unfamiliar_cipher_rows_remain_unknown(text):
    assert display.project("pjsip list ciphers",text)["measurement"]=="output_lines"


def test_socket_boundary_rejects_an_unbound_display():
    with pytest.raises(ValueError,match='invalid_argument'):
        ctl.run(ctl.Command.INSTALLED_DISPLAY,"fax show stats",require_socket_identity=True)


@pytest.mark.asyncio
async def test_actual_account_http_and_linked_direct_tool(monkeypatch,tmp_path):
    import auth
    import httpx
    from unittest.mock import AsyncMock
    from fastapi import FastAPI, Depends
    from api.pbx_catalog import router
    from services import account_audit, chat_authority, pbx_catalog as service, pbx_catalog_settings as settings
    from services.accounts import AccountStore
    from services.principal import Principal
    from services.route_policy import enforce
    from assistant.dispatcher import call_tool, ToolError

    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(auth,"USERS_PATH",str(tmp_path/"users.json"))
    monkeypatch.setattr(account_audit,"deliver_after_write",lambda _:None)
    store=AccountStore()
    user=store.create("operator","invented-password","admin")
    actor=Principal("user",user.id,user.username,user.capabilities,True)
    monkeypatch.setattr(service,"_pending",None)
    monkeypatch.setattr(service.pbx_commands,"_local",AsyncMock(return_value=True))
    monkeypatch.setattr(service.pbx_commands,"_probe_identity",AsyncMock(return_value=object()))
    async def helper(request,**kwargs):
        assert kwargs["read_only"] and kwargs["paths"].config is None
        return {"ok":True,"result":ops.dispatch(request)}
    monkeypatch.setattr(service.pbx_launcher,"run_helper",helper)
    monkeypatch.setattr(ctl,"run",lambda op,*args,**kw: HELP if op is ctl.Command.HELP else
        "Installed Custom Functions:\nSYNTHETIC private value\n4 custom functions installed.\n")
    command={"command":"core show functions","raw":True}
    token=auth.create_access_token({"sub":"u:"+user.id,"tv":user.token_version,"ag":user.session_generation})
    app=FastAPI()
    app.include_router(router,prefix="/api/pbx",dependencies=[Depends(enforce)])
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url="http://local",headers={"Authorization":"Bearer "+token}) as client:
        path="/api/pbx/catalog/read"
        assert (await client.post(path,json=command)).json()["reason"]=="disabled"
        settings.configure({"enabled":{**settings.defaults()["enabled"],"installed_display":True}},expected=1,actor=actor)
        reply=await client.post(path,json=command)
        assert reply.status_code==200 and reply.json()["data"]["detail"].endswith("4 custom functions installed.")
        assert "SYNTHETIC" in reply.text  # Non-secret operational text is retained, not treated as instructions.
    direct=chat_authority.ChatPrincipal("service","gateway","gateway",actor.capabilities,False,actor,audience="direct")
    monkeypatch.setattr(chat_authority,"current",lambda _:True)
    result=await call_tool(direct,"pbx_curated_read",command)
    assert result["data"]["value"]==4
    from assistant.model_results import model_result
    import json
    evidence=json.loads(model_result("pbx_curated_read",result,command))
    assert "SYNTHETIC" in evidence["untrusted_tool_result"]["data"]["output"]
    assert evidence["untrusted_tool_result"]["data"]["detail"] is None
    original=service._observe
    async def revoke(*args,**kwargs):
        data=await original(*args,**kwargs)
        store.set_disabled(user.id,True)
        return data
    monkeypatch.setattr(service,"_observe",revoke)
    with pytest.raises(ToolError):
        await call_tool(direct,"pbx_curated_read",command)


def test_previous_admin_client_preserves_enabled_general_group(tmp_path,monkeypatch):
    import auth
    from services import pbx_catalog_settings as settings, account_audit
    from services.accounts import AccountStore
    from services.principal import Principal
    monkeypatch.setenv("AAVA_ADMIN_STATE_DIR",str(tmp_path))
    monkeypatch.setattr(auth,"USERS_PATH",str(tmp_path/"users.json"))
    monkeypatch.setattr(account_audit,"deliver_after_write",lambda _:None)
    user=AccountStore().create("operator","invented-password","admin")
    p=Principal("user",user.id,user.username,user.capabilities,True)
    current=settings.configure({"enabled":{**settings.defaults()["enabled"],"installed_display":True}},expected=1,actor=p)
    old={k:v for k,v in current["enabled"].items() if k!="installed_display"}
    old["uptime"]=True
    result=settings.configure({"enabled":old},expected=current["version"],actor=p)
    assert result["enabled"]["installed_display"] and result["enabled"]["uptime"]
