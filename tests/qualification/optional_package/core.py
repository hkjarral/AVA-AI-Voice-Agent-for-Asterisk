"""Prepare empty synthetic project files, then run the production Admin ASGI app."""
import os
from pathlib import Path
import uvicorn

root = Path('/app/project')
(root / 'config').mkdir(parents=True, exist_ok=True)
(root / 'data/operator').mkdir(parents=True, exist_ok=True)
(root / 'media').mkdir(exist_ok=True)
config = root / 'config/ai-agent.yaml'
if not config.exists():
    config.write_text('''default_provider: local
providers:
  synthetic_llm:
    type: openai
    enabled: true
    chat_model: synthetic-offline
    chat_base_url: http://127.0.0.1:15000/v1
operator_assistant:
  enabled: true
  provider: synthetic_llm
  agent:
    enabled: true
''')
(root / '.env').touch()
(root / 'config/ai-agent.local.yaml').touch()
from services import telegram_admin
telegram_admin.API = os.getenv('QUALIFICATION_PEER_ORIGIN', 'http://10.253.240.5:9090')
import functools, traceback
from api import chat_gateway
_original_handle = chat_gateway.handle_message
@functools.wraps(_original_handle)
async def diagnostic_handle(*args, **kwargs):
    try:
        return await _original_handle(*args, **kwargs)
    except Exception:
        traceback.print_exc()
        raise
chat_gateway.handle_message = diagnostic_handle
uvicorn.run('main:app', host='0.0.0.0', port=3003, http='services.proxy_peer:PeerAwareHTTPProtocol')
