// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import yaml from 'js-yaml';
import {MemoryRouter} from 'react-router-dom';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import LLMPage from './LLMPage';

vi.mock('axios');
vi.mock('../../hooks/useRestartRequired', () => ({ useRestartRequired: () => ({ restartRequired: false, refetch: vi.fn() }) }));

beforeEach(()=>{vi.resetAllMocks();vi.mocked(axios.post).mockResolvedValue({data:{}});});

it('saves its own environment settings without resending credentials or unrelated settings', async () => {
    vi.mocked(axios.get).mockImplementation(async url => ({ data: url.endsWith('/env') ? {
        LOCAL_LLM_CHAT_FORMAT: 'chatml', LOCAL_LLM_VOICE_PREAMBLE: { set: true }, CUSTOM_SECRET: { set: true }, ASTERISK_HOST: 'example.invalid',
    } : url.endsWith('/yaml') ? { content: '{}' } : {} }));
    vi.mocked(axios.post).mockResolvedValue({ data: {} });
    render(<MemoryRouter><LLMPage /></MemoryRouter>);
    const save = await screen.findByRole('button', { name: 'Save Changes' });
    expect((screen.getByPlaceholderText(/You are a voice assistant/) as HTMLTextAreaElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Initial Greeting'),{target:{value:'Hello'}});
    fireEvent.click(save);
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/config/env', { LOCAL_LLM_CHAT_FORMAT: 'chatml' }));
});

it('keeps runtime controls and routes fallback editing to Agents Defaults', async () => {
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url.endsWith('/yaml')
            ? { content: 'llm: {initial_greeting: Hello, prompt: Keep}' }
            : {},
    }));
    render(
        <MemoryRouter>
            <LLMPage scope="runtime" />
        </MemoryRouter>
    );
    expect(await screen.findByLabelText('Chat Format')).toBeTruthy();
    expect(screen.queryByLabelText('Initial Greeting')).toBeNull();
    expect(
        screen
            .getByRole('link', {
                name: 'Greeting and prompt fallbacks moved to Agents → Defaults →',
            })
            .getAttribute('href')
    ).toBe('/agents?tab=defaults');
});

it('isolates Defaults from local and environment reads and writes while preserving YAML and receipts',async()=>{
 const original={llm:{initial_greeting:'Hello',prompt:'Keep'},providers:{local:{tool_call_policy:'strict',custom:'keep'}},other:'unchanged'};
 vi.mocked(axios.get).mockImplementation(async url=>{
  if(url==='/api/config/yaml')return {data:{content:yaml.dump(original)}};
  if(url.includes('deprecations'))return {data:{deprecations:[],usage:{},agent_text:{},unmanaged_routes:true}};
  throw new Error('Unexpected local or environment read: '+url);
 });
 vi.mocked(axios.post).mockResolvedValue({data:{save_receipt:{revisions:[{rev:42,target:'yaml'}]}}});
 render(<MemoryRouter><LLMPage scope="defaults" agentCount={3}/></MemoryRouter>);
 fireEvent.change(await screen.findByLabelText('Initial greeting (fallback)'),{target:{value:'New fallback'}});
 expect(screen.queryByLabelText('Chat Format')).toBeNull();expect(screen.queryByLabelText('Tool Policy Override')).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
 expect(await screen.findByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=42');
 expect(vi.mocked(axios.get).mock.calls.map(([url])=>url).filter(url=>url!=='/api/config/yaml'&&!url.includes('deprecations'))).toEqual([]);
 expect(axios.post).toHaveBeenCalledTimes(1);const [url,body]=vi.mocked(axios.post).mock.calls[0];expect(url).toBe('/api/config/yaml');
 expect(yaml.load((body as {content:string}).content)).toEqual({...original,llm:{...original.llm,initial_greeting:'New fallback'}});
});
it('hosts only the local controls and preserves hidden fallback text when saving the original local keys',async()=>{
 const original={llm:{initial_greeting:'Hidden hello',prompt:'Hidden instructions'},providers:{local:{tool_call_policy:'auto',custom:'keep'}}};
 vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/config/yaml'?{content:yaml.dump(original)}:url==='/api/config/env'?{LOCAL_LLM_CHAT_FORMAT:'chatml',LOCAL_LLM_VOICE_PREAMBLE:'Speak clearly',UNRELATED_SECRET:'never write'}:url.includes('deprecations')?{deprecations:[],usage:{},agent_text:{},unmanaged_routes:true}:{}}));
 render(<MemoryRouter><LLMPage scope="local"/></MemoryRouter>);
 fireEvent.change(await screen.findByLabelText('Chat Format'),{target:{value:'gemma'}});
 fireEvent.change(screen.getByLabelText('Tool Policy Override'),{target:{value:'strict'}});
 expect(screen.queryByLabelText('Initial Greeting')).toBeNull();expect(screen.queryByLabelText('System Prompt')).toBeNull();expect(screen.getByLabelText('Structured Tool Gateway')).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
 await waitFor(()=>expect(axios.post).toHaveBeenCalledTimes(2));
 expect(axios.post).toHaveBeenCalledWith('/api/config/env',{LOCAL_LLM_CHAT_FORMAT:'gemma',LOCAL_LLM_VOICE_PREAMBLE:'Speak clearly'});
 const body=vi.mocked(axios.post).mock.calls.find(([url])=>url==='/api/config/yaml')![1] as {content:string};
 expect(yaml.load(body.content)).toEqual({...original,providers:{local:{...original.providers.local,tool_call_policy:'strict'}}});
});

it('withdraws optional runtime health after the direct observation expires', async () => {
    const details = {
        runtime_mode: 'minimal', models: {llm: {loaded: false}},
        pipeline_llm: {provider: 'remote', local: false, builtin_llm_needed: false, usage_valid_for_ms: 500},
    };
    vi.mocked(axios.get).mockImplementation(async url => ({data:
        url.endsWith('/live-status') ? {components: {local_ai_server: {state: 'ready', freshness: 'fresh', details}}}
        : url.endsWith('/yaml') ? {content: 'providers: {local: {enabled: true}}'} : {}
    }));
    vi.useFakeTimers();
    try {
        const view = render(<MemoryRouter><LLMPage scope="local" /></MemoryRouter>);
        await act(async () => {});
        expect(screen.queryByText('usage unconfirmed')).toBeNull();
        await act(async () => { await vi.advanceTimersByTimeAsync(501); });
        expect(screen.getByText('usage unconfirmed')).toBeInTheDocument();
        view.unmount();
    } finally {
        vi.useRealTimers();
    }
});
