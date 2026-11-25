// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import CuratedReads from './CuratedReads';
vi.mock('axios');
const enabled = { uptime: false, channels: false, pjsip_module: false };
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
