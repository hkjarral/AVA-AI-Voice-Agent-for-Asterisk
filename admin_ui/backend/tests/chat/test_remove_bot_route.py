"""Strict personal-session removal enters only the fixed shared installer."""
import pytest
from .test_agent_install import site


@pytest.mark.parametrize('body',[{'erase':'true'},{'erase':1},{'erase':None},{'erase':False,'path':'/tmp/fixture'}])
def test_remove_rejects_coercion_and_extra_targets(site,body):
    client,_,runs,_=site
    assert client.post('/api/chat/bot/remove',json=body).status_code==422
    assert runs==[]


@pytest.mark.parametrize('erase',[False,True])
def test_remove_uses_fixed_command_and_is_available_without_licence(site,erase):
    client,store,runs,_=site
    with store.transaction() as db:
        db.execute("UPDATE bot_install SET health='{}',license_key=NULL")
    response=client.post('/api/chat/bot/remove',json={'erase':erase})
    assert response.status_code==200
    assert response.json()=={'status':'erased' if erase else 'data_kept'}
    assert runs==['exec bash "$PROJECT_ROOT/scripts/optional-bot.sh" --remove'+(' --erase' if erase else '')]


def test_remove_failure_is_sanitized_and_never_claims_completion(site):
    client,_,_,outcomes=site
    outcomes['optional-bot.sh']=(1,'private fixture should not escape')
    response=client.post('/api/chat/bot/remove',json={})
    assert response.status_code==503
    assert 'private fixture' not in response.text
    assert 'Removal is incomplete' in response.json()['detail']


@pytest.mark.parametrize('kind,is_admin,capabilities',[('service',True,{'config.approve'}),('token',True,{'config.approve'}),('user',False,{'config.approve'}),('user',True,set())])
def test_remove_requires_an_approving_personal_administrator(site,kind,is_admin,capabilities):
    from services.principal import Principal,get_principal
    client,_,runs,_=site
    client.app.dependency_overrides[get_principal]=lambda:Principal(kind,'fixture','fixture',frozenset(capabilities),is_admin)
    assert client.post('/api/chat/bot/remove',json={}).status_code==403
    assert runs==[]
