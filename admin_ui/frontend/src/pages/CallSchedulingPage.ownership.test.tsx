// @vitest-environment jsdom
import savedPayload from '@/pages/__payloads__/CallSchedulingPage.json';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios, { type AxiosRequestConfig } from 'axios';
import CallSchedulingPage from './CallSchedulingPage';

const mocks = vi.hoisted(() => ({ confirm: vi.fn(), success: vi.fn(), error: vi.fn() }));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: mocks.confirm }) }));
vi.mock('sonner', () => ({ toast: { success: mocks.success, error: mocks.error, info: vi.fn() } }));
type Reply = { data: unknown };
const deferred = <T,>() => {
    let resolve!: (value: T) => void;
    let reject!: (reason: unknown) => void;
    const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
    return { promise, resolve, reject };
};
const campaign = (id: string) => ({ id, name: `Fixture campaign ${id}`, status: 'paused', timezone: 'UTC', daily_window_start_local: '00:00', daily_window_end_local: '23:59', max_concurrent: 1, voicemail_drop_enabled: false, consent_enabled: false });
const lead = (id: string, label = id) => ({ id: `lead-${id}`, campaign_id: id, name: `Synthetic lead ${label}`, phone_number: `synthetic-${id}`, state: 'pending', attempt_count: 0 });
const stats = (pending = 3, canceled = 0): Reply => ({ data: { lead_states: { pending, canceled } } });
const rows = (id: string, label = id, pages = 2): Reply => ({ data: { leads: [lead(id, label)], total_pages: pages } });
let loadStats: (id: string) => Promise<Reply>;
let loadLeads: (id: string, config?: AxiosRequestConfig) => Promise<Reply>;
let loadCampaigns: () => Promise<Reply>;
let poll: (() => Promise<void>) | null;

beforeEach(() => {
    vi.resetAllMocks();
    vi.spyOn(Date, 'now').mockReturnValue(Date.UTC(2026, 10, 12, 12));
    mocks.confirm.mockResolvedValue(true);
    poll = null;
    const interval = globalThis.setInterval;
    vi.spyOn(globalThis, 'setInterval').mockImplementation((handler, delay, ...args) => {
        if (delay === 5000) {
            poll = handler as () => Promise<void>;
            return 0 as unknown as ReturnType<typeof setInterval>;
        }
        return interval(handler, delay, ...args);
    });
    loadStats = async () => stats();
    loadLeads = async id => rows(id);
    loadCampaigns = async () => ({ data: [campaign('A'), campaign('B')] });
    vi.mocked(axios.get).mockImplementation(async (url, config) => {
        if (url === '/api/outbound/meta') return { data: { agents: [], iana_timezones: ['UTC'], server_timezone: 'UTC' } };
        if (url === '/api/outbound/recordings') return { data: [] };
        if (url === '/api/outbound/campaigns') return loadCampaigns();
        const match = url.match(/^\/api\/outbound\/campaigns\/([^/]+)\/(stats|leads)$/);
        if (match) return match[2] === 'stats' ? loadStats(match[1]) : loadLeads(match[1], config);
        throw new Error(`Unexpected fixture GET: ${url}`);
    });
    vi.mocked(axios.post).mockResolvedValue({ data: {} });
    vi.mocked(axios.delete).mockResolvedValue({ data: {} });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });
const select = (id: string) => fireEvent.click(screen.getByRole('button', { name: new RegExp(`Fixture campaign ${id}`) }));
const latestSignal = (id: string) => vi.mocked(axios.get).mock.calls.filter(([url]) => url === `/api/outbound/campaigns/${id}/leads`).slice(-1)[0]?.[1]?.signal;
const flush = async (work: () => void) => act(async () => { work(); });

