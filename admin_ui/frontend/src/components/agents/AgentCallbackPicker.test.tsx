// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { useState } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it } from 'vitest';
import AgentToolPicker from './AgentToolPicker';
import { parseAgentConfig, serializeAgentConfig } from './agentToolConfig';

it('offers callback recording through the normal per-agent picker and preserves saved selection', async () => {
    function Picker() {
        const [state, setState] = useState(parseAgentConfig({ tools_json: '["hangup_call"]' }));
        return <><AgentToolPicker catalog={[{ name: 'record_callback_request', phase: 'in_call', source: 'builtin', is_global: false }]} catalogError={false} state={state} onChange={setState}
            transferDestinations={[]} googleCalendars={[]} microsoftAccounts={[]} voicemailMailboxes={[]} />
            <output data-testid="saved">{serializeAgentConfig(state).tools_json}</output></>;
    }
    render(<Picker />);
    const checkbox = screen.getByRole('checkbox', { name: /record_callback_request/ });
    expect(checkbox).not.toBeChecked();
    await userEvent.click(checkbox);
    expect(parseAgentConfig({ tools_json: screen.getByTestId('saved').textContent! }).inCallTools).toEqual(['hangup_call', 'record_callback_request']);
    await userEvent.click(checkbox);
    expect(parseAgentConfig({ tools_json: screen.getByTestId('saved').textContent! }).inCallTools).toEqual(['hangup_call']);
});
