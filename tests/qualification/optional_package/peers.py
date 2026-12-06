"""Offline native protocol peers and a signed deterministic engine (synthetic only)."""
import asyncio
import json
import os
import time
from aiohttp import web
import socketio

INSTANCE = '00000000-0000-4000-8000-000000000001'
SCOPES = 'chat:write,app_mentions:read,im:history,users:read,channels:read,groups:read,channels:history,groups:history,im:write'
updates = []
messages = []
actions = []
polls = []
poll_requests = []  # every getUpdates request (idle long-poll evidence)
callback_answers = []  # every answerCallbackQuery request and the status returned
arrived = asyncio.Event()
socket_log = []  # Slack Socket Mode connections opened/closed (reconnect evidence)
slack_failures = []  # injected Slack Web API send failures (room, method, time)
users_info = []  # every Slack users.info request, logged on arrival (worker concurrency evidence)
sockets = set()
counters = {'telegram': 0, 'slack': 0, 'whatsapp': 0, 'complete': 0, 'signed_rejected': 0, 'active_completions': 0, 'peak_completions': 0}
control = {'completion_delay': 0, 'active_calls': 0, 'mode': 'answer', 'action_name': 'agent.set_enabled', 'action_inputs': {'slug': 'synthetic_secondary', 'enabled': False}}
sio = socketio.AsyncServer(async_mode='aiohttp')
app = web.Application()
sio.attach(app)


async def telegram(request):
    method = request.match_info['method']
    body = await request.json()
    if method == 'getMe':
        result = {'id': 90001, 'is_bot': True, 'username': 'SyntheticQualificationBot'}
    elif method == 'getUpdates':
        received = time.time()
        # Logged on arrival (an idle long poll is still in flight when it is read); completed on return.
        entry = {'received': received, 'timeout': body.get('timeout'), 'offset': body.get('offset', 0), 'returned': None, 'at': None}
        poll_requests.append(entry)
        del poll_requests[:-400]
        offset = body.get('offset', 0)
        updates[:] = [u for u in updates if u['update_id'] >= offset]
        if not updates:
            if control.get('long_poll'):
                # Opt-in Bot API long polling: hold up to `timeout` s, return early when an update arrives.
                arrived.clear()
                try:
                    await asyncio.wait_for(arrived.wait(), timeout=float(body.get('timeout', 0)))
                except asyncio.TimeoutError:
                    pass
            else:
                await asyncio.sleep(min(body.get('timeout', 0), 1))
        # Bot API semantics: up to `limit` (1-100, default 100) pending updates in id order.
        result = sorted(updates, key=lambda u: u['update_id'])[:max(1, min(100, int(body.get('limit', 100))))]
        # Offset evidence (acknowledgment) only when it changes or an update is handed out.
        if result or not polls or polls[-1]['offset'] != offset:
            polls.append({'offset': offset, 'returned': [u['update_id'] for u in result], 'at': time.time(), 'received': received})
        entry.update(returned=len(result), at=time.time())
    elif method in {'sendMessage', 'editMessageText'}:
        # Optional synthetic native latency keeps a delivery in flight for shutdown tests.
        await asyncio.sleep(control.get('send_delay', 0))
        counters['telegram'] += 1
        mid = body.get('message_id') or counters['telegram']
        result = {'message_id': mid, 'chat': {'id': int(body['chat_id'])}}
        messages.append({'channel': 'telegram', 'method': method, 'body': body, 'result': result, 'at': time.time()})
    elif method == 'answerCallbackQuery':
        # Optional injected non-expiry failure (HTTP 500): the package must not lose the queued updates behind it.
        if control.get('fail_callback_answers', 0) > 0:
            control['fail_callback_answers'] -= 1
            callback_answers.append({'id': body.get('callback_query_id'), 'status': 500, 'at': time.time()})
            return web.json_response({'ok': False, 'error_code': 500, 'description': 'Internal Server Error'}, status=500)
        callback_answers.append({'id': body.get('callback_query_id'), 'status': 200, 'at': time.time()})
        result = True
    else:
        if method == 'sendChatAction':
            actions.append({'method': method, 'chat_id': str(body.get('chat_id')), 'action': body.get('action'), 'at': time.time()})
        result = True
    return web.json_response({'ok': True, 'result': result})


