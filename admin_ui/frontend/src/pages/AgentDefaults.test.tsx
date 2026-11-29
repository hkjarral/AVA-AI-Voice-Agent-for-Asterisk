// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import yaml from 'js-yaml';
import AgentDefaults from './AgentDefaults';
vi.mock('axios');
beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(axios.get).mockImplementation(async url => ({
        data: url.includes('deprecations')
            ? {
                  deprecations: [],
                  unmanaged_routes: false,
                  agent_text: {},
                  usage: {
                      'llm.initial_greeting': [{ slug: 'desk', display_name: 'Front desk' }],
                      'llm.prompt': [{ slug: 'desk', display_name: 'Front desk' }],
                  },
              }
            : { content: 'llm:\n  initial_greeting: Hello\n  prompt: Be useful\nother: keep\n' },
    }));
    vi.mocked(axios.post).mockResolvedValue({
        data: { save_receipt: { revisions: [{ rev: 42, target: 'yaml' }] } },
    });
});
it('shows authoritative usage names and saves the existing fallback keys', async () => {
    render(
        <MemoryRouter>
            <AgentDefaults
                agents={[
                    {
                        slug: 'desk',
                        display_name: 'Front desk',
                        provider: 'local',
                        prompt: '',
                        is_active: 1,
                        is_default: 0,
                        is_operator_managed: 1,
                    },
                ]}
            />
        </MemoryRouter>
    );
    const greeting = await screen.findByLabelText('Initial greeting (fallback)');
    expect(await screen.findAllByText(/Used by 1 of 1 agents/)).toHaveLength(2);
    fireEvent.change(greeting, { target: { value: 'New greeting' } });
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalled());
    const [url, body] = vi.mocked(axios.post).mock.calls[0] as [string, { content: string }];
    expect(url).toBe('/api/config/yaml');
    expect(yaml.load(body.content)).toEqual({
        llm: { initial_greeting: 'New greeting', prompt: 'Be useful' },
        other: 'keep',
    });
    expect(await screen.findByRole('link', { name: 'Recorded in Change History' })).toHaveAttribute(
        'href',
        '/changes?rev=42'
    );
});

it('retains a failed Defaults draft for retry without an environment save',async()=>{
    vi.mocked(axios.post).mockRejectedValueOnce(new Error('Write failed')).mockResolvedValueOnce({data:{save_receipt:{revisions:[{rev:43,target:'yaml'}]}}});
    render(<MemoryRouter><AgentDefaults agents={[]}/></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText('Initial greeting (fallback)'),{target:{value:'Retry greeting'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('Write failed');
    expect(screen.getByLabelText('Initial greeting (fallback)')).toHaveValue('Retry greeting');
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=43');
    expect(vi.mocked(axios.post).mock.calls.every(([url])=>url==='/api/config/yaml')).toBe(true);
    expect(vi.mocked(axios.get).mock.calls.some(([url])=>url==='/api/config/env')).toBe(false);
});

it.each([0,1])('keeps both fallback fields editable with %i inheriting agents and one usage line each',async count=>{
    const users=count?[{slug:'desk',display_name:'Front desk'}]:[];
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.includes('deprecations')?{
        deprecations:count?[]:['llm.initial_greeting','llm.prompt'],unmanaged_routes:false,agent_text:{},usage:{'llm.initial_greeting':users,'llm.prompt':users},
    }:{content:'llm:\n  initial_greeting: Hello\n  prompt: Be useful\nother: keep\n'}}));
    const agents=Array.from({length:13},(_,index)=>({slug:'agent-'+index,display_name:'Agent '+index,provider:'local',prompt:'',is_active:1,is_default:0,is_operator_managed:1}));
    render(<MemoryRouter><AgentDefaults agents={agents}/></MemoryRouter>);
    const greeting=await screen.findByLabelText('Initial greeting (fallback)');
    const prompt=screen.getByLabelText('System prompt (fallback)');
    await waitFor(()=>expect(screen.getAllByText(new RegExp(`Used by ${count} of 13 agents`))).toHaveLength(2));
    expect(greeting).toBeEnabled();expect(prompt).toBeEnabled();
    expect(screen.getAllByText(/^Used by/)).toHaveLength(2);
    if(count)expect(screen.getAllByRole('link',{name:'Front desk'})).toHaveLength(2);
    fireEvent.change(greeting,{target:{value:'New zero-safe greeting'}});
    fireEvent.change(prompt,{target:{value:'New zero-safe prompt'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByRole('link',{name:'Recorded in Change History'})).toHaveAttribute('href','/changes?rev=42');
    expect(axios.post).toHaveBeenCalledTimes(1);
    const [url,body]=vi.mocked(axios.post).mock.calls[0] as [string,{content:string}];
    expect(url).toBe('/api/config/yaml');expect(yaml.load(body.content)).toEqual({llm:{initial_greeting:'New zero-safe greeting',prompt:'New zero-safe prompt'},other:'keep'});
    expect(vi.mocked(axios.get).mock.calls.every(([url])=>url==='/api/config/yaml'||url==='/api/system/config-state'||url.includes('deprecations'))).toBe(true);
});
it('matches the Defaults mock: one intro line, no stale per-agent sentence, header save kept', async () => {
    render(<MemoryRouter><AgentDefaults agents={[]} /></MemoryRouter>);
    const greeting = await screen.findByLabelText('Initial greeting (fallback)');
    expect(screen.getByRole('heading', { level: 1, name: 'Agent defaults' })).toBeVisible();
    expect(screen.getByText(/Fallbacks used when an agent leaves a field empty/)).toBeVisible();
    expect(screen.queryByText('Settings')).toBeNull();
    expect(screen.queryByText(/Greeting and prompt are set per agent/)).toBeNull();
    expect(screen.queryByRole('heading', { name: 'Default Parameters' })).toBeNull();
    expect(screen.queryByText('The core personality and instructions for the AI.')).toBeNull();
    // Settings writes stay in the header save bar (saveBehaviour guard), not the mock's bottom row.
    const save = screen.getByRole('button', { name: 'Save Changes' });
    expect(save.compareDocumentPosition(greeting) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    // The apply hint arrives with the saved toast; the header row never carries it.
    expect(screen.queryByText('Applies to new calls')).toBeNull();
    await screen.findAllByText(/^Used by/);
    expect(screen.queryByRole('button', { name: 'Help' })).toBeNull();
    for (const line of screen.getAllByText(/^Used by/)) expect(line.parentElement?.querySelector('button')).toBeNull();
});
