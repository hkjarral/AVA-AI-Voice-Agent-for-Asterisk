// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import HostNetworkCause from './HostNetworkCause';
import { fail, routes } from './onboarding/testRoutes';

vi.mock('axios');
afterEach(() => { cleanup(); vi.useRealTimers(); });

const CHECK = 'GET /api/system/host-network?profile=ava-bot';
const FALLBACK = 'cd /srv/ava && sudo bash scripts/host-network-fix.sh';
const blocked = {
    profile: 'ava-bot', ok: false, freepbx: true, fixable: true, fallback_command: FALLBACK,
    findings: [{code: 'freepbx_firewall_blocks_bridge', fixable: true, command: FALLBACK,
        sentence: "The FreePBX firewall blocks AVA's optional services from reaching AVA on this server."}],
    fix_plan: ["Add 172.31.248.0/29 to the FreePBX firewall's trusted networks and restart the FreePBX firewall.", 'Check the result and show it here.'],
};

it('renders nothing when the host is fine or the check is unavailable', async () => {
    const api = routes({[CHECK]: {...blocked, ok: true, findings: [], fixable: false}});
    const {container} = render(<HostNetworkCause/>);
    await waitFor(() => expect(api.calls.length).toBe(1));
    expect(container).toBeEmptyDOMElement();
});

it('shows the cause, asks for consent naming the host changes, then runs and reports the fix', async () => {
    vi.useFakeTimers({shouldAdvanceTime: true});
    let job = {job_id: '0123456789abcdef', status: 'starting', log: ['[host-network] Step 1/4: FreePBX firewall'], fallback_command: FALLBACK};
    const onFixed = vi.fn();
    const api = routes({[CHECK]: blocked, [CHECK + '&fresh=true']: {...blocked, ok: true, findings: [], fixable: false},
        'POST /api/system/host-network/fix': {job_id: job.job_id, status: 'starting'},
        'GET /api/system/host-network/fix/0123456789abcdef': () => job});
    render(<HostNetworkCause onFixed={onFixed}/>);
    expect(await screen.findByText(/FreePBX firewall blocks/)).toBeVisible();
    expect(screen.getByRole('button', {name: 'About the host network fix'})).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Fix host network'}));
    const dialog = await screen.findByRole('dialog', {name: 'Fix host network'});
    expect(dialog).toHaveTextContent('172.31.248.0/29');
    expect(api.sent('POST', '/api/system/host-network/fix')).toHaveLength(0);
    fireEvent.click(within(dialog).getByRole('button', {name: 'Fix host network'}));
    await waitFor(() => expect(api.sent('POST', '/api/system/host-network/fix')).toEqual([{profile: 'ava-bot', confirm: true}]));
    await act(() => vi.advanceTimersByTimeAsync(2100));
    expect(screen.getByText('Fixing the host network…')).toBeVisible();
    job = {...job, status: 'succeeded', log: [...job.log, '[host-network] Host network: ready.']};
    await act(() => vi.advanceTimersByTimeAsync(2100));
    expect(await screen.findByText('Host network fixed.')).toBeVisible();
    expect(onFixed).toHaveBeenCalledTimes(1);
});

it('cancelling the confirmation changes nothing', async () => {
    const api = routes({[CHECK]: blocked});
    render(<HostNetworkCause/>);
    fireEvent.click(await screen.findByRole('button', {name: 'Fix host network'}));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', {name: 'Cancel'}));
    expect(api.sent('POST', '/api/system/host-network/fix')).toHaveLength(0);
});

it('shows the one copyable fallback command when the helper cannot start', async () => {
    routes({[CHECK]: blocked, 'POST /api/system/host-network/fix': {...fail(503), response: {status: 503,
        data: {detail: {message: 'The update helper could not start. Run this command on the server instead.', fallback_command: FALLBACK}}}}});
    render(<HostNetworkCause/>);
    fireEvent.click(await screen.findByRole('button', {name: 'Fix host network'}));
    fireEvent.click(within(await screen.findByRole('dialog')).getByRole('button', {name: 'Fix host network'}));
    expect(await screen.findByText(FALLBACK)).toBeVisible();
    expect(screen.getByText(/update helper could not start/)).toBeVisible();
    expect(screen.getByRole('button', {name: 'Copy command'})).toBeVisible();
});

it('offers no button for a cause without a one-click fix', async () => {
    routes({[CHECK]: {...blocked, fixable: false, findings: [{...blocked.findings[0], code: 'bridge_unreachable', fixable: false,
        sentence: "AVA's optional service cannot reach AVA on this server."}]}});
    render(<HostNetworkCause/>);
    expect(await screen.findByText(/cannot reach AVA/)).toBeVisible();
    expect(screen.queryByRole('button', {name: 'Fix host network'})).toBeNull();
});
