// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import SetupHandoff from './SetupHandoff';

vi.mock('axios');
vi.mock('./avabot/BotSetup', () => ({
    default: ({compact,onExchange}:{compact?:boolean;onExchange:(ready:boolean)=>void}) =>
        <button onClick={() => onExchange(true)}>{compact ? 'Receive test reply' : 'Full bot settings'}</button>,
}));
const response = (ready: boolean) => ({ data: {
    stage: 'configuration_saved', agent_slug: 'receptionist', app_name: 'custom-app',
    dialplan: '[from-ai-agent]\n same => n,Set(AI_AGENT=receptionist)\n same => n,Stasis(custom-app)',
    destination: 'from-ai-agent,s,1', audio_transport: 'audiosocket', ready_for_test: ready,
    checks: { reachable: true, ready, ari_connected: ready, transport_ok: ready, provider_ok: ready, agent_resolved: true },
} });
describe('First call handoff', () => {
    beforeEach(() => vi.resetAllMocks());
    it('shows complete FreePBX/plain Asterisk instructions without claiming a stopped engine is ready', async () => {
        vi.mocked(axios.get).mockResolvedValue(response(false));
        render(<MemoryRouter><SetupHandoff /></MemoryRouter>);
        expect(await screen.findByDisplayValue(/AI_AGENT=receptionist/)).toBeTruthy();
        expect(screen.getByText(/from-ai-agent,s,1/)).toBeTruthy();
        expect(screen.getByRole('button', { name: 'Confirm successful test call' })).toBeDisabled();
        expect(screen.queryByText(/Onboarding complete/)).toBeNull();
        expect(screen.queryByText('Put AVA in your chat app')).toBeNull();
        fireEvent.change(screen.getByLabelText('PBX type'), { target: { value: 'asterisk' } });
        expect(screen.getByText('asterisk -rx "dialplan reload"')).toBeTruthy();
        expect(screen.getByText('Goto(from-ai-agent,s,1)')).toBeTruthy();
    });
    it('opens compact chat setup after verification and only confirms a delivered reply', async () => {
        vi.mocked(axios.get).mockResolvedValue({data:{...response(true).data,stage:'verified'}});
        render(<MemoryRouter><SetupHandoff /></MemoryRouter>);
        fireEvent.click(await screen.findByRole('button',{name:'Set up Telegram'}));
        expect(screen.getByRole('button',{name:'Skip chat setup'})).toBeVisible();
        fireEvent.click(await screen.findByRole('button',{name:'Receive test reply'}));
        expect(screen.queryByRole('button',{name:'Skip chat setup'})).toBeNull();
        expect(screen.getByRole('link',{name:'Go to Dashboard'})).toBeVisible();
    });
    it('requires all call observations and records explicit acceptance', async () => {
        vi.mocked(axios.get).mockResolvedValue(response(true));
        vi.mocked(axios.post).mockResolvedValue({ data: { stage: 'verified' } });
        render(<MemoryRouter><SetupHandoff /></MemoryRouter>);
        await screen.findByDisplayValue(/AI_AGENT=receptionist/);
        const button = screen.getByRole('button', { name: 'Confirm successful test call' });
        expect(button).toBeDisabled();
        screen.getAllByRole('checkbox').forEach(box => fireEvent.click(box));
        fireEvent.click(button);
        expect(await screen.findByText(/First call verified by you/)).toBeTruthy();
        expect(screen.getByText('Put AVA in your chat app')).toBeVisible();
        fireEvent.click(screen.getByRole('button',{name:'Skip chat setup'}));
        expect(screen.queryByText('Put AVA in your chat app')).toBeNull();
        expect(screen.getByRole('link',{name:'Go to Dashboard'})).toBeVisible();
        expect(axios.post).toHaveBeenCalledWith('/api/wizard/complete', { greeting_heard: true, two_way_audio: true, clean_hangup: true, history_checked: true });
    });
    it('clears stale readiness after a failed recheck and can recover', async () => {
        vi.mocked(axios.get).mockResolvedValueOnce(response(true)).mockRejectedValueOnce(new Error('offline')).mockResolvedValue(response(false));
        render(<MemoryRouter><SetupHandoff /></MemoryRouter>);
        await screen.findByDisplayValue(/AI_AGENT=receptionist/);
        fireEvent.click(screen.getByText('Recheck readiness'));
        expect(await screen.findByRole('alert')).toHaveTextContent('could not be checked');
        expect(screen.queryByDisplayValue(/AI_AGENT=receptionist/)).toBeNull();
        fireEvent.click(screen.getByText('Recheck readiness'));
        await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
    });
    it('preserves observations across a failed poll but resets them for a different Agent', async () => {
        const changed = response(true);
        changed.data.agent_slug = 'sales';
        vi.mocked(axios.get).mockResolvedValueOnce(response(true))
            .mockRejectedValueOnce(new Error('timeout'))
            .mockResolvedValueOnce(response(true)).mockResolvedValue(changed);
        render(<MemoryRouter><SetupHandoff /></MemoryRouter>);
        await screen.findByDisplayValue(/AI_AGENT=receptionist/);
        screen.getAllByRole('checkbox').forEach(box => fireEvent.click(box));
        const button = screen.getByRole('button', { name: 'Confirm successful test call' });
        expect(button).toBeEnabled();
        fireEvent.click(screen.getByText('Recheck readiness'));
        await screen.findByRole('alert');
        expect(button).toBeDisabled();
        screen.getAllByRole('checkbox').forEach(box => expect(box).toBeChecked());
        fireEvent.click(screen.getByText('Recheck readiness'));
        await waitFor(() => expect(button).toBeEnabled());
        fireEvent.click(screen.getByText('Recheck readiness'));
        await screen.findByText('2. Route a test call to sales');
        await waitFor(() => screen.getAllByRole('checkbox').forEach(box => expect(box).not.toBeChecked()));
        expect(button).toBeDisabled();
    });

});
