from unittest.mock import AsyncMock
import pytest
from src.config import OpenAIProviderConfig, DeepgramProviderConfig
from src.pipelines.openai import OpenAILLMAdapter, OpenAISTTAdapter, OpenAITTSAdapter
from src.pipelines.deepgram import DeepgramTTSAdapter
from src.pipelines.deepgram_flux import DeepgramFluxSTTAdapter

CASES = [
    (OpenAILLMAdapter, 'openai_llm', OpenAIProviderConfig, 'chat_base_url', 'https://api.openai.com/v1'),
    (OpenAISTTAdapter, 'openai_stt', OpenAIProviderConfig, 'stt_base_url', 'https://api.openai.com/v1/audio/transcriptions'),
    (OpenAITTSAdapter, 'openai_tts', OpenAIProviderConfig, 'tts_base_url', 'https://api.openai.com/v1/audio/speech'),
    (DeepgramTTSAdapter, 'deepgram_tts', DeepgramProviderConfig, 'base_url', 'https://api.deepgram.com'),
    (DeepgramFluxSTTAdapter, 'deepgram_flux_stt', DeepgramProviderConfig, 'base_url', 'wss://api.deepgram.com/v2/listen'),
]

@pytest.mark.asyncio
@pytest.mark.parametrize('cls,key,config_cls,url_key,original', CASES)
@pytest.mark.parametrize('layer', ['runtime', 'pipeline'])
@pytest.mark.parametrize('override', ['https://custom.test/v1', 'https://api.openai.com:9443/v1', 'http://127.0.0.1:8080/v1'])
async def test_inherited_provider_key_not_sent_after_origin_override(cls,key,config_cls,url_key,original,override,layer):
    adapter = cls(key, None, config_cls(api_key='saved-key', **{url_key:original}), {url_key:override} if layer == 'pipeline' else {})
    adapter._test_http_connection = AsyncMock()
    adapter._test_websocket_connection = AsyncMock()
    result = await adapter.validate_connectivity({url_key: override} if layer == 'runtime' else {})
    assert not result['healthy']
    adapter._test_http_connection.assert_not_awaited()
    adapter._test_websocket_connection.assert_not_awaited()

@pytest.mark.asyncio
@pytest.mark.parametrize('cls,key,config_cls,url_key,original', CASES)
@pytest.mark.parametrize('pairing', ['same-origin', 'runtime-key', 'configured-private', 'pipeline-pair'])
async def test_probe_key_preserves_configured_pairing(cls,key,config_cls,url_key,original,pairing):
    private = 'wss://private.test:8443/probe' if key == 'deepgram_flux_stt' else 'http://127.0.0.1:8080/v1'
    configured = private if pairing == 'configured-private' else original
    pipeline = {url_key:private, 'api_key':'pipeline-key'} if pairing == 'pipeline-pair' else {}
    adapter = cls(key, None, config_cls(api_key='saved-key', **{url_key:configured}), pipeline)
    adapter._test_http_connection = AsyncMock(return_value={'healthy':True})
    adapter._test_websocket_connection = AsyncMock(return_value={'healthy':True})
    options = {url_key:original + '/other'} if pairing == 'same-origin' else {}
    if pairing == 'runtime-key': options = {url_key:private,'api_key':'endpoint-key'}
    result = await adapter.validate_connectivity(options)
    assert result['healthy'], result
    assert adapter._test_http_connection.await_count + adapter._test_websocket_connection.await_count == 1


@pytest.mark.asyncio
async def test_realtime_tts_rejects_inherited_key_at_overridden_origin():
    adapter = OpenAITTSAdapter('openai_tts', None, OpenAIProviderConfig(api_key='saved-key'))
    adapter._realtime_tts.validate_session = AsyncMock()
    result = await adapter.validate_connectivity({'tts_model':'gpt-realtime-tts', 'tts_realtime_base_url':'wss://custom.test/realtime'})
    assert not result['healthy']
    adapter._realtime_tts.validate_session.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', ['telnyx', 'minimax'])
async def test_independent_http_overrides_reject_inherited_key(provider):
    from src.config import TelnyxLLMProviderConfig, MiniMaxLLMProviderConfig
    from src.pipelines.telnyx import TelnyxLLMAdapter
    from src.pipelines.minimax import MiniMaxLLMAdapter
    cls, config_cls = (TelnyxLLMAdapter, TelnyxLLMProviderConfig) if provider == 'telnyx' else (MiniMaxLLMAdapter, MiniMaxLLMProviderConfig)
    adapter = cls(provider + '_llm', None, config_cls(api_key='saved-key'))
    adapter._ensure_session = AsyncMock()
    result = await adapter.validate_connectivity({'chat_base_url':'https://custom.test/v1'})
    assert not result['healthy']
    assert 'overriding' in result['error']
    adapter._ensure_session.assert_not_awaited()
