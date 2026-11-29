// @vitest-environment jsdom
import savedPayload from '@/pages/__payloads__/CallSchedulingPage.json';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios, { type AxiosRequestConfig } from 'axios';
import CallSchedulingPage, { type GlobalSchedulingSummary } from './CallSchedulingPage';
import { MemoryRouter, useLocation } from 'react-router-dom';

const mocks = vi.hoisted(() => ({ confirm: vi.fn(), success: vi.fn(), error: vi.fn() }));
const preferenceSave = vi.hoisted(() => vi.fn(async () => true));
vi.mock('../lib/uiPreferences', () => ({ useUiPreferences: () => ({ preferences: {}, loading: false, error: '', saving: false, save: preferenceSave, retry: () => {} }) }));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: mocks.confirm }) }));
vi.mock('sonner', () => ({ toast: { custom: vi.fn(), success: mocks.success, error: mocks.error, info: vi.fn() } }));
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
const globalSummary: GlobalSchedulingSummary = { generated_at: '2026-11-28T12:00:00Z', campaigns_active: 2, leads_total: 20, pending: 5, leased: 1, in_call: 2, done: 9, attention: 3, attention_by_category: { unreachable: 1, dial_error: 1, consent_declined: 1 }, today: { dialed: 12, reached: 5, voicemail: 3, failed: 4 }, pace_per_hour: 12, next_window_starts_at: null };
let loadGlobalSummary: () => Promise<Reply>;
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
    loadGlobalSummary = async () => ({ data: globalSummary });
    loadStats = async () => stats();
    loadLeads = async id => rows(id);
    loadCampaigns = async () => ({ data: [campaign('A'), campaign('B')] });
    vi.mocked(axios.get).mockImplementation(async (url, config) => {
        if (url === '/api/outbound/summary') return loadGlobalSummary();
        if (/^\/api\/outbound\/campaigns\/[^/]+\/summary$/.test(url)) return { data: { generated_at: globalSummary.generated_at, timezone: 'UTC', status: 'paused', today: globalSummary.today, pace: { per_hour: 12, in_window_now: true, next_dial_at: null, next_window_starts_at: null, remaining_window_minutes: null, window: '00:00–23:59' }, totals: { ...globalSummary }, attention: { total: 3, by_category: globalSummary.attention_by_category } } };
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

describe('scheduling header (mock: title row with actions, one readiness line, tabs)', () => {
    it.each([[13, '1:11 PM'], [11, '11:11 AM']])('shows server time without seconds at hour %s and keeps the campaign clock in its panel', async (hour, clock) => {
        vi.mocked(Date.now).mockReturnValue(Date.UTC(2026, 10, 12, Number(hour), 11, 43));
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        const title=screen.getByRole('heading',{level:1,name:'Call scheduling'});
        const row=title.closest('[data-page-title-row]')!;
        const actions=screen.getByLabelText('Scheduling actions');
        expect(row).toContainElement(actions);
        expect(within(actions).getAllByRole('button').map(button=>button.textContent)).toEqual(['Refresh','New campaign']);
        const readiness=row.parentElement!.querySelector('[data-readiness]')!;
        expect(readiness.textContent).toBe(`2 campaigns dialing·Server time ${clock} · UTC·Next dial unavailable`);
        expect(readiness).toHaveClass('tabular-nums');
        expect(readiness.textContent).not.toMatch(/:43/);
        expect(readiness.parentElement!.nextElementSibling).toHaveAttribute('role','tablist');
        expect(screen.queryByLabelText('Scheduling clocks')).toBeNull();
        expect(screen.getByLabelText('Campaign clock')).toHaveTextContent(/Now \d\d:\d\d UTC · within window/);
        expect(screen.queryByRole('button',{name:/help$/})).toBeNull();
    });
});

describe('campaign lead query ownership', () => {
    it('hides old rows immediately and ignores a late A success after B is ready', async () => {
        const oldA = deferred<Reply>();
        let initialA = true;
        loadLeads = async id => id === 'A' && !initialA ? oldA.promise : rows(id);
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        const old = deferred<Reply>();
        let reads = 0;
        loadLeads = async id => ++reads === 1 ? old.promise : rows(id, 'current query');
        const change = (first: boolean) => {
            if (kind === 'search') fireEvent.change(screen.getByLabelText('Search campaign leads'), { target: { value: first ? 'one' : 'two' } });
            else if (kind === 'state') fireEvent.change(screen.getByLabelText('Lead state filter'), { target: { value: first ? 'pending' : 'failed' } });
            else fireEvent.click(screen.getByRole('button', { name: first ? 'Next page' : 'Previous page' }));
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(within(screen.getByText('Synthetic lead A').closest('tr')!).getByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        select('B'); await screen.findByText('Synthetic lead B');
        select('A'); await screen.findByText('Synthetic lead A');
        await flush(() => confirmation.resolve(true));
        expect(axios.delete).not.toHaveBeenCalled();
    });

    it('permits confirmed deletion for the current owned row', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        const view = render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
        await screen.findByRole('dialog', { name: 'Retry lead' });
        loadCampaigns = async () => ({ data: [campaign('B')] });
        await act(async () => { await poll?.(); });
        await screen.findByText('Synthetic lead B');
        expect(screen.queryByRole('dialog', { name: 'Retry lead' })).not.toBeInTheDocument();
        expect(axios.post).not.toHaveBeenCalled();
    });

    it('allows recycling an owned current lead', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
        const dialog = await screen.findByRole('dialog', { name: 'Retry lead' });
        fireEvent.click(within(dialog).getByRole('button', { name: 'Confirm' }));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/outbound/leads/lead-A/recycle', { mode: 'redial' }));
        await waitFor(() => expect(mocks.success).toHaveBeenCalledWith('Lead re-queued for re-dial'));
    });

    it('revokes archived lead actions and a pending confirmation when the new list fails', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        loadCampaigns = async () => ({ data: [{ ...campaign('B'), archived_at: '2026-11-11T12:00:00Z' }] });
        fireEvent.click(screen.getByRole('button', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead B');
        const confirmation = deferred<boolean>();
        mocks.confirm.mockReturnValue(confirmation.promise);
        fireEvent.click(within(screen.getByText('Synthetic lead B').closest('tr')!).getByRole('button', { name: 'Delete' }));
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
        await screen.findByRole('dialog', { name: 'Retry lead' });
        const detailReads = vi.mocked(axios.get).mock.calls.filter(([url]) => url.includes('/campaigns/B/')).length;
        loadCampaigns = async () => { throw new Error('Current campaign list unavailable'); };
        fireEvent.click(screen.getByRole('button', { name: 'Show archived' }));
        expect(screen.queryByText('Synthetic lead B')).not.toBeInTheDocument();
        expect(screen.queryByRole('dialog', { name: 'Retry lead' })).not.toBeInTheDocument();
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByRole('button', { name: /Fixture campaign A/ });
        await waitFor(() => expect(latestSignal('A')).toBeDefined());
        const signal = latestSignal('A');
        loadCampaigns = async () => { throw new Error('Current campaign list unavailable'); };
        fireEvent.click(screen.getByRole('button', { name: 'Show archived' }));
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A page 1');
        fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
        await screen.findByText('Synthetic lead A page 2');
        loadCampaigns = async () => ({ data: [campaign('B')] });
        fireEvent.click(screen.getByRole('button', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead B page 1');
        expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
        fireEvent.click(screen.getByRole('button', { name: 'Next page' }));
        await screen.findByText('Synthetic lead B page 2');
        loadCampaigns = async () => ({ data: [campaign('A')] });
        fireEvent.click(screen.getByRole('button', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead A page 1');
        expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
        expect(axios.post).not.toHaveBeenCalled();
    });

    it('rejects an old archive-filter list response', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        const old = deferred<Reply>();
        loadCampaigns = async () => old.promise;
        fireEvent.click(screen.getByRole('button', { name: 'Refresh' }));
        await waitFor(() => expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns')).toHaveLength(2));
        const signal = vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns').slice(-1)[0]?.[1]?.signal;
        loadCampaigns = async () => ({ data: [campaign('B')] });
        fireEvent.click(screen.getByRole('button', { name: 'Show archived' }));
        await screen.findByText('Synthetic lead B');
        expect(signal?.aborted).toBe(true);
        await flush(() => old.resolve({ data: [campaign('A'), campaign('B')] }));
        expect(screen.queryByRole('button', { name: /Fixture campaign A/ })).not.toBeInTheDocument();
        expect(screen.getByText('Synthetic lead B')).toBeInTheDocument();
    });
});

it('refreshes selected details even when the campaign-list poll fails', async () => {
    render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
    await screen.findByText('Synthetic lead A');
    loadCampaigns = async () => { throw new Error('Campaign list unavailable'); };
    loadStats = async () => stats(0, 1);
    await act(async () => { await poll?.(); });
    expect(screen.getByText('No pending leads (canceled: 1)')).toBeInTheDocument();
    expect(screen.getByLabelText('Campaign readiness')).toHaveTextContent('Needs attention');
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('Synthetic lead A')).toBeInTheDocument();
});

it('does not claim ready when a configured recording is missing', async () => {
    loadCampaigns = async () => ({ data: [{ ...campaign('A'), voicemail_drop_enabled: true, voicemail_drop_media_uri: null }] });
    render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
    await screen.findByText('Synthetic lead A');
    expect(screen.getByText('Voicemail recording missing')).toBeInTheDocument();
    expect(screen.getByLabelText('Campaign readiness')).toHaveTextContent('Needs attention');
    expect(screen.queryByText('Ready')).not.toBeInTheDocument();
});

describe('voicemail campaign checkbox persistence', () => {
    const voicemailCheckbox = () => screen.getByRole('checkbox', { name: /Voicemail drop \(AMD/ });

    it('serializes an unchecked new-campaign checkbox as JSON false', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'New campaign' }));
        expect(voicemailCheckbox()).toBeChecked();
        fireEvent.click(voicemailCheckbox());
        const dialog = screen.getByRole('dialog', { name: 'Create Campaign' });
        fireEvent.change(within(dialog).getByRole('textbox', {name: 'Name'}), { target: { value: 'Synthetic disabled campaign' } });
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
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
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

function LocationProbe() { const location = useLocation(); return <output aria-label="Current scheduling URL">{location.search}</output>; }
describe('scheduling shell', () => {
    it('synchronizes the VICIdial tab with the URL and preserves other parameters', async () => {
        render(<MemoryRouter initialEntries={['/scheduling?tab=campaigns&keep=yes']}><CallSchedulingPage /><LocationProbe /></MemoryRouter>);
        const tab = await screen.findByRole('tab', { name: 'VICIdial remote agents' });
        fireEvent.click(tab);
        expect(screen.getByLabelText('Current scheduling URL')).toHaveTextContent('tab=vicidial');
        expect(screen.getByLabelText('Current scheduling URL')).toHaveTextContent('keep=yes');
        expect(screen.getByRole('tab', { name: 'VICIdial remote agents' })).toHaveAttribute('aria-selected', 'true');
    });
    it('opens lead details without discarding the selected campaign', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'Details' }));
        expect(await screen.findByRole('dialog')).toHaveTextContent('Lead details');
        expect(screen.getByRole('dialog')).toHaveTextContent('synthetic-A');
    });
});

it('revokes an ignore confirmation after switching campaigns', async () => {
    const confirmation = deferred<boolean>(); mocks.confirm.mockReturnValue(confirmation.promise);
    render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
    await screen.findByText('Synthetic lead A');
    fireEvent.click(within(screen.getByText('Synthetic lead A').closest('tr')!).getByRole('button', { name: 'Ignore' }));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledWith(expect.objectContaining({ description: 'Ignore this lead? AVA will not dial it again until you restore it.' })));
    select('B'); await screen.findByText('Synthetic lead B');
    await flush(() => confirmation.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
});

it('offers Restore for ignored rows and retains the reversible recycle confirmation', async () => {
    loadLeads = async () => ({ data: { leads: [{ ...lead('A'), state: 'canceled' }], total_pages: 1 } });
    render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
    await screen.findByText('Synthetic lead A');
    expect(screen.getByRole('button', { name: 'Ignored' })).toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Restore' }));
    expect(await screen.findByRole('dialog', { name: 'Retry lead' })).toHaveTextContent('Keep attempt history; set lead back to pending.');
});

describe('scheduling summary and lead filters', () => {
    it('retains the nineteen baseline campaign controls in their current locations without mutation',async()=>{
        loadLeads=async()=>({data:{leads:[{...lead('A'),last_call_history_call_id:'synthetic-history-proof'}],total_pages:2}});
        render(<MemoryRouter><CallSchedulingPage/></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        for(const name of ['Refresh','New campaign','Edit','Clone','Archive','Start','Previous page','Next page'])expect(screen.getByRole('button',{name})).toBeVisible();
        expect(screen.getByRole('tab',{name:'AVA campaigns'})).toBeVisible();
        expect(screen.getByRole('tab',{name:'VICIdial remote agents'})).toBeVisible();
        expect(screen.getByRole('button',{name:'Show archived'})).toBeVisible();
        expect(screen.getByRole('button',{name:/Fixture campaign A/})).toBeVisible();
        expect(screen.getByRole('textbox',{name:'Search campaign leads'})).toBeVisible();
        expect(screen.getByRole('combobox',{name:'Lead state filter'})).toBeVisible();
        const row=screen.getByText('Synthetic lead A').closest('tr')!;
        for(const name of ['Details','Retry','Ignore'])expect(within(row).getByRole('button',{name})).toBeVisible();
        // Delete lead and Delete campaign live in their ⋯ menus (mock), confirm kept.
        fireEvent.click(within(row).getByLabelText('More actions for Synthetic lead A'));
        expect(within(row).getByRole('button',{name:'Delete'})).toBeVisible();
        fireEvent.click(screen.getByLabelText('More actions for Fixture campaign A'));
        expect(screen.getAllByRole('button',{name:'Delete'}).find(button=>!button.closest('tr'))).toBeVisible();
        fireEvent.click(within(row).getByRole('button',{name:'Details'}));
        expect(screen.getByRole('button',{name:'Open Call History'})).toBeVisible();
        expect(axios.post).not.toHaveBeenCalled();expect(axios.delete).not.toHaveBeenCalled();
    });

    it('uses repeatable last_outcome and server attention filters with search and paging', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        fireEvent.click(screen.getByRole('button', { name: 'Failed' }));
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/outbound/campaigns/A/leads', expect.objectContaining({ params: expect.objectContaining({ last_outcome: ['error', 'no_answer', 'busy', 'congestion', 'chanunavail', 'canceled'], attention: undefined, page: 1 }), paramsSerializer: { indexes: null } })));
        fireEvent.click(screen.getByRole('button', { name: 'Show these leads →' }));
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/outbound/campaigns/A/leads', expect.objectContaining({ params: expect.objectContaining({ attention: true, last_outcome: undefined, page: 1 }) })));
        fireEvent.change(screen.getByRole('textbox', { name: 'Search campaign leads' }), { target: { value: 'Synthetic' } });
        await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/outbound/campaigns/A/leads', expect.objectContaining({ params: expect.objectContaining({ attention: true, q: 'Synthetic' }) })));
    });
    it('uses global queue figures without inventing automatic retries', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await waitFor(() => expect(screen.getByRole('region', { name: 'Queue' })).toHaveTextContent('9 of 20 leads done'));
        const attention=screen.getByRole('region', { name: 'Needs attention' });
        expect(within(attention).queryByText('Retries exhausted')).toBeNull();
        expect(within(attention).queryByText('Not available')).toBeNull();
        for(const caption of ['Consent declined','Dial errors','Unreachable'])expect(within(attention).getByText(caption)).toBeVisible();
        expect(screen.getByRole('region', { name: 'Queue' })).toHaveTextContent('At the current pace the queue empties by');
        expect(screen.queryByRole('button',{name:/help$/})).toBeNull();
        expect(axios.get).toHaveBeenCalledWith('/api/outbound/summary', expect.objectContaining({ signal: expect.any(AbortSignal) }));
        expect(axios.get).toHaveBeenCalledWith('/api/outbound/campaigns/A/summary', expect.anything());
    });
    it('keeps campaign controls available when new summaries fail', async () => {
        loadGlobalSummary = async () => { throw new Error('Summary unavailable'); };
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        expect(screen.getByRole('button', { name: 'Start' })).toBeEnabled();
        expect(screen.getByRole('region', { name: 'Queue' })).toHaveTextContent('Queue summary unavailable.');
    });
    it('distinguishes consent-gate attention rows from operator-ignored rows', async () => {
        loadLeads = async () => ({ data: { leads: [{ ...lead('A'), state: 'canceled', last_outcome: 'consent_denied' }], total: 1, total_pages: 1 } });
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        expect(screen.getByRole('button', { name: 'Retry' })).toBeEnabled();
        expect(screen.getByRole('button', { name: 'Ignored' })).toBeDisabled();
        expect(screen.queryByRole('button', { name: 'Restore' })).not.toBeInTheDocument();
    });
});

it('does not let a slow campaign summary block the global queue', async () => {
    const pending = deferred<Reply>();
    const original = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation((url, config) => url === '/api/outbound/campaigns/B/summary' ? pending.promise : original(url, config));
    const view = render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
    await waitFor(() => expect(screen.getByRole('region', { name: 'Queue' })).toHaveTextContent('9 of 20 leads done'));
    view.unmount();
    await flush(() => pending.resolve({ data: {} }));
});

it('exports every filtered page and revokes the download URL', async () => {
    const createUrl = vi.fn(() => 'blob:synthetic-export'); const revoke = vi.fn();
    const OriginalUrl = URL;
    vi.stubGlobal('URL', class extends OriginalUrl { static createObjectURL = createUrl; static revokeObjectURL = revoke; });
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        const original = loadLeads;
        loadLeads = async (id, config) => Number(config?.params.page_size) === 200 ? { data: { leads: [lead(id, `export ${config?.params.page}`)], total_pages: 2 } } : original(id, config);
        fireEvent.click(screen.getByRole('button', { name: 'Export' }));
        await waitFor(() => expect(click).toHaveBeenCalledTimes(1));
        expect(axios.get).toHaveBeenCalledWith('/api/outbound/campaigns/A/leads', expect.objectContaining({ params: expect.objectContaining({ page: 2, page_size: 200 }) }));
        expect(revoke).toHaveBeenCalledWith('blob:synthetic-export');
    } finally { vi.unstubAllGlobals(); }
});

it('cancels an export when its lead query loses ownership', async () => {
    const OriginalUrl = URL; const createUrl = vi.fn();
    vi.stubGlobal('URL', class extends OriginalUrl { static createObjectURL = createUrl; static revokeObjectURL = vi.fn(); });
    try {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        const pending = deferred<Reply>(); const original = loadLeads;
        loadLeads = async (id, config) => Number(config?.params.page_size) === 200 ? pending.promise : original(id, config);
        fireEvent.click(screen.getByRole('button', { name: 'Export' }));
        const signal = vi.mocked(axios.get).mock.calls.find(([url, config]) => url === '/api/outbound/campaigns/A/leads' && (config?.params as { page_size?: number } | undefined)?.page_size === 200)?.[1]?.signal;
        select('B'); await screen.findByText('Synthetic lead B');
        expect(signal?.aborted).toBe(true);
        await flush(() => pending.resolve({ data: { leads: [lead('A')], total_pages: 1 } }));
        expect(createUrl).not.toHaveBeenCalled();
    } finally { vi.unstubAllGlobals(); }
});

it('quotes CSV punctuation and multiline text while exporting spreadsheet formulas as text', async () => {
    const cases = [
        { name: 'Doe, "Pat"\r\nSecond line', encoded: '"Doe, ""Pat""\r\nSecond line"' },
        { name: '=1+1', encoded: '"\'=1+1"' },
        { name: '+SUM(1,2)', encoded: '"\'+SUM(1,2)"' },
        { name: '-1+1', encoded: '"\'-1+1"' },
        { name: '@SUM(1,2)', encoded: '"\'@SUM(1,2)"' },
        { name: '  =1+1', encoded: '"\'  =1+1"' },
        { name: '\t=1+1', encoded: '"\'\t=1+1"' },
        { name: '\r=1+1', encoded: '"\'\r=1+1"' },
        { name: '\n=1+1', encoded: '"\'\n=1+1"' },
    ];
    const OriginalUrl = URL; const blobs: Blob[] = [];
    const createUrl = vi.fn((blob: Blob) => { blobs.push(blob); return 'blob:synthetic-csv-safety'; });
    vi.stubGlobal('URL', class extends OriginalUrl { static createObjectURL = createUrl; static revokeObjectURL = vi.fn(); });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        const original = loadLeads;
        loadLeads = async (id, config) => Number(config?.params.page_size) === 200 ? { data: { leads: cases.map((row, index) => ({ ...lead(id), id: `csv-${index}`, name: row.name, phone_number: '+synthetic-number' })), total_pages: 1 } } : original(id, config);
        fireEvent.click(screen.getByRole('button', { name: 'Export' }));
        await waitFor(() => expect(blobs).toHaveLength(1));
        const csv = await new Promise<string>((resolve, reject) => { const reader = new FileReader(); reader.onload = () => resolve(String(reader.result)); reader.onerror = reject; reader.readAsText(blobs[0]); });
        expect(csv).toMatch(/^"Name","Number","State","Agent","Attempts","Last outcome","Last attempt"\r\n/);
        for (const row of cases) expect(csv).toContain(`${row.encoded},"'+synthetic-number","pending","","0","",""`);
    } finally { vi.unstubAllGlobals(); }
});

