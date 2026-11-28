// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AgentsPage from './AgentsPage';
import { ConfirmDialogProvider } from '../hooks/useConfirmDialog';
vi.mock('axios');
const agents = [
    { slug: 'ready', display_name: 'Ready agent', provider: 'local', is_active: 1, is_default: 1 },
    { slug: 'broken', display_name: 'Broken agent', provider: '', is_active: 1 },
    { slug: 'off', display_name: 'Disabled agent', provider: 'local', is_active: 0 },
];
function metrics(period = '24h') {
    return {
        period,
        agents: [
            {
                agent: 'ready',
                calls: period === '24h' ? 4 : 7,
                transfers: 1,
                median_duration_s: 25,
                median_latency_ms: period === '24h' ? 500 : 750,
                measured_calls: 4,
                issues: 0,
            },
            {
                agent: 'broken',
                calls: 0,
                transfers: 0,
                median_duration_s: null,
                median_latency_ms: null,
                measured_calls: 0,
                issues: 1,
            },
        ],
        totals: { calls: period === '24h' ? 4 : 7 },
    };
}
beforeEach(() => {
    vi.resetAllMocks();
    localStorage.clear();
    vi.mocked(axios.get).mockImplementation(async url => ({
        data:
            url === '/api/agents'
                ? agents
                : url.includes('section=agents')
                  ? {
                        agents: {
                            state: 'ready',
                            enabled: 2,
                            disabled: 1,
                            total: 3,
                            issues: 1,
                            rows: [
                                { slug: 'ready', enabled: true, issues: [] },
                                {
                                    slug: 'broken',
                                    enabled: true,
                                    issues: [
                                        {
                                            code: 'route_missing',
                                            detail: 'Choose a provider or pipeline for this Agent.',
                                            href: '/agents',
                                        },
                                    ],
                                },
                                { slug: 'off', enabled: false, issues: [] },
                            ],
                        },
                    }
                  : url.includes('summary/by-agent')
                    ? metrics(
                          new URL(String(url), 'http://test').searchParams.get('period') ?? '24h'
                      )
                    : url.includes('stats-batch')
                      ? []
                      : url.includes('distribution')
                        ? []
                        : { tools: [] },
    }));
});
function view(path = '/agents') {
    return render(
        <ConfirmDialogProvider>
            <MemoryRouter initialEntries={[path]}>
                <AgentsPage />
            </MemoryRouter>
        </ConfirmDialogProvider>
    );
}
it('opens authoritative attention and counts issues within enabled', async () => {
    view('/agents?status=attention');
    const card = await screen.findByRole('article', { name: 'Broken agent' });
    expect(card).toBeVisible();
    expect(screen.queryByRole('article', { name: 'Ready agent' })).toBeNull();
    expect(screen.getByLabelText('Filter by status')).toHaveValue('attention');
    expect(
        screen.getByText('3 agents · 2 enabled · Default agent: Ready agent · 1 need attention')
    ).toBeVisible();
    expect(within(card).getByText(/calls to this agent fail/)).toBeVisible();
});
it('combines search and no-engine filters', async () => {
    view();
    await screen.findByRole('article', { name: 'Broken agent' });
    fireEvent.change(screen.getByLabelText('Filter by engine'), {
        target: { value: 'No engine selected' },
    });
    expect(screen.queryByRole('article', { name: 'Ready agent' })).toBeNull();
    fireEvent.change(screen.getByLabelText('Search agents'), { target: { value: 'nothing' } });
    expect(screen.queryByRole('article', { name: 'Broken agent' })).toBeNull();
});

it('uses one period for shares and medians and renders a real list table', async () => {
    view();
    await screen.findAllByText('500ms median latency');
    fireEvent.change(screen.getByLabelText('Calls by agent period'), { target: { value: '7d' } });
    expect(axios.get).not.toHaveBeenCalledWith('/api/agents/distribution?period=7d');
    expect(await screen.findAllByText('750ms median latency')).toHaveLength(2);
    fireEvent.click(screen.getByRole('button', { name: 'List view' }));
    expect(screen.getByRole('table', { name: 'Agents' })).toBeVisible();
    expect(screen.getByRole('row', { name: 'Ready agent' })).toBeVisible();
});

it('does not present unknown attention as healthy or show unverified rows', async () => {
    const original = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation((url, options) =>
        String(url).includes('section=agents')
            ? Promise.resolve({
                  data: {
                      agents: {
                          state: 'ready',
                          issues: null,
                          issues_state: 'unavailable',
                          rows: [],
                      },
                  },
              })
            : original(url, options)
    );
    view('/agents?status=attention');
    expect(await screen.findByText('Agent attention checks are unavailable.')).toBeVisible();
    expect(screen.queryByRole('article', { name: 'Ready agent' })).toBeNull();
    expect(screen.queryByText(/0 need attention/)).toBeNull();
});

it('keeps search, constrained filters, view controls and count in a single desktop toolbar row',async()=>{
    view();await screen.findByRole('article',{name:'Ready agent'});
    const toolbar=screen.getByRole('group',{name:'Agent filters and view'});
    expect(toolbar).toHaveClass('lg:flex-nowrap');
    expect(screen.getByLabelText('Filter by status')).toHaveClass('lg:w-44');
    expect(screen.getByLabelText('Filter by engine')).toHaveClass('lg:w-52');
    expect(toolbar).toContainElement(screen.getByLabelText('Search agents'));
    expect(toolbar).toContainElement(screen.getByRole('group',{name:'Agent view'}));
    expect(toolbar).toHaveTextContent('3 of 3 agents');
});

it('keeps block tooltip content out of paragraphs in agent summary cards and overview rows',async()=>{
    const {container}=view();
    await screen.findAllByText('500ms median latency');
    expect(screen.getByRole('region',{name:'Quality by agent'}).querySelector('p div')).toBeNull();
    expect(container.querySelector('p div')).toBeNull();
});
