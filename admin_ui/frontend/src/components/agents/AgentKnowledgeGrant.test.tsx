// @vitest-environment jsdom
import { useState } from 'react';
import { render, screen, fireEvent } from '@testing-library/react';
import { it, expect, vi } from 'vitest';
import { parseAgentConfig, serializeAgentConfig } from './agentToolConfig';
import AgentToolPicker from './AgentToolPicker';

vi.mock('axios', () => ({
    default: { get: vi.fn(async () => ({ data: { folders: ['General', 'Desk'], notes: [] } })) },
}));
it('changes only the folder grant in the serialized Agent payload', async () => {
    const config = { other_tool: { option: 2 }, search_knowledge: { folders: ['Desk'], future_setting: 42 } };
    function Harness() {
        const [state, set] = useState(() => parseAgentConfig({ tool_configs_json: JSON.stringify(config) }));
        return (
            <>
                <AgentToolPicker
                    state={state}
                    onChange={set}
                    catalogError={false}
                    catalog={[]}
                    transferDestinations={[]}
                    googleCalendars={[]}
                    microsoftAccounts={[]}
                    voicemailMailboxes={[]}
                />
                <output aria-label="payload">{serializeAgentConfig(state).tool_configs_json}</output>
            </>
        );
    }
    render(<Harness />);
    expect(screen.queryByText('Set up ElevenLabs Knowledge search')).toBeNull();
    const group = await screen.findByRole('group', { name: 'Knowledge folders' });
    expect(screen.queryByRole('listbox')).toBeNull();
    const general = (await screen.findByRole('checkbox', { name: 'General' })) as HTMLInputElement;
    const desk = screen.getByRole('checkbox', { name: 'Desk' }) as HTMLInputElement;
    expect(group.contains(general)).toBe(true);
    expect([general.checked, desk.checked]).toEqual([false, true]);
    expect(general.disabled && desk.disabled).toBe(true);
    expect(JSON.parse(screen.getByLabelText('payload').textContent!)).toEqual(config);
    fireEvent.click(screen.getByRole('button', { name: 'Replace unsupported knowledge settings' }));
    expect(general.disabled || desk.disabled).toBe(false);
    fireEvent.click(desk);
    fireEvent.click(general);
    expect(JSON.parse(screen.getByLabelText('payload').textContent!)).toEqual({
        ...config,
        search_knowledge: { folders: ['General'] },
    });
    fireEvent.click(general);
    expect(screen.getByText(/no knowledge tool/i)).toBeTruthy();
});

it('lists stored-only folders as unavailable and locks rows for stored tool policies', async () => {
    const picker = (state: ReturnType<typeof parseAgentConfig>) => (
        <AgentToolPicker
            state={state}
            onChange={() => {}}
            catalogError={false}
            catalog={[]}
            transferDestinations={[]}
            googleCalendars={[]}
            microsoftAccounts={[]}
            voicemailMailboxes={[]}
        />
    );
    const loading = render(picker(parseAgentConfig({})));
    expect(screen.getByRole('group', { name: 'Knowledge folders' }).textContent).toBe('Loading folders…');
    await screen.findByRole('checkbox', { name: 'General' });
    loading.unmount();
    const view = render(
        picker(parseAgentConfig({ tool_configs_json: JSON.stringify({ search_knowledge: { folders: ['Archive'] } }) }))
    );
    const archive = (await screen.findByRole('checkbox', { name: 'Archive (unavailable)' })) as HTMLInputElement;
    expect(archive.checked).toBe(true);
    expect(archive.disabled).toBe(false);
    expect(screen.queryByText('Tools')).toBeNull();
    view.unmount();
    const locked = parseAgentConfig({ tool_configs_json: JSON.stringify({ search_knowledge: { folders: ['Desk'] } }) });
    render(picker({ ...locked, storedJson: { ...locked.storedJson, tool_configs_json: '{"broken":' } }));
    expect(((await screen.findByRole('checkbox', { name: 'General' })) as HTMLInputElement).disabled).toBe(true);
});

it.each([false, true])(
    'shows the two hosted ElevenLabs requirements when local prompt exists = %s',
    async hasLocalPrompt => {
        const state = parseAgentConfig({
            provider: 'support_voice',
            tool_configs_json: JSON.stringify({ search_knowledge: { folders: ['Desk'] } }),
        });
        render(
            <AgentToolPicker
                state={state}
                onChange={() => {}}
                catalogError={false}
                catalog={[]}
                providerKind="elevenlabs_agent"
                hasLocalPrompt={hasLocalPrompt}
                transferDestinations={[]}
                googleCalendars={[]}
                microsoftAccounts={[]}
                voicemailMailboxes={[]}
            />
        );
        expect(await screen.findByText('search_knowledge(query: string)')).toBeTruthy();
        expect(screen.getByText(/local prompt.*ElevenLabs dashboard/i)).toBeTruthy();
        const guide = screen.getByText('Set up ElevenLabs Knowledge search', {selector:'summary'}).closest('details')!;
        expect(guide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(7);
        for (const label of ['System prompt','Add Tool','Client','query','Wait for response','Search as','No matching passages'])
            expect(guide.textContent).toContain(label);
        expect(Boolean(screen.queryByText(/Knowledge is inactive.*local prompt/i))).toBe(!hasLocalPrompt);
    }
);