describe('campaign lead query ownership', () => {
    it('hides old rows immediately and ignores a late A success after B is ready', async () => {
        const oldA = deferred<Reply>();
        let initialA = true;
        loadLeads = async id => id === 'A' && !initialA ? oldA.promise : rows(id);
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        initialA = false;
        await act(async () => { void poll?.(); });
        await waitFor(() => expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns/A/leads')).toHaveLength(2));
        select('B');
        expect(screen.queryByText('Synthetic lead A')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Ignore' })).not.toBeInTheDocument();
        await screen.findByText('Synthetic lead B');
        await flush(() => oldA.resolve(rows('A', 'late A')));
        expect(screen.queryByText('Synthetic lead late A')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Ignore' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/outbound/leads/lead-B/ignore'));
        expect(axios.post).not.toHaveBeenCalledWith('/api/outbound/leads/lead-A/ignore');
    });

    it('keeps an initial A request from committing after an A to B to A round trip', async () => {
        const first = deferred<Reply>();
        let aRequests = 0;
        loadLeads = async id => id === 'A' && ++aRequests === 1 ? first.promise : rows(id, id === 'A' ? 'new A' : id);
        render(<CallSchedulingPage />);
        await screen.findByRole('button', { name: /Fixture campaign B/ });
        await waitFor(() => expect(latestSignal('A')).toBeDefined());
        const firstSignal = latestSignal('A');
        select('B');
        expect(firstSignal?.aborted).toBe(true);
        await screen.findByText('Synthetic lead B');
        select('A');
        await screen.findByText('Synthetic lead new A');
        await flush(() => first.resolve(rows('A', 'old A')));
        expect(screen.queryByText('Synthetic lead old A')).not.toBeInTheDocument();
        expect(screen.getByText('Synthetic lead new A')).toBeInTheDocument();
    });

    it('does not post a confirmed delete after the operator changes campaign', async () => {
        const confirmation = deferred<boolean>();
        mocks.confirm.mockReturnValue(confirmation.promise);
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(within(screen.getByText('Synthetic lead A').closest('tr')!).getByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        select('B');
        await screen.findByText('Synthetic lead B');
        await flush(() => confirmation.resolve(true));
        expect(axios.delete).not.toHaveBeenCalled();
    });

    it('discards mutation completion from A after navigating to B', async () => {
        const mutation = deferred<Reply>();
        vi.mocked(axios.post).mockReturnValue(mutation.promise);
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'Ignore' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
        select('B');
        await screen.findByText('Synthetic lead B');
        const reads = vi.mocked(axios.get).mock.calls.length;
        await flush(() => mutation.resolve({ data: {} }));
        expect(vi.mocked(axios.get).mock.calls).toHaveLength(reads);
        expect(mocks.success).not.toHaveBeenCalled();
        expect(screen.getByText('Synthetic lead B')).toBeInTheDocument();
    });
});

describe('query refresh lifecycle', () => {
    it.each(['search', 'state', 'page'] as const)('owns the complete %s query and ignores its late failure', async kind => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        const old = deferred<Reply>();
        let reads = 0;
        loadLeads = async id => ++reads === 1 ? old.promise : rows(id, 'current query');
        const change = (first: boolean) => {
            if (kind === 'search') fireEvent.change(screen.getByLabelText('Search campaign leads'), { target: { value: first ? 'one' : 'two' } });
            else if (kind === 'state') fireEvent.change(screen.getByLabelText('Lead state filter'), { target: { value: first ? 'pending' : 'failed' } });
            else fireEvent.click(screen.getByRole('button', { name: first ? 'Next' : 'Prev' }));
        };
        change(true);
        expect(screen.queryByText('Synthetic lead A')).not.toBeInTheDocument();
        await waitFor(() => expect(reads).toBe(1));
        const oldSignal = latestSignal('A');
        change(false);
        expect(oldSignal?.aborted).toBe(true);
        await screen.findByText('Synthetic lead current query');
        await flush(() => old.reject(new Error('obsolete query failure')));
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(screen.getByText('Synthetic lead current query')).toBeInTheDocument();
    });

    it('lets manual refresh supersede a pending refresh of the same campaign', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        const old = deferred<Reply>();
        let reads = 0;
        loadLeads = async id => ++reads === 1 ? old.promise : rows(id, 'new refresh');
        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
        await waitFor(() => expect(reads).toBe(1));
        const oldSignal = latestSignal('A');
        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
        await screen.findByText('Synthetic lead new refresh');
        expect(oldSignal?.aborted).toBe(true);
        await flush(() => old.resolve(rows('A', 'old refresh')));
        expect(screen.queryByText('Synthetic lead old refresh')).not.toBeInTheDocument();
    });

    it('skips overlapping polls while a slow request is pending', async () => {
        const slow = deferred<Reply>();
        loadLeads = async () => slow.promise;
        render(<CallSchedulingPage />);
        await screen.findByRole('button', { name: /Fixture campaign A/ });
        await waitFor(() => expect(latestSignal('A')).toBeDefined());
        const signal = latestSignal('A');
        await act(async () => { await poll?.(); await poll?.(); });
        expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns/A/leads')).toHaveLength(1);
        expect(signal?.aborted).toBe(false);
        await flush(() => slow.resolve(rows('A')));
        await screen.findByText('Synthetic lead A');
    });

    it('shows failure without stale rows or zero-lead guidance, and retries only the read', async () => {
        const failed = deferred<Reply>();
        loadLeads = async id => id === 'B' ? failed.promise : rows(id);
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        select('B');
        expect(screen.queryByText('Synthetic lead A')).not.toBeInTheDocument();
        expect(screen.queryByText('No pending leads')).not.toBeInTheDocument();
        await flush(() => failed.reject(new Error('Read timed out')));
        expect(await screen.findByRole('alert')).toHaveTextContent('Read timed out');
        expect(screen.queryByRole('button', { name: 'Ignore' })).not.toBeInTheDocument();
        expect(screen.getByText('Readiness unknown')).toBeInTheDocument();
        expect(screen.queryByText('Ready')).not.toBeInTheDocument();
        loadLeads = async id => rows(id);
        fireEvent.click(screen.getByRole('button', { name: 'Retry campaign details' }));
        await screen.findByText('Synthetic lead B');
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(axios.post).not.toHaveBeenCalled();
    });

    it('does not restore a stale selection after an old poll finishes its list request', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        const oldList = deferred<Reply>();
        loadCampaigns = async () => oldList.promise;
        await act(async () => { void poll?.(); });
        await waitFor(() => expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns')).toHaveLength(2));
        select('B');
        await screen.findByText('Synthetic lead B');
        const aReads = vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns/A/leads').length;
        await flush(() => oldList.resolve({ data: [campaign('A'), campaign('B')] }));
        expect(screen.getByRole('button', { name: /Fixture campaign B/ })).toHaveClass('bg-primary/5');
        expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns/A/leads')).toHaveLength(aReads);
        expect(screen.getByText('Synthetic lead B')).toBeInTheDocument();
    });

    it('invalidates a delete confirmation even after returning to the original campaign', async () => {
        const confirmation = deferred<boolean>();
        mocks.confirm.mockReturnValue(confirmation.promise);
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(within(screen.getByText('Synthetic lead A').closest('tr')!).getByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        select('B'); await screen.findByText('Synthetic lead B');
        select('A'); await screen.findByText('Synthetic lead A');
        await flush(() => confirmation.resolve(true));
        expect(axios.delete).not.toHaveBeenCalled();
    });

    it('permits confirmed deletion for the current owned row', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        loadLeads = async () => ({ data: { leads: [], total_pages: 1 } });
        fireEvent.click(within(screen.getByText('Synthetic lead A').closest('tr')!).getByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(axios.delete).toHaveBeenCalledWith('/api/outbound/leads/lead-A'));
        await screen.findByText(/No leads yet/);
        expect(mocks.success).toHaveBeenCalledWith('Lead deleted');
    });

    it('aborts and invalidates pending reads on unmount', async () => {
        const slow = deferred<Reply>();
        loadLeads = async () => slow.promise;
        const view = render(<CallSchedulingPage />);
        await screen.findByRole('button', { name: /Fixture campaign A/ });
        await waitFor(() => expect(latestSignal('A')).toBeDefined());
        const signal = latestSignal('A');
        const reads = vi.mocked(axios.get).mock.calls.length;
        view.unmount();
        expect(signal?.aborted).toBe(true);
        await flush(() => slow.resolve(rows('A')));
        expect(vi.mocked(axios.get).mock.calls).toHaveLength(reads);
    });
});

