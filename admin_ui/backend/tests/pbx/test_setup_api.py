from unittest.mock import AsyncMock, Mock
import hashlib
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
import pytest

from api import pbx
from services import pbx_detect, pbx_journal, pbx_setup
from services.principal import Principal, get_principal
from services.route_policy import enforce


@pytest.fixture
def access():
    admin = Principal("user","admin-fixture","operator",frozenset({"config.read","config.approve"}),True)
    viewer = Principal("user","reader","reader",frozenset({"config.read"}),False)
    app = FastAPI(dependencies=[Depends(enforce)])
    app.include_router(pbx.router, prefix="/api/pbx")
    with TestClient(app) as client:
        def signin(principal):
            app.dependency_overrides[get_principal] = lambda: principal
            return client
        yield signin, admin, viewer


def test_interruption_is_disclosed_without_contacting_the_pbx(access, monkeypatch):
    signin, _, viewer = access
    current = {"run_id":"c"*32,"state":"interrupted","step":"dialplan","started_at":"fixture",
               "private_material":"private fixture"}
    monkeypatch.setattr(pbx_journal,"open_run",lambda: current)
    probe = AsyncMock(side_effect=AssertionError())
    monkeypatch.setattr(pbx_detect, "detect", probe)
    result = signin(viewer).get("/api/pbx/detect")
    assert result.status_code == 200 and result.json()["open_run"]["state"] == "interrupted"
    assert result.json()["detection"] is None and "private fixture" not in result.text
    probe.assert_not_awaited()


@pytest.mark.parametrize("administrator", [False, True])
def test_read_only_detection_does_not_publish_ari_password_fingerprints(access, monkeypatch, administrator):
    from pbx_helper.blocks import apply_block, find_block
    signin, admin, viewer = access
    password = "123456"
    template = "[legacy]\ntype=user\nread_only=no\npassword_format=plain\npassword={}\n"
    body = template.format(password).encode()
    raw = apply_block(b"; synthetic custom file\n", body)
    whole = hashlib.sha256(raw).hexdigest()
    block = find_block(raw).body_sha256
    target = pbx_detect.Target(target="ari", path="ari_additional_custom.conf",
        include_chain=["ari.conf", "ari_additional_custom.conf"], block_state="present",
        sha256=whole, body_sha256=block, expected_writable=True, uid=0, gid=0, mode=0o600)
    detection = pbx_detect.Detection(socket=pbx_detect.DEFAULT_SOCKET, targets=[target])
    monkeypatch.setattr(pbx_journal, "open_run", lambda: None)
    monkeypatch.setattr(pbx, "_ownership_snapshot", lambda: ([], None))
    monkeypatch.setattr(pbx_detect, "detect", AsyncMock(return_value=detection))

    response = signin(admin if administrator else viewer).get("/api/pbx/detect")
    assert response.status_code == 200
    public = response.json()["detection"]["targets"][0]
    assert public["target"] == "ari" and public["block_state"] == "present"
    assert "sha256" not in public and "body_sha256" not in public
    assert password not in response.text
    assert whole not in response.text and block not in response.text
    # Neither checksum of a known template can verify a short-password guess.
    candidates = [template.format(guess).encode() for guess in ("password", "123456", "admin")]
    guesses = {hashlib.sha256(candidate).hexdigest() for candidate in candidates}
    guesses |= {hashlib.sha256(apply_block(b"; synthetic custom file\n", candidate)).hexdigest()
                for candidate in candidates}
    assert not any(guess in response.text for guess in guesses)
    # Projection must not mutate the checksums used by setup, CAS and rollback.
    assert target.sha256 == whole and target.body_sha256 == block


@pytest.mark.parametrize(("route","body"), [
    ("apply",{"plan_id":"c"*32,"consent":True}),
    ("undo",{"consent":True,"expected_ownership":"e"*64}), ("resolve",{"run_id":"f"*32}),
])
def test_mutation_rejects_delegated_actors_before_service(access, monkeypatch, route, body):
    signin, admin, viewer = access
    handler = AsyncMock(side_effect=AssertionError())
    monkeypatch.setattr(pbx_setup, route, handler)
    actors = [viewer, Principal("user","proxy","operator",admin.capabilities,True,on_behalf_of=admin),
              Principal("token","token","token",admin.capabilities,True),
              Principal("service","assistant","assistant",admin.capabilities,True), None]
    for actor in actors:
        assert signin(actor).post("/api/pbx/"+route,json=body).status_code in (401,403)
    handler.assert_not_awaited()


