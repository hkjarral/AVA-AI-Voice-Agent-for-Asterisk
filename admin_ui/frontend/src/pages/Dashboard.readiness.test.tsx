// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { useEffect } from 'react';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { LiveStatusComponent, LiveStatusState } from '../hooks/useLiveStatus';
import Dashboard from './Dashboard';

vi.mock('./home/Home', () => ({ default: () => <p>Overview fixture</p> }));
vi.mock('./DashboardTopology', () => ({ default: () => <p>Topology fixture</p> }));
const live = vi.hoisted(() => ({ state: null as LiveStatusState | null, starts: 0, stops: 0 }));
vi.mock('../hooks/useLiveStatus', () => ({
    useLiveStatus: () => {
        useEffect(() => {
            live.starts++;
            return () => { live.stops++; };
        }, []);
        return live.state!;
    },
}));

const checkedAt = '2026-11-27T12:00:00.000Z';
const required = ['ai_engine', 'asterisk', 'directories'] as const;
function component(overrides: Partial<LiveStatusComponent> = {}): LiveStatusComponent {
    return {
        state: 'ready', freshness: 'fresh', summary: 'Ready', source: 'test',
        updated_at: checkedAt, details: {}, metrics: {}, warnings: [], errors: [], ...overrides,
    };
}
function healthy(): LiveStatusState {
    return {
        snapshot: {
            version: 1, event_id: 1, generated_at: checkedAt,
            summary: { state: 'ready', component_count: 3 },
            components: Object.fromEntries(required.map(name => [name, component()])),
        },
        loading: false, connected: true, mode: 'stream', error: null, isStale: false,
    };
}
function mount() {
    return render(<MemoryRouter><Dashboard /></MemoryRouter>);
}
beforeEach(() => {
    vi.spyOn(Date, 'now').mockReturnValue(Date.parse(checkedAt) + 7000);
    live.state = healthy();
    live.starts = 0;
    live.stops = 0;
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

describe('Dashboard readiness header', () => {
    it('reports ready from all three fresh required checks and links directly to checks', () => {
        // Optional components and aggregate state do not determine call readiness.
        live.state!.snapshot!.summary.state = 'degraded';
        live.state!.snapshot!.components.local_ai_server = component({ state: 'error' });
        live.state!.snapshot!.components.asterisk.updated_at = '2026-11-27T11:59:57.000Z';
        mount();
        expect(screen.getByText('Ready to take calls')).toBeVisible();
        expect(screen.getByText('Sample checked 10s ago')).toBeVisible();
        expect(screen.getByRole('link', { name: 'View checks ↗' })).toHaveAttribute('href', '/asterisk');
    });

    it.each(required)('does not claim readiness when %s is missing', name => {
        delete live.state!.snapshot!.components[name];
        mount();
        expect(screen.getByText('Readiness not verified')).toBeVisible();
        expect(screen.getByText('Sample not checked')).toBeVisible();
        expect(screen.queryByText('Ready to take calls')).not.toBeInTheDocument();
    });

    it.each(required.flatMap(name => ['stale', 'expired'].map(freshness => ({ name, freshness }))))(
        'does not claim readiness when $name is $freshness', ({ name, freshness }) => {
            live.state!.snapshot!.components[name].freshness = freshness;
            mount();
            expect(screen.getByText('Readiness not verified')).toBeVisible();
            expect(screen.queryByText('Ready to take calls')).not.toBeInTheDocument();
        },
    );

    it('does not trust ready component values when the live observation is stale', () => {
        live.state!.isStale = true;
        mount();
        expect(screen.getByText('Readiness not verified')).toBeVisible();
        expect(screen.queryByText('Ready to take calls')).not.toBeInTheDocument();
    });

    it('shows an unverified initial observation without inventing a checked time', () => {
        live.state = { ...healthy(), snapshot: null, loading: true, isStale: true };
        mount();
        expect(screen.getByText('Readiness not verified')).toBeVisible();
        expect(screen.getByText('Sample not checked')).toBeVisible();
    });

    it.each(required.flatMap(name => ['degraded', 'error', 'unreachable', 'unknown'].map(state => ({ name, state }))))(
        'requires attention when fresh $name reports $state', ({ name, state }) => {
            live.state!.snapshot!.components[name].state = state;
            mount();
            expect(screen.getByText('System needs attention')).toBeVisible();
            expect(screen.queryByText('Ready to take calls')).not.toBeInTheDocument();
        },
    );

    it('keeps one live-status lifecycle and its readiness header through tab changes', async () => {
        const { unmount } = mount();
        for (const tab of ['Live Topology', 'Overview', 'Live Topology', 'Overview']) {
            fireEvent.click(screen.getByRole('link', { name: tab }));
            expect(await screen.findByText(tab === 'Overview' ? 'Overview fixture' : 'Topology fixture')).toBeVisible();
            expect(screen.getByRole('link', { name: tab })).toHaveAttribute('aria-current', 'page');
            expect(screen.getByText('Ready to take calls')).toBeVisible();
            expect(live.starts).toBe(1);
            expect(live.stops).toBe(0);
        }
        unmount();
        expect(live.stops).toBe(1);
    });
});