describe('campaign statistics readiness', () => {
    it('treats loading statistics as unknown and uses fresh positive statistics', async () => {
        const fresh = deferred<Reply>();
        loadStats = async () => fresh.promise;
        render(<CallSchedulingPage />);
        await screen.findByRole('button', { name: /Fixture campaign A/ });
        expect(screen.queryByText('No pending leads')).not.toBeInTheDocument();
        expect(screen.getByText('Readiness unknown')).toBeInTheDocument();
        expect(screen.queryByText('Ready')).not.toBeInTheDocument();
        expect(screen.getByRole('button', { name: 'Start' })).toBeDisabled();
        expect(screen.getByRole('button', { name: 'Start' })).toHaveAttribute('title', 'Campaign statistics are not available yet.');
        await flush(() => fresh.resolve(stats(3)));
        await screen.findByText('Synthetic lead A');
        expect(screen.queryByText('No pending leads')).not.toBeInTheDocument();
        expect(screen.getByText('Ready')).toBeInTheDocument();
        expect(screen.queryByText('Readiness unknown')).not.toBeInTheDocument();
    });

    it('updates missing-lead guidance after a mutation refresh without replacing the campaign', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        expect(screen.queryByText(/No pending leads/)).not.toBeInTheDocument();
        loadStats = async () => stats(0, 4);
        loadLeads = async () => ({ data: { leads: [], total_pages: 1 } });
        fireEvent.click(screen.getByRole('button', { name: 'Ignore' }));
        await screen.findByText('No pending leads (canceled: 4)');
        expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns')).toHaveLength(1);
    });
});

