// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import referenceErrors from '../../pages/__payloads__/referenceErrors.json';
import {MemoryRouter} from 'react-router-dom';
import type {ReactElement} from 'react';
import { StrictMode } from 'react';
import { act, render as testingRender, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import AgentForm, { type Agent } from './AgentForm';

const render = (ui: ReactElement) => testingRender(ui,{wrapper:MemoryRouter});
vi.mock('axios');
import { getActivity } from '../ui/notify';
// Save errors are reported through notify(); toast rendering is mocked here, so read the recorded entry.
const latestError = () => getActivity().entries[0]?.message ?? '';
vi.mock('sonner', () => ({ toast: { error: vi.fn(), success: vi.fn(), custom: vi.fn() } }));
const agent: Agent = {
    slug: 'sales', display_name: 'Sales', provider: 'managed', voice: 'keep-this-voice',
    prompt: 'Keep the prompt', is_active: 1, is_default: 1, is_operator_managed: 0,
    email_enabled: null, tools_json: '["hangup_call"]',
    extra_json: '{"future_setting":{"keep":true},"no_input":{"initial_timeout_sec":42}}',
    tool_configs_json: '{"transfer":{"destination_policy":"selected","destination_keys":["sales"]}}',
};

beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(axios.get).mockImplementation(async url => ({ data: String(url).endsWith('/yaml')
        ? { content: 'providers:\n  managed:\n    type: elevenlabs_agent\n    enabled: true\n' }
        : String(url).endsWith('/meta') ? { providers: [{ name: 'managed', kind: 'elevenlabs_agent', voice_mode: 'platform_managed', voices: [] }] }
        : { tools: [{ name: 'hangup_call', phase: 'in_call', source: 'builtin' }] } }));
    vi.mocked(axios.patch).mockResolvedValue({ data: agent });
});

