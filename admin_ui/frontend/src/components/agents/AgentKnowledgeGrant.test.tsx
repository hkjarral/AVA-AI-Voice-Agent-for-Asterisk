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
    const field = (await screen.findByLabelText('Knowledge folders')) as HTMLSelectElement;
    expect([...field.selectedOptions].map(o => o.value)).toEqual(['Desk']);
    for (const option of field.options) option.selected = option.value === 'General';
    fireEvent.change(field);
    expect(JSON.parse(screen.getByLabelText('payload').textContent!)).toEqual({
        ...config,
        search_knowledge: { folders: ['General'], future_setting: 42 },
    });
    for (const option of field.options) option.selected = false;
    fireEvent.change(field);
    expect(screen.getByText(/no knowledge tool/i)).toBeTruthy();
});