async def slack(request):
    method = request.match_info['method']
    try:
        body = await request.json()
    except (ValueError, TypeError):
        body = dict(await request.post())
    body = {**request.query, **body}  # GET methods (users.info) carry their arguments in the query string
    result = {'ok': True}
    if method == 'auth.test':
        result.update(team_id='TSYNTH', user_id='USYNTHBOT', bot_id='BSYNTH', is_enterprise_install=False)
    elif method == 'bots.info':
        result['bot'] = {'id': 'BSYNTH', 'user_id': 'USYNTHBOT', 'app_id': 'ASYNTH'}
    elif method == 'apps.connections.open':
        result['url'] = os.getenv('QUALIFICATION_PEER_ORIGIN', 'http://10.253.240.5:9090').replace('http://', 'ws://') + '/slack-socket'
    elif method == 'users.conversations':
        result.update(channels=[], response_metadata={'next_cursor': ''})
    elif method == 'users.info':
        users_info.append({'user': body.get('user'), 'at': time.time()})
        del users_info[:-400]
        prefix = control.get('users_info_fail_prefix')
        if prefix and str(body.get('user', '')).startswith(prefix):
            # Opt-in: no locale, so the package never caches one and looks it up on every message.
            return web.json_response({'ok': False, 'error': 'user_not_found'}, headers={'X-OAuth-Scopes': SCOPES})
        result['user'] = {'id': body.get('user'), 'is_bot': False, 'deleted': False, 'locale': 'en-US'}
    elif method.startswith('chat.') and any(str(body.get('channel', '')).startswith(p) for p in control.get('fail_slack_rooms') or ()):
        # Opt-in injected Slack send failure for the listed room prefixes (nothing is posted).
        slack_failures.append({'room': body.get('channel'), 'method': method, 'at': time.time()})
        if control.get('disconnect_after_slack_failures', 0) > 0:
            # Opt-in: after the Nth injected failure, send a Socket Mode disconnect at once (no driver round trip).
            control['disconnect_after_slack_failures'] -= 1
            if not control['disconnect_after_slack_failures']:
                for ws in tuple(sockets):
                    await ws.send_json({'type': 'disconnect', 'reason': 'refresh_requested'})
                socket_log.append({'event': 'disconnect_sent', 'at': time.time(), 'socket': None})
        return web.json_response({'ok': False, 'error': 'internal_error'}, headers={'X-OAuth-Scopes': SCOPES})
    elif method.startswith('chat.'):
        counters['slack'] += 1
        result.update(channel=body.get('channel', 'DSYNTH'), ts=body.get('ts', f"{counters['slack']}.000001"))
        messages.append({'channel': 'slack', 'method': method, 'body': body, 'result': result, 'at': time.time()})
    elif method == 'conversations.info':
        result['channel'] = {'id': body.get('channel'), 'is_im': True}
    return web.json_response(result, headers={'X-OAuth-Scopes': SCOPES})


async def slack_socket(request):
    ws = web.WebSocketResponse(autoping=True)
    await ws.prepare(request)
    sockets.add(ws)
    socket_log.append({'event': 'open', 'at': time.time(), 'socket': id(ws)})
    await ws.send_json({'type': 'hello', 'connection_info': {'app_id': 'ASYNTH'}})
    try:
        async for message in ws:
            pass
    finally:
        sockets.discard(ws)
        socket_log.append({'event': 'close', 'at': time.time(), 'socket': id(ws)})
    return ws


@sio.on('connect', namespace='/synthetic')
async def connect(sid, environ, auth):
    return True


async def evolution(request):
    path = request.path
    if path == '/instance/fetchInstances':
        value = [{'id': INSTANCE, 'name': 'synthetic', 'integration': control.get('evolution_mode','WHATSAPP-BAILEYS'),
                  'ownerJid': '12025550101@s.whatsapp.net','number':'12025550101'}]
    elif path.startswith('/instance/connectionState/'):
        value = {'instance': {'state': 'open'}}
    elif path.startswith('/group/fetchAllGroups/'):
        value = []
    elif path.startswith('/message/'):
        body = await request.json()
        counters['whatsapp'] += 1
        value = {'key': {'id': 'SYNTHETIC' + str(counters['whatsapp']),
                         'remoteJid': body.get('number', ''), 'fromMe': True}, 'status': 'PENDING'}
        messages.append({'channel': 'whatsapp', 'method': path, 'body': body, 'result': value, 'at': time.time()})
    else:
        value = {}
    return web.json_response(value)


async def state(request):
    if request.method == 'POST':
        body = await request.json()
        if body.get('telegram'):
            updates.append(body['telegram'])
            arrived.set()
        for item in body.get('telegram_batch') or []:  # several updates queued atomically
            updates.append(item)
            arrived.set()
        if body.get('slack'):
            for ws in tuple(sockets):
                await ws.send_json(body['slack'])
        for frame in body.get('slack_batch') or []:  # several Socket Mode frames in one request, in order
            for ws in tuple(sockets):
                await ws.send_json(frame)
        if body.get('whatsapp'):
            await sio.emit('messages.upsert', body['whatsapp'], namespace='/synthetic')
        control.update(body.get('control', {}))
        if body.get('engine_event') in {'complete', 'signed_rejected'}:
            counters[body['engine_event']] += 1
        # Concurrent model completions seen by the fake engine (D2 capacity evidence).
        if body.get('engine_event') == 'complete':
            counters['active_completions'] += 1
            counters['peak_completions'] = max(counters['peak_completions'], counters['active_completions'])
        elif body.get('engine_event') == 'complete_end':
            counters['active_completions'] -= 1
        if body.get('reset_peak'):
            counters['peak_completions'] = counters['active_completions']
    return web.json_response({'counters': counters, 'messages': messages, 'control': control, 'actions': actions,
                              'slack_connections': len(sockets), 'polls': polls[-200:], 'poll_requests': poll_requests[-200:], 'callback_answers': callback_answers[-200:], 'socket_log': socket_log[-200:], 'slack_failures': slack_failures[-200:], 'users_info': users_info[-200:], 'pending_updates': [u['update_id'] for u in updates]})


async def main():
    app.router.add_post('/telegram/{method}', telegram)
    app.router.add_post('/bot{token}/{method}', telegram)
    app.router.add_route('*', '/slack/{method}', slack)
    app.router.add_get('/slack-socket', slack_socket)
    app.router.add_route('*', '/fixture/state', state)
    app.router.add_route('*', '/instance/{rest:.*}', evolution)
    app.router.add_route('*', '/group/{rest:.*}', evolution)
    app.router.add_route('*', '/message/{rest:.*}', evolution)
    app.router.add_route('*', '/chat/{rest:.*}', evolution)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, '0.0.0.0', 9090).start()
    await asyncio.Event().wait()


if __name__ == '__main__':
    asyncio.run(main())
