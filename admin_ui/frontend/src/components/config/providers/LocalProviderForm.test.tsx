// @vitest-environment jsdom
import { afterEach, expect, it, vi } from 'vitest';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import LocalProviderForm from './LocalProviderForm';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));
afterEach(() => { cleanup(); vi.resetAllMocks(); });

const models = { stt: { loaded: true, path: '/app/models/stt/whisper' }, llm: { loaded: false, path: '/app/models/llm/phi-3-mini.gguf', config: { context: 2048, max_tokens: 64 } }, tts: { loaded: true, path: '/app/models/tts/kokoro' } };

function show(details: Record<string, unknown>) {
  vi.mocked(axios.get).mockImplementation(async (url: string) => ({ data: url === '/api/system/live-status'
    ? { generated_at: new Date().toISOString(), components: { local_ai_server: { state: 'ready', freshness: 'fresh', details } } }
    : url.includes('/models') ? { stt: {}, tts: {}, llm: [] } : {} }));
  render(<MemoryRouter><LocalProviderForm config={{ capabilities: ['stt', 'llm', 'tts'] }} onChange={vi.fn()} /></MemoryRouter>);
}

it('shows the pipeline LLM and its limits instead of the unused built-in LLM in minimal mode', async () => {
  show({ runtime_mode: 'minimal', models, pipeline_llm: { pipeline: 'local_hybrid', provider: 'native_llm', local: false, model: 'big-model', max_tokens: 200, context: null, builtin_llm_needed: false, usage_valid_for_ms: 30000 } });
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
  show({ runtime_mode: 'full', models, pipeline_llm: { pipeline: 'local_hybrid', provider: 'native_llm', local: false, builtin_llm_needed: false, usage_valid_for_ms: 30000 } });
  expect(await screen.findByText('phi-3-mini.gguf')).toBeTruthy();
  expect(screen.queryByText('Pipeline: local_hybrid')).toBeNull();
});

it('expires the unused LLM claim without fetching again', async () => {
  show({ runtime_mode: 'minimal', models, pipeline_llm: { pipeline: 'local_hybrid', provider: 'native_llm', local: false, builtin_llm_needed: false, usage_valid_for_ms: 150 } });
  expect(await screen.findByText('native_llm')).toBeTruthy();
  const requests = vi.mocked(axios.get).mock.calls.length;
  await waitFor(() => expect(screen.queryByText('native_llm')).toBeNull());
  expect(screen.getByText('phi-3-mini.gguf')).toBeTruthy();
  expect(vi.mocked(axios.get).mock.calls.length).toBe(requests);
});

it('does not accept an exemption copied into legacy health fallback', async () => {
  const details={runtime_mode:'minimal',models,pipeline_llm:{pipeline:'local_hybrid',provider:'native_llm',local:false,builtin_llm_needed:false,usage_valid_for_ms:30000}};
  vi.mocked(axios.get).mockImplementation(async (url: string) => ({data:url==='/api/system/live-status'?{}:url==='/api/system/health'?{local_ai_server:{status:'connected',details}}:{stt:{},tts:{},llm:[]}}));
  render(<MemoryRouter><LocalProviderForm config={{capabilities:['stt','llm','tts']}} onChange={vi.fn()}/></MemoryRouter>);
  expect(await screen.findByText('phi-3-mini.gguf')).toBeTruthy();
  expect(screen.queryByText('native_llm')).toBeNull();
});

it.each(['live','fallback'])('rejects a superseded refresh from %s after a newer result',async oldSource=>{
 let refresh!:()=>void;
 const intervals=vi.spyOn(globalThis,'setInterval').mockImplementation((callback,delay)=>{if(delay===15000)refresh=callback as ()=>void;return 1 as any;});
 let resolveLive!: (value:unknown)=>void;
 let resolveHealth!: (value:unknown)=>void;
 const oldLive=new Promise(resolve=>{resolveLive=resolve;});
 const oldHealth=new Promise(resolve=>{resolveHealth=resolve;});
 let liveReads=0,healthReads=0;
 const proof={runtime_mode:'minimal',models,pipeline_llm:{pipeline:'local_hybrid',provider:'native_llm',local:false,builtin_llm_needed:false,usage_valid_for_ms:30000}};
 vi.mocked(axios.get).mockImplementation(async (url:string)=>{
  if(url==='/api/system/live-status')return ++liveReads===2?oldLive:{data:{components:{local_ai_server:{state:'ready',details:{runtime_mode:'minimal',models}}}}};
  if(url==='/api/system/health')return ++healthReads===2?oldHealth:{data:{local_ai_server:{status:'connected',details:{models}}}};
  return {data:{stt:{},tts:{},llm:[]}};
 });
 render(<MemoryRouter><LocalProviderForm config={{capabilities:['stt','llm','tts']}} onChange={vi.fn()}/></MemoryRouter>);
 await act(async()=>{});
 await act(async()=>{refresh(); refresh();});
 expect(liveReads).toBe(2);
 expect(healthReads).toBe(2);
 await act(async()=>{fireEvent.click(screen.getByTitle('Refresh status'));});
 expect(liveReads).toBe(3);
 intervals.mockRestore();
 expect(await screen.findByText('phi-3-mini.gguf')).toBeTruthy();
 await act(async()=>{
  resolveLive({data:oldSource==='live'?{components:{local_ai_server:{state:'ready',details:proof}}}:{}});
  resolveHealth({data:{local_ai_server:{status:'connected',details:proof}}});
 });
 expect(screen.queryByText('native_llm')).toBeNull();
 expect(screen.getByText('phi-3-mini.gguf')).toBeTruthy();
});
