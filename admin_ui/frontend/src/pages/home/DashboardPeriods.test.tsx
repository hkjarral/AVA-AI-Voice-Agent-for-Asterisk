// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import Home from './Home';
import type { UiPreferences } from '../../lib/uiPreferences';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';
import { QueryContext, QueryStore } from '../../lib/query';
vi.mock('axios');
vi.mock('../../auth/AuthContext', () => ({
    useAuth: () => ({ isAdmin: false, capabilities: ['config.read', 'calls.read'], user: null }),
}));
vi.mock('../../components/dashboard/DashboardHealth', () => ({
    useDashboardHealth: () => ({ snapshot: null, loading: false, isStale: true }),
}));
const prefs = vi.hoisted(() => ({
    preferences: {} as UiPreferences,
    loading: false,
    error: '',
    saving: false,
    save: vi.fn(),
    retry: vi.fn(),
}));
vi.mock('../../lib/uiPreferences', () => ({ useUiPreferences: () => prefs }));
const sample = {
    window: {
        since: '2026-01-01T00:00:00Z',
        until: '2026-01-02T00:00:00Z',
        hours: 24,
        timezone: 'UTC',
    },
    period_counts: { '24h': 0, '7d': 2, '30d': 3, all: 4 },
    observed_at: '2026-01-02T00:00:00Z',
    history: {
        state: 'ready',
        total: 0,
        outcomes: {
            completed: 0,
            transferred: 0,
            abandoned: 0,
            no_response: 0,
            failed: 0,
            unknown: 0,
        },
        duration: {
            average_seconds: null,
            median_seconds: null,
            sample_calls: 0,
            denominator: 'Recorded durations',
        },
        latency: {
            median_ms: null,
            sample_calls: 0,
            sample_turns: 0,
            coverage: 'pipeline_calls_only',
            definition: 'Synthetic definition',
        },
        recent_calls: [],
        hangup: { caller: 1, ava: 3, unknown: 5 },
    },
    arrivals: { state: 'ready', minutes: 1440, bucket_seconds: 1440, buckets: [] },
    agents: {
        state: 'ready',
        enabled: 1,
        disabled: 0,
        total: 1,
        issues: 1,
        rows: [
            {
                slug: 'synthetic',
                name: 'Synthetic',
                enabled: true,
                issues: [{ code: 'test', detail: 'Should be in bell', href: '/agents' }],
            },
        ],
    },
};
const page = () =>
    render(
        <ConfirmDialogProvider>
            <QueryContext.Provider value={new QueryStore()}>
                <MemoryRouter>
                    <Home />
                </MemoryRouter>
            </QueryContext.Provider>
        </ConfirmDialogProvider>
    );
