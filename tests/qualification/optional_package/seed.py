"""Create synthetic operator through production stores and configure native channels."""
from contextlib import closing
import json
import secrets
from agents_store import AgentsStore
from services.accounts import AccountStore
from services import bot_control, chat_channels

store = AccountStore()
try:
    account = store.create('synthetic-operator', secrets.token_urlsafe(24), 'admin')
except ValueError:
    account = next(a for a in store.list() if a.username == 'synthetic-operator')
with closing(store._connect()) as db:
    generation = db.execute('SELECT generation FROM bot_install WHERE id=1').fetchone()[0]
bot_control.configure({'expected': generation, 'enabled': True,
    'telegram_token': '90001:SYNTHETIC_QUALIFICATION_TOKEN_ONLY'}, actor=account.id)
for channel, payload in {
    'slack': {'app_token': 'xapp-synthetic-qualification', 'bot_token': 'xoxb-synthetic-qualification'},
    'whatsapp': {'url': 'http://evolution-api:9090', 'instance': 'synthetic',
        'mode': 'WHATSAPP-BAILEYS', 'sending_number': '12025550101',
        'api_key': 'synthetic-qualification-only', 'risk_acknowledged': True},
}.items():
    with closing(store._connect()) as db:
        generation = db.execute('SELECT generation FROM chat_channel_settings WHERE channel=?', (channel,)).fetchone()[0]
    chat_channels.configure(channel, {'expected': generation, 'enabled': True, **payload}, actor=account.id)
with AgentsStore() as agents:
    for name, slug in (('Synthetic Primary', 'synthetic_primary'), ('Synthetic Secondary', 'synthetic_secondary')):
        if not agents.get_by_slug(slug):
            agents.create(display_name=name, slug=slug, provider='local', prompt='Synthetic offline qualification.', greeting='Synthetic hello.')
print(json.dumps({'account_id': account.id}))
