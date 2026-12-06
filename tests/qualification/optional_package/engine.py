"""Signed fake engine on Core's numeric loopback; never invokes a provider."""
import asyncio
import importlib.util
import json
import os
from aiohttp import web, ClientSession, ClientTimeout

spec = importlib.util.spec_from_file_location('qualification_engine_auth', '/source/src/core/admin_request_auth.py')
auth = importlib.util.module_from_spec(spec)
spec.loader.exec_module(auth)
verifier = auth.AdminRequestVerifier()
ORIGIN = os.getenv('QUALIFICATION_PEER_ORIGIN', 'http://10.253.240.5:9090')


async def peer(body=None):
    async with ClientSession(timeout=ClientTimeout(total=3), trust_env=False) as client:
        async with client.request('GET' if body is None else 'POST', ORIGIN + '/fixture/state', json=body) as response:
            response.raise_for_status()
            return await response.json()


async def health(request):
    control = (await peer())['control']
    return web.json_response({'status': 'healthy', 'assistant_tools_version': 2,
        'active_calls': control['active_calls'], 'active_sessions': control['active_calls']})


async def complete(request):
    try:
        raw = await verifier.read(request)
    except auth.Refused as exc:
        await peer({'engine_event': 'signed_rejected'})
        return web.json_response({'error': exc.code}, status=exc.status)
    control = (await peer({'engine_event': 'complete'}))['control']
    try:
        return await _complete(raw, control)
    finally:
        await peer({'engine_event': 'complete_end'})


async def _complete(raw, control):
    body = json.loads(raw)
    queue_turn = 'Synthetic restart queue' in json.dumps(body.get('messages') or [])
    tools = body.get('tools') or []
    await asyncio.sleep(25 if queue_turn and control.get('hold_queue') and tools else control['completion_delay'])
    names = [t.get('function', t).get('name') for t in tools]
    history = body.get('messages') or []
    last = history[-1] if history else {}
    message = {'role': 'assistant', 'content': 'Synthetic offline answer.', 'tool_calls': []}
    if queue_turn:
        if not tools and 'same or new' in str(history):
            message['content'] = 'new'
        elif control.get('hold_queue'):
            reads = [('get_agent', {'slug': 'synthetic_secondary'}), ('get_agent', {'slug': 'synthetic_primary'}), ('list_agents', {})]
            count = sum(m.get('role') == 'tool' for m in history if isinstance(m, dict))
            if count < len(reads):
                name, arguments = reads[count]
                assert name in names, 'synthetic queue requires a real offered read'
                message = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'synthetic_queue_read_' + str(count), 'name': name, 'arguments': arguments}]}
    elif 'Verification: the approved' in str(history) and last.get('role') != 'tool':
        service = control['action_name'] == 'service.restart'
        message = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'synthetic_verify',
            'name': 'system_health' if service else 'get_agent',
            'arguments': {} if service else {'slug': 'synthetic_secondary'}}]}
    elif 'same or new' in str(history) and not tools:
        message['content'] = 'new'
    elif control['mode'] == 'action' and last.get('role') != 'tool' and 'request_action' in names:
        message = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'synthetic_action',
            'name': 'request_action', 'arguments': {'name': control['action_name'], 'inputs': control['action_inputs']}}]}
    return web.json_response({'provider': 'synthetic_llm', 'model': 'synthetic-offline', 'message': message})


app = web.Application()
app.router.add_get('/health', health)
app.router.add_get('/ready', health)
app.router.add_get('/sessions/stats', health)
app.router.add_post('/assistant/complete', complete)
web.run_app(app, host='127.0.0.1', port=15000, access_log=None)