beforeEach(() => {
    vi.resetAllMocks();
    prefs.preferences = {};
    prefs.loading = false;
    prefs.error = '';
    prefs.save.mockResolvedValue(true);
    vi.mocked(axios.get).mockImplementation(async url => {
        const path = String(url);
        if (path.startsWith('/api/home/overview')) {
            const params = new URLSearchParams(path.split('?')[1]);
            return {
                data: {
                    ...sample,
                    window: {
                        ...sample.window,
                        ...(params.get('window') === 'all' ? { since: null, label: 'all' } : {}),
                        hours:
                            params.get('window') === '7d'
                                ? 168
                                : params.get('window') === '30d'
                                  ? 720
                                  : params.get('window') === 'all'
                                    ? null
                                    : 24,
                    },
                    arrivals: {
                        ...sample.arrivals,
                        minutes: params.get('calls_window') === '30m' ? 30 : 1440,
                    },
                },
            };
        }
        if (path === '/api/home/checklist')
            return {
                data: {
                    items: [],
                    dismissed: true,
                    whats_new: { available: true, dismissed: false },
                },
            };
        if (path === '/api/alerts?limit=6') return { data: { alerts: [] } };
        if (path === '/api/v1/health') return { data: { state: 'ready', components: [] } };
        if (path === '/api/wizard/status') return { data: { stage: 'complete' } };
        throw Error('Unexpected synthetic URL');
    });
});
it('opens Calls on 24h and auto-selects the shortest nonempty period for each never-chosen history card', async () => {
    page();
    await waitFor(() =>
        expect(
            within(screen.getByRole('radiogroup', { name: 'Call outcomes period' })).getByRole(
                'radio',
                { name: '7d' }
            )
        ).toHaveAttribute('aria-checked', 'true')
    );
    expect(
        within(screen.getByRole('radiogroup', { name: 'Calls window' })).getByRole('radio', {
            name: '24h',
        })
    ).toHaveAttribute('aria-checked', 'true');
    expect(
        within(screen.getByRole('radiogroup', { name: 'Conversation quality period' })).getByRole(
            'radio',
            { name: '7d' }
        )
    ).toHaveAttribute('aria-checked', 'true');
    expect(screen.getAllByText('No calls in the last 24 h · showing last 7 days')).toHaveLength(2);
    expect(prefs.save).not.toHaveBeenCalled();
    expect(screen.queryByText("What's new in 8.0")).toBeNull();
    expect(screen.queryByRole('region', { name: 'Agent routing attention' })).toBeNull();
    expect(screen.getByRole('link', { name: '1 issues' })).toHaveAttribute(
        'href',
        '/agents?status=attention'
    );
});
it('respects a saved empty 24h choice and changes each card independently', async () => {
    prefs.preferences = {
        dashboard: { outcomes_period: '24h', quality_period: '30d', calls_window: '24h' },
    };
    page();
    await waitFor(() =>
        expect(axios.get).toHaveBeenCalledWith(
            '/api/home/overview?window=30d&calls_window=24h&section=history',
            { timeout: 10000 }
        )
    );
    fireEvent.click(
        within(screen.getByRole('radiogroup', { name: 'Calls window' })).getByRole('radio', {
            name: '30m',
        })
    );
    await waitFor(() =>
        expect(axios.get).toHaveBeenCalledWith(
            '/api/home/overview?window=24h&calls_window=30m&section=history',
            { timeout: 10000 }
        )
    );
    expect(prefs.save).toHaveBeenCalledWith({ dashboard: { calls_window: '30m' } });
    expect(
        within(screen.getByRole('radiogroup', { name: 'Call outcomes period' })).getByRole('radio', {
            name: '24h',
        })
    ).toHaveAttribute('aria-checked', 'true');
    expect(
        within(screen.getByRole('radiogroup', { name: 'Conversation quality period' })).getByRole(
            'radio',
            { name: '30d' }
        )
    ).toHaveAttribute('aria-checked', 'true');
    expect(screen.queryByText('No calls in the last 24 h · showing last 7 days')).toBeNull();
});
it('does not use an auto-fallback until preference absence has been verified', async () => {
    prefs.loading = true;
    page();
    await waitFor(() =>
        expect(axios.get).toHaveBeenCalledWith(
            '/api/home/overview?window=24h&calls_window=24h&section=history',
            { timeout: 10000 }
        )
    );
    expect(
        within(screen.getByRole('radiogroup', { name: 'Call outcomes period' })).getByRole('radio', {
            name: '24h',
        })
    ).toHaveAttribute('aria-checked', 'true');
    expect(screen.queryByText('No calls in the last 24 h · showing last 7 days')).toBeNull();
});
it('keeps quality unavailable rather than displaying a different period when its read fails', async () => {
    prefs.preferences = { dashboard: { outcomes_period: '24h', quality_period: '30d' } };
    const get = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation((url, options) =>
        String(url).includes('window=30d')
            ? Promise.reject(Error('Synthetic failure'))
            : get(url, options)
    );
    page();
    await screen.findByRole('button', { name: 'Retry' });
    const quality = within(screen.getByRole('region', { name: 'Conversation quality' }));
    expect(quality.getAllByText('Unavailable').length).toBeGreaterThan(0);
    expect(quality.queryByText('Not measured for this agent type')).toBeNull();
});
it('maps the window hangup counts into the shared split without chart help glyphs', async () => {
    prefs.preferences = { dashboard: { outcomes_period: '24h', quality_period: '24h' } };
    page();
    expect(await screen.findByText('Caller hung up 25%')).toBeVisible();
    expect(screen.getByText('75% AVA hung up')).toBeVisible();
    expect(screen.getByRole('img', { name: /^Caller 25%, AVA 75%/ })).toBeVisible();
    expect(screen.queryByRole('button', { name: 'Call starts help' })).toBeNull();
});
it('renders the accepted all-time window for independent outcome and quality choices', async () => {
    prefs.preferences = { dashboard: { outcomes_period: 'all', quality_period: 'all' } };
    page();
    expect(await screen.findByText('Caller hung up 25%')).toBeVisible();
    expect(
        within(screen.getByRole('region', { name: 'Call outcomes' })).getByText(
            'Recorded calls · all time · UTC'
        )
    ).toBeVisible();
    expect(
        within(screen.getByRole('radiogroup', { name: 'Conversation quality period' })).getByRole(
            'radio',
            { name: 'All' }
        )
    ).toHaveAttribute('aria-checked', 'true');
    expect(axios.get).toHaveBeenCalledWith(
        '/api/home/overview?window=all&calls_window=24h&section=history',
        { timeout: 10000 }
    );
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
});
it('keeps null period counts unavailable without treating them as zero or rejecting forbidden history', async () => {
    const get = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async (url, options) => {
        const response = await get(url, options);
        if (!String(url).includes('section=history')) return response;
        return {
            data: {
                ...sample,
                period_counts: null,
                history: {
                    ...sample.history,
                    state: 'forbidden',
                    hangup: null,
                    total: null,
                    outcomes: null,
                    recent_calls: [],
                },
                arrivals: { ...sample.arrivals, state: 'forbidden' },
            },
        };
    });
    page();
    await screen.findByText('You do not have access to recent calls.');
    expect(
        within(screen.getByRole('radiogroup', { name: 'Call outcomes period' })).getByRole('radio', {
            name: '24h',
        })
    ).toHaveAttribute('aria-checked', 'true');
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull();
    expect(screen.queryByText('No calls in the last 24 h · showing last 7 days')).toBeNull();
});