describe('scheduling cards and leads match the mock', () => {
    it('shows Draft only when above zero, accent queue bar, tinted pills and lead rows with display names', async () => {
        loadCampaigns = async () => ({ data: [{ ...campaign('A'), default_context: 'demo_agent' }, campaign('B')] });
        const original = vi.mocked(axios.get).getMockImplementation()!;
        vi.mocked(axios.get).mockImplementation(async (url, config) => url === '/api/outbound/meta'
            ? { data: { agents: [{ slug: 'demo_agent', display_name: 'Appointments' }], iana_timezones: ['UTC'], server_timezone: 'UTC' } }
            : original(url, config));
        loadLeads = async () => ({ data: { leads: [{ ...lead('A'), context_override: 'demo_agent', state: 'failed', last_outcome: 'error', attempt_count: 2 }], total: 1, total_pages: 3 } });
        const view = render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        const campaigns = screen.getByRole('region', { name: 'Campaigns' });
        expect(within(campaigns).queryByText('Draft')).toBeNull();
        for (const caption of ['Dialing', 'Scheduled', 'Paused', 'Completed']) expect(within(campaigns).getByText(caption)).toBeVisible();
        const queue = screen.getByRole('region', { name: 'Queue' });
        expect(within(queue).getByRole('img', { name: 'Queue progress' }).querySelector('[data-share-fill]')).toHaveClass('bg-brand-text');
        expect(within(screen.getByRole('region', { name: 'Outcomes' })).getByRole('button', { name: 'Failed' })).toHaveClass('text-danger');
        const row = screen.getByText('Synthetic lead A').closest('tr')!;
        expect(within(row).getByText('Dial error')).toHaveClass('text-brand-text');
        expect(within(row).getByText('Appointments')).toBeVisible();
        expect(within(row).getByText('Failed')).toHaveClass('text-danger');
        expect(within(row).queryByText('error')).toBeNull();
        expect(within(screen.getByRole('navigation', { name: 'Lead pages' })).getAllByRole('button').map(b => b.getAttribute('aria-label'))).toEqual(['Previous page', 'Page 1', 'Page 2', 'Page 3', 'Next page']);
        expect(screen.getAllByRole('columnheader')[0]).toHaveClass('uppercase');
        view.unmount();
        loadCampaigns = async () => ({ data: [campaign('A'), { ...campaign('B'), status: 'draft' }] });
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        expect(within(screen.getByRole('region', { name: 'Campaigns' })).getByText('Draft')).toBeVisible();
    });
    it('folds Needs attention into the State select', async () => {
        render(<MemoryRouter><CallSchedulingPage /></MemoryRouter>);
        await screen.findByText('Synthetic lead A');
        fireEvent.change(screen.getByRole('combobox', { name: 'Lead state filter' }), { target: { value: '__attention' } });
        await waitFor(() => expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === '/api/outbound/campaigns/A/leads').slice(-1)[0]?.[1]?.params).toMatchObject({ attention: true, state: undefined }));
    });
});
