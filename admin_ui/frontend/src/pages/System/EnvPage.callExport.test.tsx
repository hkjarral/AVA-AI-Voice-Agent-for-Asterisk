// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import { expect, it, vi } from 'vitest';
import { MemoryRouter } from 'react-router-dom';
import EnvPage from './EnvPage';
vi.mock('axios');
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ token: 'test-token', loading: false }) }));
vi.mock('../../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }));

it('shows the saved credential marker, observed gap and privacy rewrite, and tests only saved settings', async () => {
    window.history.replaceState(null, '', '/env#system');
    vi.mocked(axios.get).mockImplementation(async url => {
        if (url === '/api/config/env') return { data: { AAVA_EXPORT_DB_URL: {set:true}, AAVA_EXPORT_ENABLED: 'true' } };
        if (url === '/api/config/env/status') return { data: { apply_plan: [], pending_restart: false } };
        if (url === '/api/system/export/status') return { data: { enabled:true, ready:true, backlog:7, quarantine_errors:{IntegrityError:2}, last_gap_at:1700000000,
            gap_since_ts:1699000000, gap_until_ts:1700000000, privacy_reexport:{enqueued:2,initial_count:9,scanning:true} } };
        return { data: {} };
    });
    vi.mocked(axios.post).mockResolvedValue({data:{ok:true}});
    render(<MemoryRouter><EnvPage /></MemoryRouter>);
    expect(await screen.findByRole('button',{name:'Replace Export database URL'})).toBeInTheDocument();
    const guide=screen.getByText('Connect a reporting database',{selector:'summary'}).closest('details')!;
    expect(guide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(7);
    for(const term of ['PostgreSQL','MariaDB','Export database URL','Test saved connection','probe','Backfill','UTC'])
        expect(guide).toHaveTextContent(term);
    expect(screen.getByLabelText('Transcripts')).toHaveValue('mask');
    expect(await screen.findByText(/2 of 9/)).toBeInTheDocument();
    expect(screen.getByText(/quarantined.*2.*IntegrityError/i)).toBeInTheDocument();
    expect(screen.getByText(/^recorded gap at/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button',{name:'Test saved connection'}));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/export/test', {}, expect.anything()));
    fireEvent.click(screen.getByRole('button',{name:'Use gap range'}));
    fireEvent.click(screen.getByRole('button',{name:'Queue date range'}));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/export/backfill', {
        since: new Date(1699000000*1000).toISOString(), until: new Date(1700000000*1000).toISOString(),
    }, expect.anything()));
});
