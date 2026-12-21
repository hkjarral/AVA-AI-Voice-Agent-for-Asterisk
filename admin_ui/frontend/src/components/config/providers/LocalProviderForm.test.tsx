// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import LocalProviderForm from './LocalProviderForm';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const models = { stt: { loaded: true, path: '/app/models/stt/whisper' }, llm: { loaded: false, path: '/app/models/llm/phi-3-mini.gguf', config: { context: 2048, max_tokens: 64 } }, tts: { loaded: true, path: '/app/models/tts/kokoro' } };

function show(details: Record<string, unknown>) {
  vi.mocked(axios.get).mockImplementation(async (url: string) => ({ data: url === '/api/system/live-status'
    ? { components: { local_ai_server: { state: 'ready', freshness: 'fresh', details } } }
    : url.includes('/models') ? { stt: {}, tts: {}, llm: [] } : {} }));
  render(<MemoryRouter><LocalProviderForm config={{ capabilities: ['stt', 'llm', 'tts'] }} onChange={vi.fn()} /></MemoryRouter>);
}

it('shows the pipeline LLM and its limits instead of the unused built-in LLM in minimal mode', async () => {
  show({ runtime_mode: 'minimal', models, pipeline_llm: { pipeline: 'local_hybrid', provider: 'native_llm', local: false, model: 'big-model', max_tokens: 200, context: null, builtin_llm_needed: false } });
  expect(await screen.findByText('native_llm')).toBeTruthy();
  expect(screen.getByText('Pipeline: local_hybrid')).toBeTruthy();
  expect(screen.getByText('big-model · max 200 tokens · context is set on the LLM server')).toBeTruthy();
  expect(screen.queryByText('phi-3-mini.gguf')).toBeNull();
});

it('keeps the built-in LLM row when another enabled pipeline needs it', async () => {
  show({ runtime_mode: 'minimal', models, pipeline_llm: { pipeline: 'local_hybrid', provider: 'native_llm', local: false, builtin_llm_needed: true } });
  expect(await screen.findByText('phi-3-mini.gguf')).toBeTruthy();
  expect(screen.queryByText('Pipeline: local_hybrid')).toBeNull();
});

it('keeps the built-in LLM row in full mode', async () => {
  show({ runtime_mode: 'full', models, pipeline_llm: { pipeline: 'local_hybrid', provider: 'native_llm', local: false, builtin_llm_needed: false } });
  expect(await screen.findByText('phi-3-mini.gguf')).toBeTruthy();
  expect(screen.queryByText('Pipeline: local_hybrid')).toBeNull();
});
