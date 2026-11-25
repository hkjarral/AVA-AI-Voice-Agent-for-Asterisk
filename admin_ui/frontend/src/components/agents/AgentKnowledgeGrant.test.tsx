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
    const field = (await screen.findByLabelText('Knowledge folders')) as HTMLSelectElement;
    expect([...field.selectedOptions].map(o => o.value)).toEqual(['Desk']);
    expect(field.disabled).toBe(true);
    expect(JSON.parse(screen.getByLabelText('payload').textContent!)).toEqual(config);
    fireEvent.click(screen.getByRole('button', { name: 'Replace unsupported knowledge settings' }));
    for (const option of field.options) option.selected = option.value === 'General';
    fireEvent.change(field);
    expect(JSON.parse(screen.getByLabelText('payload').textContent!)).toEqual({
        ...config,
        search_knowledge: { folders: ['General'] },
    });
    for (const option of field.options) option.selected = false;
    fireEvent.change(field);
    expect(screen.getByText(/no knowledge tool/i)).toBeTruthy();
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
