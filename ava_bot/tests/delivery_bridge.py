# SPDX-License-Identifier: Elastic-2.0
"""Offline JSON bridge for Core/component contract tests; no native transport I/O."""
import asyncio
import json
import sys

from ava_bot.channels.base import SentRef
from ava_bot.channels.feed import command_for, operator_buttons
from ava_bot.scheduler import DeliveryScheduler
from ava_bot.tests.test_scheduler import Channel

LIMIT = 65536


def receive():
    raw = sys.stdin.buffer.readline(LIMIT + 1)
    if not raw or len(raw) > LIMIT:
        raise ValueError('Missing or oversized fixture frame')
    return json.loads(raw)


def send(frame):
    raw = json.dumps(frame).encode() + b'\n'
    if len(raw) > LIMIT:
        raise ValueError('Oversized fixture output')
    sys.stdout.buffer.write(raw)
    sys.stdout.buffer.flush()


async def run():
    setup = receive()
    if setup['mode'] == 'buttons':
        send({'kind': 'result', 'value': operator_buttons(setup['version'])})
        return
    assert setup['mode'] == 'deliver'
    native = Channel(setup['channel'])
    if setup['channel'] == 'whatsapp':
        native.mode = 'WHATSAPP-BAILEYS'
    cards = []

    async def send_card(room, card):
        cards.append({'room': room, 'kind': card.kind, 'buttons': len(card.buttons),
                      'commands': [command_for(button) for button in card.buttons]})
        return SentRef(room, '42')

    if setup.get('capture_cards'):
        native.send_card = send_card

    class Core:
        async def post(self, path, body):
            assert path == '/internal/chat/deliveries'
            send({'kind': 'request', 'path': path, 'body': body})
            return receive()

    scheduler = DeliveryScheduler(Core())
    for _ in range(2):
        await scheduler.poll(native, setup['scope'], current=lambda: True, licensed=lambda: True,
                             operator_buttons=setup.get('operator_buttons', []))
    send({'kind': 'result', 'value': {'calls': native.calls, 'cards': cards}})


if __name__ == '__main__':
    asyncio.run(run())