def test_confirmation_and_exact_payload_for_apply_undo_and_resolve(access, monkeypatch):
    signin, admin, viewer = access
    client = signin(admin)
    expected = pbx_setup.RunResult(outcome="refused", steps=[], message="Synthetic refusal.")
    for route in ("apply","undo","resolve"):
        monkeypatch.setattr(pbx_setup,route,AsyncMock(return_value=expected))
    ident = "c"*32
    for payload in ({"plan_id":ident},{"plan_id":ident,"consent":False},{"plan_id":ident,"consent":"true"},
                    {"plan_id":ident,"consent":True,"host":"fixture"}):
        assert client.post("/api/pbx/apply",json=payload).status_code == 422
    assert client.post("/api/pbx/undo",json={}).status_code == 422
    assert client.post("/api/pbx/apply",json={"plan_id":ident,"consent":True}).json()["outcome"] == "refused"
    pbx_setup.apply.assert_awaited_once_with(ident, admin, consent=True, replace_edit=False)
    assert client.post("/api/pbx/undo",json={"consent":True}).status_code == 422
    assert client.post("/api/pbx/undo",json={"consent":True,"expected_ownership":"e"*64}).status_code == 200
    pbx_setup.undo.assert_awaited_once_with(admin, expected_ownership="e"*64)
    assert client.post("/api/pbx/resolve",json={"run_id":ident}).status_code == 200
    pbx_setup.resolve.assert_awaited_once_with(ident, admin)


def test_administrator_preview_uses_typed_masked_response(access, monkeypatch, setup_runtime):
    signin, admin, viewer = access
    monkeypatch.setattr(pbx_setup, "_runtime", lambda given: setup_runtime)
    assert signin(viewer).post("/api/pbx/plan",json={}).status_code == 403
    client = signin(admin)
    result = client.post("/api/pbx/plan",json={})
    assert result.status_code == 200
    body = result.json()
    raw = pbx_setup._candidates.items[body["plan_id"]].password.get_secret_value()
    assert raw not in result.text and "********" in result.text
    assert client.post("/api/pbx/plan",json={"preimages":{}}).status_code == 422


def test_guided_remote_emits_validated_dialplan_and_conditional_includes(access, monkeypatch, setup_runtime):
    from services.pbx_setup_runtime import Runtime
    signin, _, viewer = access
    monkeypatch.setattr(Runtime,"agents",setup_runtime.agents)
    monkeypatch.setattr(Runtime,"app",setup_runtime.app)
    detection = pbx_detect.Detection(mode="guided_remote",reason="remote_host",socket=pbx_detect.DEFAULT_SOCKET,
                                     connection_status="connected")
    monkeypatch.setattr(pbx_detect, "detect", AsyncMock(return_value=detection))
    data = signin(viewer).get("/api/pbx/detect").json()
    rows = {r["path"]:r for r in data["guided_files"]}
    assert "[from-ai-agent-desk]" in rows["extensions_custom.conf"]["text"]
    assert "Stasis(ava-fixture)" in rows["extensions_custom.conf"]["text"]
    assert "#include" in rows["extensions.conf"]["text"] and "plain Asterisk" in rows["extensions.conf"]["instruction"]
    assert all("ari" not in path for path in rows)
    assert data["undo_targets"] == []


def test_verified_freepbx_never_has_instructions_to_edit_generated_files(access, monkeypatch, setup_runtime):
    from services.pbx_setup_runtime import Runtime
    signin, _, viewer = access
    monkeypatch.setattr(Runtime,"agents",setup_runtime.agents)
    monkeypatch.setattr(Runtime,"app",setup_runtime.app)
    detection = pbx_detect.Detection(mode="guided_same_host",flavour="freepbx",reason="target_not_writable",
                                     socket=pbx_detect.DEFAULT_SOCKET,config_dir="/fixture/pbx")
    monkeypatch.setattr(pbx_detect, "detect", AsyncMock(return_value=detection))
    data = signin(viewer).get("/api/pbx/detect").json()
    assert {r["path"] for r in data["guided_files"]} == {
        "/fixture/pbx/extensions_custom.conf", "/fixture/pbx/ari_additional_custom.conf"}
    assert "password=" not in str(data["guided_files"]).lower()


def test_viewer_guided_credentials_contain_no_password_or_placeholder(access, monkeypatch, setup_runtime):
    from api import config
    from services.pbx_setup_runtime import Runtime
    signin, _, viewer = access
    monkeypatch.setattr(Runtime,"agents",setup_runtime.agents)
    monkeypatch.setattr(config, "_read_merged_config_dict", lambda: {
        "asterisk":{"app_name":"fixture-stasis","password":"synthetic-hidden"},
        "providers":{"fixture":{"api_key":"synthetic-key"}}})
    monkeypatch.setattr(pbx_detect,"detect",AsyncMock(return_value=pbx_detect.Detection(
        mode="guided_remote",reason="remote_host",socket=pbx_detect.DEFAULT_SOCKET,connection_status="absent")))
    result = signin(viewer).get("/api/pbx/detect")
    rows = {r["path"]:r for r in result.json()["guided_files"]}
    shape = rows["ari_additional_custom.conf"]["text"]
    assert "; [ava]" in shape and "; read_only=no" in shape
    assert "password=" not in shape and all(line.startswith(";") for line in shape.splitlines())
    assert "fixture-stasis" in result.json()["guided_credentials"]
    assert "synthetic-hidden" not in result.text and "synthetic-key" not in result.text


