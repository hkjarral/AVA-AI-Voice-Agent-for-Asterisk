// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ChangeHistoryPage from './ChangeHistoryPage';

vi.mock('axios', () => ({ default: { get: vi.fn() } }));
const get = vi.mocked(axios.get);
const row = {
    rev: 18, ts: '2026-03-11T12:15:00Z', actor_id: 'operator', actor_type: 'user',
    approved_by: null, target: 'agent:reception', summary: 'Updated the reception greeting',
    state: 'committed', has_secret_change: false, undo_of: null,
};
const open = (path = '/changes') => render(<MemoryRouter initialEntries={[path]}><ChangeHistoryPage /></MemoryRouter>);
const page = (revisions = [row], next_before: number | null = null) => ({ data: { revisions, next_before } });

beforeEach(() => { get.mockReset(); });
afterEach(cleanup);

describe('Change History', () => {
    it('shows the time, actor, target and summary and opens a redacted field diff', async () => {
        get.mockImplementation(async url => url === '/api/changes/18' ? { data: {
            ...row, has_secret_change: true, changes: [
                { path: 'greeting', before: 'Good morning', after: 'Hello' },
                { path: 'api_key', before: { secret: true }, after: 'hidden-opposite-value' },
                { path: 'language', before: { missing: true }, after: 'English' },
            ],
        } } : page());
        open();
        const entry = await screen.findByRole('row', { name: /Updated the reception greeting/ });
        expect(within(entry).getByText('operator')).toBeVisible();
        expect(within(entry).getByText('agent:reception')).toBeVisible();
        expect(entry.querySelector('time')).toHaveAttribute('datetime', row.ts);
        await userEvent.click(within(entry).getByRole('link', { name: 'View revision 18' }));
        const detail = await screen.findByRole('region', { name: 'Revision 18' });
        expect(within(detail).getByText('Good morning')).toBeVisible();
        expect(within(detail).getByText('Hello')).toBeVisible();
        expect(within(detail).getByText('Changed', { exact: true })).toBeVisible();
        expect(within(detail).getByText('Not set')).toBeVisible();
        expect(within(detail).getByText(/previous secret value/i)).toBeVisible();
        expect(screen.queryByText('hidden-opposite-value')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /undo/i })).not.toBeInTheDocument();
    });

    it.each([
        [{ state: 'pending' }, /still pending/i],
        [{ state: 'failed' }, /failed before it was committed/i],
        [{ actor_type: 'external' }, /changed outside AVA/i],
    ])('opens a linked revision outside the current list and explains undo eligibility', async (overrides, reason) => {
        get.mockImplementation(async url => url === '/api/changes/9'
            ? { data: { ...row, rev: 9, ...overrides, changes: [] } } : page([]));
        open('/changes?rev=9');
        expect(await screen.findByText(reason)).toBeVisible();
        expect(screen.getByRole('region', { name: 'Revision 9' })).toBeVisible();
    });

    it('uses the returned cursor and resets pagination when the status changes', async () => {
        get.mockResolvedValueOnce(page([row], 18)).mockResolvedValueOnce(page([{ ...row, rev: 15 }]))
            .mockResolvedValueOnce(page([]));
        open();
        await userEvent.click(await screen.findByRole('button', { name: 'Older revisions' }));
        expect(await screen.findByRole('link', { name: 'View revision 15' })).toBeVisible();
        expect(get.mock.calls[1][0]).toBe('/api/changes?limit=25&before=18');
        await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Status' }), 'failed');
        expect(await screen.findByRole('heading', { name: 'No failed revisions' })).toBeVisible();
        expect(get.mock.calls[2][0]).toBe('/api/changes?limit=25&state=failed');
        expect(screen.queryByRole('button', { name: 'Newer revisions' })).not.toBeInTheDocument();
    });

    it('announces list loading and errors and retries the same read', async () => {
        let fail!: () => void;
        get.mockImplementationOnce(() => new Promise((_, reject) => { fail = () => reject(new Error()); }))
            .mockResolvedValueOnce(page([]));
        open();
        expect(screen.getByRole('status')).toHaveTextContent('Loading revisions');
        fail();
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not load change history');
        await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
        expect(await screen.findByRole('heading', { name: 'No revisions yet' })).toBeVisible();
    });
});

it('keeps a readable error on a malformed history response', async () => {
    get.mockResolvedValue({ data: '<html>synthetic fallback</html>' });
    open();
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load change history.');
});
