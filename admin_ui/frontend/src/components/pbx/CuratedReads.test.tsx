// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import CuratedReads from './CuratedReads';
vi.mock('axios');
const enabled = {
    version: false,
    uptime: false,
    channels: false,
    pjsip_module: false,
    queues: false,
    endpoints: false,
    contacts: false,
};
beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(axios.get).mockResolvedValue({ data: { version: 1, enabled } });
});
it('shows disabled groups and viewer cannot change operator settings', async () => {
    render(<CuratedReads canManage={false} />);
    await screen.findByText('System uptime');
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0);
    expect(screen.getByRole('button', { name: 'Read System uptime' })).toBeDisabled();
});
it('saves all group choices with version and performs only fixed read', async () => {
    vi.mocked(axios.put).mockResolvedValue({
        data: { version: 2, enabled: { ...enabled, uptime: true } },
    });
    vi.mocked(axios.post).mockResolvedValue({
        data: {
            coverage: 'known',
            observed_at: 1,
            data: { uptime_seconds: 25, reload_seconds: 5 },
            reason: null,
        },
    });
    render(<CuratedReads canManage />);
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Enable System uptime' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save display groups' }));
    await waitFor(() =>
        expect(axios.put).toHaveBeenCalledWith('/api/pbx/catalog/settings', {
            expected: 1,
            enabled: { ...enabled, uptime: true },
        })
    );
    await waitFor(() =>
        expect(screen.getByRole('button', { name: 'Read System uptime' })).toBeEnabled()
    );
    fireEvent.click(screen.getByRole('button', { name: 'Read System uptime' }));
    await screen.findByText('Asterisk has run for 25 seconds. The last reload was 5 seconds ago.');
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read', {
        command: 'core show uptime',
    });
});
it('keeps unknown factual and hides server error text', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, pjsip_module: true } },
    });
    vi.mocked(axios.post).mockRejectedValue(new Error('private secret'));
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read PJSIP module' }));
    await screen.findByText(/AVA could not read this measurement/);
    expect(screen.queryByText(/private secret/)).not.toBeInTheDocument();
});
it('displays queue row scope and uses the fixed reviewed command', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, queues: true } },
    });
    vi.mocked(axios.post).mockResolvedValue({
        data: {
            coverage: 'known',
            observed_at: 1,
            data: {
                observed_queues: 2,
                queued_callers: 0,
                observed_members: 1,
                inventory_complete: false,
            },
        },
    });
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read Queue display counts' }));
    await screen.findByText(
        'Asterisk listed 2 queues with 0 queued callers and 1 member. These counts cover the displayed queues.'
    );
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read', { command: 'queue show' });
});
it('explains unknown inventory formats without concluding offline or empty', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, contacts: true } },
    });
    vi.mocked(axios.post).mockResolvedValue({
        data: { coverage: 'unknown', observed_at: 1, data: null, reason: 'invalid_evidence' },
    });
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read Contact display counts' }));
    await screen.findByText(
        'AVA could not verify the format of this Asterisk listing. Check it on the PBX. Its current status is unknown.'
    );
});

it('shows version separately default off and renders only the sanitized version',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,version:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{version:'20.20.1'}}});
    render(<CuratedReads canManage={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Read Asterisk version'}));
    expect(await screen.findByText('Asterisk version 20.20.1. Build user and host are not included.')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'core show version'});
});

it('preserves one exact queue operand and clears old counts when selection changes', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,queues:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{observed_queues:1,queued_callers:1,observed_members:0,inventory_complete:false}}});
    render(<CuratedReads canManage={false}/>);
    const input = await screen.findByRole('textbox',{name:'One exact queue (optional)'});
    fireEvent.change(input,{target:{value:'Sales_Test'}});
    fireEvent.click(screen.getByRole('button',{name:'Read Queue display counts'}));
    await screen.findByText('Asterisk listed 1 queues with 1 queued callers and 0 members. These counts cover the displayed queues.');
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'queue show Sales_Test'});
    fireEvent.change(input,{target:{value:'Other'}});
    expect(screen.queryByText(/Asterisk listed 1 queues/)).not.toBeInTheDocument();
    fireEvent.change(input,{target:{value:'Sales_Test; core stop now'}});
    expect(screen.getByRole('button',{name:'Read Queue display counts'})).toBeDisabled();
    expect(axios.post).toHaveBeenCalledTimes(1);
});
