// @vitest-environment jsdom
import {fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import LLMPage from './Advanced/LLMPage';
import golden from './__payloads__/LLMPage.json';
vi.mock('axios');
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
beforeEach(()=>{
    vi.clearAllMocks();
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.endsWith('/env')?{
        LOCAL_LLM_CHAT_FORMAT:'chatml',LOCAL_LLM_VOICE_PREAMBLE:{set:true},CUSTOM_SECRET:{set:true},PUBLIC_OTHER:'unchanged',
    }:url.endsWith('/yaml')?{content:'llm: {}'}:{}}));
    vi.mocked(axios.post).mockResolvedValue({data:{}});
});
async function edit() {
    render(<MemoryRouter><LLMPage/></MemoryRouter>);
    const greeting=await screen.findByLabelText('Initial Greeting');
    fireEvent.change(greeting,{target:{value:'Hello from the front desk'}});
    return screen.getByRole('button',{name:'Save Changes'});
}
it('keeps YAML content, scoped env projection, and both endpoints unchanged',async()=>{
    fireEvent.click(await edit());
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith(golden.yaml.endpoint,golden.yaml.body));
    expect(axios.post).toHaveBeenCalledWith(golden.env.endpoint,golden.env.body);
});
it('keeps partial edits, retries the failed write and shows the recorded revision',async()=>{
    let envAttempts=0;
    vi.mocked(axios.post).mockImplementation(async url=>{
        if(url===golden.env.endpoint && envAttempts++===0) throw new Error('Fixture service unavailable');
        return {data:{save_receipt:{revisions:[{rev:url===golden.yaml.endpoint?159:160,target:url}]}}};
    });
    const button=await edit();
    fireEvent.click(button);
    expect((await screen.findByRole('alert')).textContent).toMatch(/YAML saved.*environment failed/i);
    expect((screen.getByLabelText('Initial Greeting') as HTMLInputElement).value).toBe('Hello from the front desk');
    fireEvent.keyDown(window,{key:'s',metaKey:true});
    const receipt=await screen.findByRole('link',{name:'Recorded in Change History'});
    expect(receipt.getAttribute('href')).toBe('/changes?rev=159');
    expect(vi.mocked(axios.post).mock.calls.filter(([url])=>url===golden.yaml.endpoint)).toHaveLength(1);
    expect(vi.mocked(axios.post).mock.calls.filter(([url])=>url===golden.env.endpoint)).toHaveLength(2);
});
it('blocks writing fallback configuration after a failed YAML read',async()=>{
    vi.mocked(axios.get).mockRejectedValue(new Error('synthetic read failure'));
    render(<MemoryRouter><LLMPage/></MemoryRouter>);
    expect((await screen.findByRole('alert')).textContent).toMatch(/load/i);
    expect(screen.queryByRole('button',{name:'Save Changes'})).toBeNull();
    expect(axios.post).not.toHaveBeenCalled();
});
it('resets a partial write to the new server baseline',async()=>{
    const button=await edit();
    vi.mocked(axios.post).mockImplementation(async url=>{
        if(url===golden.env.endpoint) throw new Error('Fixture environment unavailable');
        return {data:{}};
    });
    fireEvent.click(button);
    await screen.findByRole('alert');
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.endsWith('/yaml')?{content:golden.yaml.body.content}:
        url.endsWith('/env')?{LOCAL_LLM_CHAT_FORMAT:'gemma'}:{}}));
    fireEvent.click(screen.getByRole('button',{name:'Reset'}));
    await waitFor(()=>expect((screen.getByLabelText('Chat Format') as HTMLSelectElement).value).toBe('gemma'));
    expect((screen.getByLabelText('Initial Greeting') as HTMLInputElement).value).toBe('Hello from the front desk');
    expect((screen.getByRole('button',{name:'Save Changes'}) as HTMLButtonElement).disabled).toBe(true);
    expect(vi.mocked(axios.post).mock.calls).toHaveLength(2);
});

it('omits an unused global prompt while preserving a greeting with live inheritors',async()=>{
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.includes('section=deprecations')?{
        deprecations:['llm.prompt'],usage:{'llm.initial_greeting':[{slug:'desk',display_name:'Front desk'}]},agent_text:{},unmanaged_routes:false,
    }:url.endsWith('/yaml')?{content:'llm:\n  initial_greeting: Hi\n  prompt: stale prompt\n'}:{}}));
    const save=await edit();
    expect(screen.queryByLabelText('System Prompt')).toBeNull();
    expect(await screen.findByRole('link',{name:'Front desk'})).toHaveProperty('pathname','/agents/desk/edit');
    fireEvent.click(save);
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/config/yaml',{content:'llm:\n  initial_greeting: Hello from the front desk\n',form_save:true,preserve_agent_text:true}));
});

it('saves custom local chat formats and voice preambles to their original environment keys',async()=>{
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.endsWith('/env')?{
        LOCAL_LLM_CHAT_FORMAT:'installed-template',LOCAL_LLM_VOICE_PREAMBLE:'Original voice guidance',LOCAL_LLM_SYSTEM_PROMPT:'Server-specific instructions',
    }:url.endsWith('/yaml')?{content:'llm: {}'}:{}}));
    render(<MemoryRouter><LLMPage/></MemoryRouter>);
    const format=await screen.findByLabelText('Chat Format');
    expect((format as HTMLInputElement).value).toBe('installed-template');
    expect(screen.queryByDisplayValue('Server-specific instructions')).toBeNull();
    fireEvent.change(format,{target:{value:'custom-template-v2'}});
    fireEvent.change(screen.getByLabelText('Voice Preamble'),{target:{value:'Line one\nLine two'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/config/env',{LOCAL_LLM_CHAT_FORMAT:'custom-template-v2',LOCAL_LLM_VOICE_PREAMBLE:'Line one\nLine two'}));
});

it('offers explicit masked replacement for a credential-classified prompting value at its home',async()=>{
    render(<MemoryRouter><LLMPage/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Replace Voice Preamble credential'}));
    fireEvent.change(screen.getByLabelText('Voice Preamble credential'),{target:{value:'fixture-only'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/config/env',{LOCAL_LLM_CHAT_FORMAT:'chatml',LOCAL_LLM_VOICE_PREAMBLE:'fixture-only'}));
    await screen.findByRole('button',{name:'Replace Voice Preamble credential'});
    expect(screen.queryByDisplayValue('fixture-only')).toBeNull();
});