describe('Agent settings', () => {
    it('keeps a restored non-Google repair field mounted through clearing and typing a region', async () => {
        const restored = {...agent, extra_json: '{"input_language_codes":["uk_UA"]}'};
        const saved = vi.fn();
        render(<AgentForm isOpen agent={restored} onClose={vi.fn()} onSaved={saved} />);
        const input = await screen.findByDisplayValue('uk_UA');
        await userEvent.clear(input);
        await userEvent.type(input, 'uk-UA');
        expect(input).toHaveValue('uk-UA');
        await userEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
        await waitFor(() => expect(saved).toHaveBeenCalledOnce());
        const patch = vi.mocked(axios.patch).mock.calls[0][1] as { extra_json: string };
        expect(JSON.parse(patch.extra_json)).toEqual({input_language_codes: ['uk-UA']});
    });

    it('saves caller languages for a named Google instance, preserving unrelated extras', async () => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url, config) => String(url).endsWith('/yaml')
            ? Promise.resolve({data: {content: 'providers:\n  desk:\n    type: google_live\n    enabled: true\n'}})
            : originalGet(url, config));
        const saved = vi.fn();
        render(<AgentForm isOpen agent={{...agent, provider: 'desk'}} onClose={vi.fn()} onSaved={saved} />);
        const languages = await screen.findByRole('textbox', {name: /Caller languages/});
        await userEvent.type(languages, 'uk_UA');
        await userEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
        await waitFor(() => expect(latestError()).toMatch(/caller languages/));
        expect(axios.patch).not.toHaveBeenCalled();
        await userEvent.clear(languages);
        await userEvent.type(languages, 'uk-UA, ru-RU');
        await userEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
        await waitFor(() => expect(saved).toHaveBeenCalledOnce());
        const patch = vi.mocked(axios.patch).mock.calls[0][1] as { extra_json: string };
        expect(JSON.parse(patch.extra_json)).toEqual({
            ...JSON.parse(agent.extra_json!), input_language_codes: ['uk-UA', 'ru-RU'],
        });
    });

    it.each(['deleted', 'disabled'])('allows unrelated saves when the fallback is %s', async unavailable => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url, config) => String(url).endsWith('/yaml')
            ? Promise.resolve({ data: { content: `providers:\n  managed:\n    type: elevenlabs_agent\n    enabled: true\ntools:\n  transfer:\n    enabled: ${unavailable !== 'disabled'}\n    destinations: {}\n` } })
            : originalGet(url, config));
        const savedFallback = { ...agent, extra_json: JSON.stringify({
            no_input: { timeout_action: 'transfer', fallback_destination: 'sales' },
        }) };
        render(<AgentForm isOpen agent={savedFallback} onClose={vi.fn()} onSaved={vi.fn()} />);
        await userEvent.click(screen.getByRole('button', { name: 'Female' }));
        await userEvent.click(screen.getByRole('button', { name: /Save changes/i }));
        await waitFor(() => expect(axios.patch).toHaveBeenCalledWith('/api/agents/sales', { avatar_preset: 'female' }));
    });

    it('rejects an unavailable fallback when its settings change', async () => {
        const savedFallback = { ...agent, extra_json: JSON.stringify({
            no_input: { timeout_action: 'transfer', fallback_destination: 'deleted' },
        }) };
        render(<AgentForm isOpen agent={savedFallback} initialSection="advanced" onClose={vi.fn()} onSaved={vi.fn()} />);
        await userEvent.click(screen.getByText('Caller Inactivity Overrides'));
        await userEvent.type(screen.getByLabelText('Transfer message'), 'Please hold.');
        await userEvent.click(screen.getByRole('button', { name: /Save changes/i }));
        await waitFor(() => expect(latestError()).toContain('Choose an available fallback destination within this Agent’s transfer scope'));
        expect(axios.patch).not.toHaveBeenCalled();
    });

    it('saves inbound fallback settings without enabling an AI transfer tool', async () => {
        vi.mocked(axios.get).mockImplementation(async url => ({ data: String(url).endsWith('/yaml')
            ? { content: 'providers:\n  managed:\n    type: elevenlabs_agent\n    enabled: true\ntools:\n  transfer:\n    destinations:\n      sales:\n        type: queue\n        target: "600"\n' }
            : String(url).endsWith('/meta') ? { providers: [] }
            : { tools: [{ name: 'hangup_call', phase: 'in_call', source: 'builtin' }] } }));
        const saved = vi.fn();
        render(<AgentForm isOpen agent={agent} initialSection="advanced" onClose={vi.fn()} onSaved={saved} />);
        await userEvent.click(screen.getByText('Caller Inactivity Overrides'));
        await userEvent.selectOptions(screen.getByLabelText('Inbound timeout action'), 'transfer');
        await userEvent.selectOptions(screen.getByLabelText('Fallback destination'), 'sales');
        expect(screen.getByLabelText('Transfer message')).toBeVisible();
        expect(screen.queryByLabelText('Final Message')).not.toBeInTheDocument();
        await userEvent.click(screen.getByRole('button', { name: /Save changes/i }));
        await waitFor(() => expect(saved).toHaveBeenCalledOnce());
        const payload = vi.mocked(axios.patch).mock.calls[0][1] as Record<string, unknown>;
        const extra = JSON.parse(payload.extra_json as string);
        expect(extra.no_input).toEqual({ initial_timeout_sec: 42, timeout_action: 'transfer', fallback_destination: 'sales' });
        expect(extra.future_setting).toEqual({ keep: true });
        expect(payload.tools_json).toBeUndefined();
    });
    it('uses a named hosted instance and the local draft prompt to explain Knowledge availability', async () => {
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url, config) => String(url).endsWith('/knowledge/tree')
            ? Promise.resolve({ data: { folders: ['Desk'] } }) : originalGet(url, config));
        render(<AgentForm isOpen agent={{ ...agent, prompt: '', tool_configs_json: '{"search_knowledge":{"folders":["Desk"]}}' }}
            initialSection="tools" onClose={vi.fn()} onSaved={vi.fn()} />);
        expect(await screen.findByText('search_knowledge(query: string)')).toBeVisible();
        expect(screen.getByText(/Knowledge is inactive until you save a local prompt/)).toBeVisible();
        await userEvent.click(screen.getByRole('tab', { name: 'Conversation' }));
        await userEvent.type(screen.getByLabelText('Prompt'), 'Use the desk handbook.');
        await userEvent.click(screen.getByRole('tab', { name: 'Tools' }));
        expect(screen.getByText('search_knowledge(query: string)')).toBeVisible();
        expect(screen.queryByText(/Knowledge is inactive until you save a local prompt/)).not.toBeInTheDocument();
        expect(axios.patch).not.toHaveBeenCalled();
    });

    it.each([true, false])('shows loading instead of zero counts until the catalog resolves (has tools: %s)', async hasTools => {
        let complete!: (response: { data: { tools: { name: string; phase: string; source: string }[] } }) => void;
        const pending = new Promise<{ data: { tools: { name: string; phase: string; source: string }[] } }>(resolve => { complete = resolve; });
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url, config) => String(url).endsWith('/catalog') ? pending : originalGet(url, config));
        render(<AgentForm isOpen agent={agent} initialSection="tools" onClose={vi.fn()} onSaved={vi.fn()} />);
        expect(screen.getByRole('status', { name: 'Loading tools' })).toHaveTextContent('Loading tools and selections');
        expect(screen.queryByText(/0 selected/)).not.toBeInTheDocument();
        expect(screen.queryByText(/No in-call tools available/)).not.toBeInTheDocument();
        await act(async () => complete({ data: { tools: hasTools ? [{ name: 'hangup_call', phase: 'in_call', source: 'builtin' }] : [] } }));
        expect(screen.queryByRole('status', { name: 'Loading tools' })).not.toBeInTheDocument();
        if (hasTools) {
            expect(screen.getByRole('checkbox', { name: /hangup_call/ })).toBeChecked();
            expect(screen.getByRole('button', { name: /In-call.*1 selected/ })).toBeVisible();
        } else {
            expect(screen.getByText('No in-call tools available.')).toBeVisible();
        }
        expect(axios.patch).not.toHaveBeenCalled();
    });

    it('replaces loading with the catalog error without clearing saved selections', async () => {
        let fail!: (error: Error) => void;
        const pending = new Promise<never>((_, reject) => { fail = reject; });
        const originalGet = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation((url, config) => String(url).endsWith('/catalog') ? pending : originalGet(url, config));
        render(<AgentForm isOpen agent={agent} initialSection="tools" onClose={vi.fn()} onSaved={vi.fn()} />);
        expect(screen.getByRole('status', { name: 'Loading tools' })).toBeVisible();
        await act(async () => fail(new Error('Catalog unavailable')));
        expect(screen.queryByRole('status', { name: 'Loading tools' })).not.toBeInTheDocument();
        expect(screen.getByText(/Couldn.t load the tool catalog/)).toBeVisible();
        expect(screen.queryByText(/0 selected/)).not.toBeInTheDocument();
        await userEvent.click(screen.getByRole('tab', { name: 'General' }));
        await userEvent.click(screen.getByRole('button', { name: 'Female' }));
        await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await waitFor(() => expect(axios.patch).toHaveBeenCalledWith('/api/agents/sales', { avatar_preset: 'female' }));
    });

    it('saves only appearance, retaining platform voice and all inherited policies', async () => {
        const saved = vi.fn();
        render(<StrictMode><AgentForm isOpen agent={agent} onClose={vi.fn()} onSaved={saved} /></StrictMode>);
        await screen.findByDisplayValue('Sales');
        expect(screen.queryByLabelText(/Caller languages/)).not.toBeInTheDocument();
        await userEvent.click(screen.getByRole('button', { name: 'Female' }));
        await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await waitFor(() => expect(saved).toHaveBeenCalledOnce());
        expect(axios.patch).toHaveBeenCalledWith('/api/agents/sales', { avatar_preset: 'female' });
    });

    it('keeps hidden fields mounted while changing sections and only sends the edited prompt', async () => {
        render(<AgentForm isOpen agent={agent} onClose={vi.fn()} onSaved={vi.fn()} />);
        await userEvent.click(screen.getByRole('tab', { name: 'Conversation' }));
        const prompt = screen.getByLabelText('Prompt');
        await userEvent.clear(prompt); await userEvent.type(prompt, 'Updated instructions');
        await userEvent.click(screen.getByRole('tab', { name: 'Advanced' }));
        await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await waitFor(() => expect(axios.patch).toHaveBeenCalledWith('/api/agents/sales', { prompt: 'Updated instructions' }));
    });

    it.each([
        {detail: 'Image could not be saved'},
        referenceErrors.unknownPipeline.data,
        referenceErrors.unknownProvider.data,
    ])('keeps a rejected save editable and displays $detail without dismissing the editor', async data => {
        vi.mocked(axios.patch).mockRejectedValue({ response: {status: 422, data} });
        const saved = vi.fn();
        render(<AgentForm isOpen agent={agent} onClose={vi.fn()} onSaved={saved} />);
        await userEvent.click(screen.getByRole('button', { name: 'Female' }));
        await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await waitFor(() => expect(latestError()).toContain(data.detail));
        expect(saved).not.toHaveBeenCalled();
        expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled();
    });

    it('can remove a custom image and explicitly clear it on save', async () => {
        render(<AgentForm isOpen agent={{ ...agent, avatar_preset: 'female', avatar_image: 'data:image/png;base64,aA==' }} onClose={vi.fn()} onSaved={vi.fn()} />);
        await userEvent.click(screen.getByRole('button', { name: 'Use default image' }));
        await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await waitFor(() => expect(axios.patch).toHaveBeenCalledWith('/api/agents/sales', { avatar_image: null }));
    });
});