def test_admin_can_reread_failed_recovery_without_retry_or_private_bytes(access, monkeypatch):
    signin, admin, viewer = access
    key = "c"*32
    metadata = {"run_id":key,"state":"rollback_failed","step":"rollback","started_at":"fixture"}
    monkeypatch.setattr(pbx_journal,"open_run",lambda: metadata)
    load = Mock(return_value={**metadata,"recovery":{"instructions":"Inspect the recorded hashes.",
        "files":[{"target":"ari","path":"/fixture/custom","state":"unverified","preimage":"/fixture/private/before",
                  "preimage_sha256":"d"*64,"commands":["review fixture"],"bytes_b64":"SYNTHETIC_HIDDEN"}],
        "preimage_directory":"/fixture/private","proof_key":"SYNTHETIC_HIDDEN"}})
    monkeypatch.setattr(pbx_journal,"get",load)
    mutate = AsyncMock(side_effect=AssertionError())
    monkeypatch.setattr(pbx_setup,"resolve",mutate)
    assert signin(viewer).get("/api/pbx/detect").json()["open_run"].get("recovery") is None
    load.assert_not_called()
    result = signin(admin).get("/api/pbx/detect")
    assert result.json()["open_run"]["recovery"]["files"][0]["state"] == "unverified"
    assert "SYNTHETIC_HIDDEN" not in result.text
    mutate.assert_not_awaited()


def test_damaged_run_gives_private_manual_recovery_without_running_helper(access, monkeypatch, setup_runtime):
    signin, admin, viewer = access
    ident="e"*32
    with pbx_journal.lock():
        row=pbx_journal.create(ident,"operator",action="apply")
        pbx_journal.save_preimage(row,"ari",b"fixture-private-password",path="/test/ari.conf",existed=True)
    directory=pbx_journal._folder(ident)
    (directory/"journal.json").write_text('{"fixture-private-password":')
    detect_probe=AsyncMock(side_effect=AssertionError("no probe while journal is damaged"))
    monkeypatch.setattr(pbx_detect,"detect",detect_probe)
    client=signin(admin)
    resp=client.get("/api/pbx/detect")
    assert resp.status_code == 200
    status=resp.json()
    assert status["journal_damaged"] and status["detection"] is None
    recovery=status["manual_recovery"]
    assert recovery["preimage_directory"]==str(directory) and "docker cp" in str(recovery["commands"])
    assert "sha256" in str(recovery["commands"]) and "backup" in recovery["instructions"].lower()
    assert "fixture-private" not in resp.text and not recovery["files"]
    result=client.post("/api/pbx/resolve",json={"run_id":ident}).json()
    assert result["outcome"]=="rollback_failed" and result["recovery"]["preimage_directory"]==str(directory)
    assert (directory/"ari.before").read_bytes()==b"fixture-private-password"
    public=signin(viewer).get("/api/pbx/detect")
    assert public.json()["journal_damaged"] and public.json()["manual_recovery"] is None
    assert str(directory) not in public.text and "fixture-private" not in public.text
    detect_probe.assert_not_awaited()


def test_live_lock_and_orphaned_running_row_are_distinct_and_status_is_read_only(access, setup_runtime):
    signin,admin,_=access
    client=signin(admin)
    with pbx_journal.lock():
        row=pbx_journal.create("b"*32,"local console",action="apply")
        assert client.get("/api/pbx/detect").json()["open_run"]["operation_active"] is True
    state=client.get("/api/pbx/detect").json()["open_run"]
    assert state["state"]=="running" and state["operation_active"] is False
    assert pbx_journal.get(row["run_id"])["state"]=="running"


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,is_admin,delegated", [("user",False,False),("token",True,False),("service",True,False),("user",True,True)])
async def test_service_denies_delegated_planning_before_helper_or_cache(kind,is_admin,delegated, monkeypatch, setup_runtime):
    principal=Principal(kind,"fixture","fixture",frozenset({"config.read","config.approve"}),is_admin,
                        on_behalf_of=Principal("user","other","other",frozenset({"config.read"}),False) if delegated else None)
    probe=AsyncMock(side_effect=AssertionError("must not probe"))
    monkeypatch.setattr(setup_runtime,"detect",probe)
    with pytest.raises(pbx_setup.Refused):
        await pbx_setup.preview(principal,runtime=setup_runtime)
    probe.assert_not_awaited()


def test_extension_fields_are_strict_and_cannot_supply_occupancy_evidence(access, monkeypatch):
    signin, admin, viewer = access
    preview = AsyncMock(side_effect=pbx_setup.Refused('extension_occupied'))
    monkeypatch.setattr(pbx_setup, 'preview', preview)
    body = {'test_extension': {'number': '001', 'agent': 'desk'}}
    assert signin(viewer).post('/api/pbx/plan', json=body).status_code == 403
    client = signin(admin)
    assert client.post('/api/pbx/plan', json={'test_extension': {**body['test_extension'], 'result':'free'}}).status_code == 422
    assert client.post('/api/pbx/plan', json={'test_extension': {'number':1,'agent':'desk'}}).status_code == 422
    assert client.post('/api/pbx/plan', json=body).status_code == 409
    preview.assert_awaited_once_with(admin, **body)