describe('campaign removal and recycle ownership', () => {
    it('closes recycle when its campaign disappears during a poll', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'Recycle' }));
        await screen.findByRole('dialog', { name: 'Recycle Lead' });
        loadCampaigns = async () => ({ data: [campaign('B')] });
        await act(async () => { await poll?.(); });
        await screen.findByText('Synthetic lead B');
        expect(screen.queryByRole('dialog', { name: 'Recycle Lead' })).not.toBeInTheDocument();
        expect(axios.post).not.toHaveBeenCalled();
    });

    it('allows recycling an owned current lead', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'Recycle' }));
        const dialog = await screen.findByRole('dialog', { name: 'Recycle Lead' });
        fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/outbound/leads/lead-A/recycle', { mode: 'redial' }));
        await waitFor(() => expect(mocks.success).toHaveBeenCalledWith('Lead re-queued for re-dial'));
    });

    it('revokes archived lead actions and a pending confirmation when the new list fails', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        loadCampaigns = async () => ({ data: [{ ...campaign('B'), archived_at: '2026-11-11T12:00:00Z' }] });
        fireEvent.click(screen.getByRole('checkbox', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead B');
        const confirmation = deferred<boolean>();
        mocks.confirm.mockReturnValue(confirmation.promise);
        fireEvent.click(within(screen.getByText('Synthetic lead B').closest('tr')!).getByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        fireEvent.click(screen.getByRole('button', { name: 'Recycle' }));
        await screen.findByRole('dialog', { name: 'Recycle Lead' });
        const detailReads = vi.mocked(axios.get).mock.calls.filter(([url]) => url.includes('/campaigns/B/')).length;
        loadCampaigns = async () => { throw new Error('Current campaign list unavailable'); };
        fireEvent.click(screen.getByRole('checkbox', { name: 'Show archived' }));
        expect(screen.queryByText('Synthetic lead B')).not.toBeInTheDocument();
        expect(screen.queryByRole('dialog', { name: 'Recycle Lead' })).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Ignore' })).not.toBeInTheDocument();
        await screen.findByText('Current campaign list unavailable');
        await flush(() => confirmation.resolve(true));
        expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url.includes('/campaigns/B/'))).toHaveLength(detailReads);
        expect(axios.post).not.toHaveBeenCalled();
        expect(axios.delete).not.toHaveBeenCalled();
    });

    it.each(['success', 'failure'] as const)('ignores a pending detail %s after changing to an unavailable campaign list', async result => {
        const pending = deferred<Reply>();
        loadLeads = async () => pending.promise;
        render(<CallSchedulingPage />);
        await screen.findByRole('button', { name: /Fixture campaign A/ });
        await waitFor(() => expect(latestSignal('A')).toBeDefined());
        const signal = latestSignal('A');
        loadCampaigns = async () => { throw new Error('Current campaign list unavailable'); };
        fireEvent.click(screen.getByRole('checkbox', { name: 'Show archived' }));
        expect(signal?.aborted).toBe(true);
        await screen.findByText('Current campaign list unavailable');
        await flush(() => result === 'success' ? pending.resolve(rows('A', 'hidden campaign')) : pending.reject(new Error('obsolete detail failure')));
        expect(screen.queryByText('Synthetic lead hidden campaign')).not.toBeInTheDocument();
        expect(screen.queryByRole('alert')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: 'Ignore' })).not.toBeInTheDocument();
        expect(axios.post).not.toHaveBeenCalled();
        expect(axios.delete).not.toHaveBeenCalled();
    });

    it('starts auto-selected archive-view campaigns on page one', async () => {
        loadLeads = async (id, config) => rows(id, `${id} page ${config?.params.page}`);
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A page 1');
        fireEvent.click(screen.getByRole('button', { name: 'Next' }));
        await screen.findByText('Synthetic lead A page 2');
        loadCampaigns = async () => ({ data: [campaign('B')] });
        fireEvent.click(screen.getByRole('checkbox', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead B page 1');
        expect(screen.getByRole('button', { name: 'Prev' })).toBeDisabled();
        fireEvent.click(screen.getByRole('button', { name: 'Next' }));
        await screen.findByText('Synthetic lead B page 2');
        loadCampaigns = async () => ({ data: [campaign('A')] });
        fireEvent.click(screen.getByRole('checkbox', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead A page 1');
        expect(screen.getByRole('button', { name: 'Prev' })).toBeDisabled();
        expect(axios.post).not.toHaveBeenCalled();
    });

    it('rejects an old archive-filter list response', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        const old = deferred<Reply>();
        loadCampaigns = async () => old.promise;
        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
        await waitFor(() => expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns')).toHaveLength(2));
        const signal = vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns').slice(-1)[0]?.[1]?.signal;
        loadCampaigns = async () => ({ data: [campaign('B')] });
        fireEvent.click(screen.getByRole('checkbox', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead B');
        expect(signal?.aborted).toBe(true);
        await flush(() => old.resolve({ data: [campaign('A'), campaign('B')] }));
        expect(screen.queryByRole('button', { name: /Fixture campaign A/ })).not.toBeInTheDocument();
        expect(screen.getByText('Synthetic lead B')).toBeInTheDocument();
    });
});

it('refreshes selected details even when the campaign-list poll fails', async () => {
    render(<CallSchedulingPage />);
    await screen.findByText('Synthetic lead A');
    loadCampaigns = async () => { throw new Error('Campaign list unavailable'); };
    loadStats = async () => stats(0, 1);
    await act(async () => { await poll?.(); });
    expect(screen.getByText('No pending leads (canceled: 1)')).toBeInTheDocument();
    expect(screen.getByText('Needs attention')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('Synthetic lead A')).toBeInTheDocument();
});

it('does not claim ready when a configured recording is missing', async () => {
    loadCampaigns = async () => ({ data: [{ ...campaign('A'), voicemail_drop_enabled: true, voicemail_drop_media_uri: null }] });
    render(<CallSchedulingPage />);
    await screen.findByText('Synthetic lead A');
    expect(screen.getByText('Voicemail recording missing')).toBeInTheDocument();
    expect(screen.getByText('Needs attention')).toBeInTheDocument();
    expect(screen.queryByText('Ready')).not.toBeInTheDocument();
});

describe('voicemail campaign checkbox persistence', () => {
    const voicemailCheckbox = () => screen.getByRole('checkbox', { name: /Voicemail drop \(AMD/ });

    it('serializes an unchecked new-campaign checkbox as JSON false', async () => {
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'New Campaign' }));
        expect(voicemailCheckbox()).toBeChecked();
        fireEvent.click(voicemailCheckbox());
        // The existing Name control is the first text field in the settings form.
        const dialog = screen.getByRole('dialog', { name: 'Create Campaign' });
        fireEvent.change(within(dialog).getAllByRole('textbox')[0], { target: { value: 'Synthetic disabled campaign' } });
        vi.mocked(axios.post).mockResolvedValue({ data: { id: 'A' } });
        fireEvent.click(within(dialog).getByRole('button', { name: 'Create' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/outbound/campaigns', expect.objectContaining({
            name: 'Synthetic disabled campaign', voicemail_drop_enabled: false, consent_enabled: false,
        })));
        expect({ endpoint:'/api/outbound/campaigns', body:vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/outbound/campaigns')![1] }).toEqual(savedPayload);
        expect(vi.mocked(axios.post).mock.calls.some(([url]) => url.includes('recordings'))).toBe(false);
    });

    it.each([false, 0])('reopens persisted %s unchecked and starts without requiring a recording', async persisted => {
        let saved = { ...campaign('A'), voicemail_drop_enabled: persisted, voicemail_drop_media_uri: '' };
        loadCampaigns = async () => ({ data: [saved] });
        vi.mocked(axios.patch).mockImplementation(async (_url, payload) => {
            saved = { ...saved, ...(payload as Partial<typeof saved>), voicemail_drop_enabled: 0 };
            return { data: saved };
        });
        render(<CallSchedulingPage />);
        await screen.findByText('Synthetic lead A');
        expect(screen.getByText('Ready')).toBeInTheDocument();
        expect(screen.queryByText('Voicemail recording missing')).not.toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Start' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/outbound/campaigns/A/status', { status: 'running', cancel_pending: false }));
        expect(saved.voicemail_drop_media_uri).toBe('');
        vi.mocked(axios.post).mockClear();
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        expect(voicemailCheckbox()).not.toBeChecked();
        // Toggle twice to exercise the UI's false-value mutation, then save/reopen.
        fireEvent.click(voicemailCheckbox());
        fireEvent.click(voicemailCheckbox());
        fireEvent.click(screen.getByRole('button', { name: 'Save' }));
        await waitFor(() => expect(axios.patch).toHaveBeenCalledWith('/api/outbound/campaigns/A', expect.objectContaining({ voicemail_drop_enabled: false })));
        await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        expect(voicemailCheckbox()).not.toBeChecked();
        fireEvent.click(within(screen.getByRole('dialog')).getAllByRole('button', { name: 'Close' })[0]);
        fireEvent.click(screen.getByRole('button', { name: 'Start' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/outbound/campaigns/A/status', { status: 'running', cancel_pending: false }));
    });
});