it('keeps all five opaque legacy settings on a normal save and reopening the form', async () => {
    const columns = ['tools_json', 'extra_json', 'tool_configs_json', 'hangup_policy_json', 'mcp_json'] as const;
    const opaque = JSON.stringify({ __ava_stored_json__: 'Stored, cannot display. «secret:synthetic-fixture»' });
    let row = { ...agent, ...Object.fromEntries(columns.map(key => [key, opaque])) };
    vi.mocked(axios.patch).mockImplementation(async (_url, patch) => {
        row = { ...row, ...patch as Partial<Agent> };
        return { data: row };
    });
    const renderEditor = () => render(<AgentForm isOpen agent={row} onClose={vi.fn()} onSaved={vi.fn()} />);
    const first = renderEditor();
    const name = screen.getByLabelText('Display Name');
    await userEvent.clear(name);
    await userEvent.type(name, 'Renamed agent');
    await userEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(axios.patch).toHaveBeenCalledWith('/api/agents/sales', { display_name: 'Renamed agent' }));
    first.unmount();
    renderEditor();
    expect(screen.getByLabelText('Display Name')).toHaveValue('Renamed agent');
    for (const column of columns) expect(row[column]).toBe(opaque);
});

it.each([false,true])('saves completion with knowledge/opaque policy and explicit prompt mode (builtin=%s)', async builtin=>{
    const originalGet=vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation((url,config)=>String(url).endsWith('/yaml')
        ? Promise.resolve({data:{content:'providers:\n  managed:\n    type: elevenlabs_agent\n    enabled: true\ntools:\n  hangup_call:\n    enabled: true\n    completion:\n      destination_keys: [menu, survey]\n  transfer:\n    enabled: true\n    destinations:\n      menu:\n        type: dialplan\n        target: s\n        dialplan_context: menu\n      survey:\n        type: dialplan\n        target: s\n        dialplan_context: survey\n        requires_opt_in: true\n'}})
        : String(url).endsWith('/knowledge/tree') ? Promise.resolve({data:{folders:['Desk']}}) : originalGet(url,config));
    const policies={search_knowledge:{folders:['Desk']},future_tool:{deny:['private']},transfer:{destination_policy:'selected',destination_keys:['menu','survey']}};
    const combined={...agent,tool_configs_json:JSON.stringify(policies)};
    vi.mocked(axios.patch).mockImplementation(async(_url,payload)=>({data:{...combined,...payload as object}}));
    const view=render(<AgentForm isOpen agent={combined} initialSection="tools" onClose={vi.fn()} onSaved={vi.fn()}/>);
    await screen.findByRole('checkbox',{name:'Desk'});
    await userEvent.selectOptions(screen.getByLabelText('Agent completion destinations'),'selected');
    await userEvent.click(screen.getByRole('checkbox',{name:'survey · caller opt-in required'}));
    expect(screen.queryByRole('option',{name:'Hand off to survey'})).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab',{name:'Conversation'}));
    await userEvent.clear(screen.getByLabelText('Prompt'));
    if(builtin) await userEvent.click(screen.getByLabelText('Use the built-in prompt'));
    await userEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.patch).toHaveBeenCalledOnce());
    const payload=vi.mocked(axios.patch).mock.calls[0][1] as Record<string,unknown>;
    expect(payload.text_modes).toEqual({prompt:builtin?'builtin':'inherit'});
    expect(JSON.parse(payload.tool_configs_json as string)).toEqual({...policies,hangup_call:{destination_keys:['survey']}});
    expect(payload.tools_json).toBeUndefined();
    expect(payload.extra_json).toBeUndefined();
    view.unmount();
    render(<AgentForm isOpen agent={{...combined,...payload} as Agent} initialSection="tools" onClose={vi.fn()} onSaved={vi.fn()}/>);
    expect(await screen.findByRole('checkbox',{name:'survey · caller opt-in required'})).toBeChecked();
    expect(await screen.findByRole('checkbox',{name:'Desk'})).toBeChecked();
});
