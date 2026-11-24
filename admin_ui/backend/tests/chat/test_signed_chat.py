"""Core consumes public wire examples and invents no acting account for the bot."""
import json
from pathlib import Path

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.testclient import TestClient

from services.chat_boundary import ChatBoundary, ChatVerifier, verified_chat_body
from services.principal import get_principal
from services.route_policy import CHAT_SIGNED, enforce, policy

VECTORS = json.loads((Path(__file__).resolve().parents[4] / 'tests/fixtures/chat_signing_vectors.json').read_text())


def wire(vector):
    return {'Content-Type':'application/json', 'X-AVA-Timestamp':vector['timestamp'], 'X-AVA-Nonce':vector['nonce'],
            'X-AVA-Content-SHA256':vector['sha256'], 'X-AVA-Signature':vector['signature_hex']}


@pytest.fixture
def signed_site(tmp_path):
    path = tmp_path / 'bot.pub'
    path.write_bytes(bytes.fromhex(VECTORS['public_key_hex']))
    path.chmod(0o644)
    now = [1700000000.]
    verifier = ChatVerifier(path, clock=lambda: now[0])
    now[0] += 1
    app = FastAPI(dependencies=[Depends(enforce)])
    @app.post('/internal/chat/control')
    @app.post('/internal/chat/redeem')
    @app.post('/internal/chat/message')
    @policy(CHAT_SIGNED)
    def handle(request: Request, principal=Depends(get_principal)):
        return {'identity': principal.id, 'grants': sorted(principal.capabilities), 'payload': verified_chat_body(request)}
    app.add_middleware(ChatBoundary, verifier=verifier, peer_ip='172.31.4.2')
    async def ingress(scope, receive, send):
        await app({**scope, 'ava.socket_peer':tuple(scope['client'])}, receive, send)
    return lambda peer='172.31.4.2': TestClient(ingress, client=(peer,1234)), path, now


@pytest.mark.parametrize('vector', VECTORS['vectors'])
def test_public_vectors_yield_only_restricted_chat_identity(signed_site, vector):
    client, _, _ = signed_site
    raw = bytes.fromhex(vector['body_hex'])
    response = client().post(vector['path'], content=raw, headers=wire(vector))
    assert response.json() == {'identity':'chat','grants':[],'payload':json.loads(raw)}
    assert client().post(vector['path'], content=raw, headers=wire(vector)).status_code == 401


def test_signer_cannot_nominate_an_account_mix_credentials_or_use_a_forwarded_peer(signed_site):
    client, _, _ = signed_site
    v = VECTORS['vectors'][0]
    raw = bytes.fromhex(v['body_hex'])
    for extra in [{'X-AVA-On-Behalf-Of':'fixture-user'}, {'Authorization':'Bearer fixture'}, {'Cookie':'session=fixture'}]:
        assert client().post(v['path'], content=raw, headers={**wire(v),**extra}).status_code == 403
    assert client('172.31.4.3').post(v['path'], content=raw, headers={**wire(v),'X-Forwarded-For':'172.31.4.2'}).status_code == 403
    assert client().post(v['path'], content=raw+b' ', headers=wire(v)).status_code == 401
    assert client().post(v['path'], content=raw, headers=wire(v)).status_code == 200


def test_key_removal_window_and_raw_target_are_enforced(signed_site):
    client, path, now = signed_site
    v = VECTORS['vectors'][1]
    raw = bytes.fromhex(v['body_hex'])
    assert client().post(v['path']+'?actor=fixture', content=raw, headers=wire(v)).status_code in {401,403}
    now[0] += 40
    assert client().post(v['path'], content=raw, headers=wire(v)).status_code == 401
    path.unlink()
    assert client().post(v['path'], content=raw, headers=wire(v)).status_code == 503


@pytest.mark.parametrize('raw', [b'[]', b'{"a":1,"a":2}', b'{"n":Infinity}', b'{"n":1e999}'])
def test_signed_protocols_require_unambiguous_finite_json_objects(raw):
    from services.signed_input import json_object
    with pytest.raises(ValueError):
        json_object(raw)
