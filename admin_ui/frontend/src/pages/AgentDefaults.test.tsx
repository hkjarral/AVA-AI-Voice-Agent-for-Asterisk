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
