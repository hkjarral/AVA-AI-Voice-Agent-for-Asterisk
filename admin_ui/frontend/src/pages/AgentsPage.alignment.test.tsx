// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AgentsPage from './AgentsPage';
import { ConfirmDialogProvider } from '../hooks/useConfirmDialog';
vi.mock('../lib/uiPreferences', () => ({ useUiPreferences: () => ({ preferences: {}, loading: false, error: '', saving: false, save: async () => true, retry: () => {} }) }));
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
    expect(document.querySelector('[data-readiness]')?.textContent).toBe('3 agents · 2 enabled·Default agent: Ready agent·1 need attention');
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

it('uses one period chip row for shares and medians and renders a real list table', async () => {
    view();
    const ready = await screen.findByRole('article', { name: 'Ready agent' });
    await within(ready).findByText('0.50 s');
    const chips = screen.getByRole('radiogroup', { name: 'Calls by agent period' });
    expect(within(chips).getAllByRole('radio').map(chip => chip.textContent)).toEqual(['24h', '7d', '30d', 'All']);
    expect(screen.queryByRole('combobox', { name: 'Calls by agent period' })).toBeNull();
    fireEvent.click(within(chips).getByRole('radio', { name: '7d' }));
    expect(axios.get).not.toHaveBeenCalledWith('/api/agents/distribution?period=7d');
    expect(await within(ready).findByText('0.75 s')).toBeVisible();
    expect(within(screen.getByRole('region', { name: 'Quality by agent' })).getByText('0.75 s')).toBeVisible();
    expect(axios.get).toHaveBeenCalledWith('/api/home/overview?section=agents&window=7d');
    fireEvent.click(screen.getByRole('button', { name: 'List view' }));
    expect(screen.getByRole('table', { name: 'Agents' })).toBeVisible();
    expect(screen.getByRole('row', { name: 'Ready agent' })).toBeVisible();
});

it('matches the mock cards: routed figure, accent share bars, aligned quality table, reason figures', async () => {
    view();
    const calls = await screen.findByRole('region', { name: 'Calls by agent' });
    expect(await within(calls).findByText('4')).toBeVisible();
    expect(within(calls).getByText('Routed')).toBeVisible();
    expect(within(calls).getByText('Share of calls')).toBeVisible();
    expect(within(calls).getByText('100%')).toBeVisible();
    expect(calls.querySelector('[data-share-fill]')).toHaveClass('bg-brand-text');
    const quality = screen.getByRole('table', { name: 'Quality by agent' });
    expect(within(quality).getAllByRole('columnheader').map(cell => cell.textContent)).toEqual(['Agent', 'Median latency', 'Median duration']);
    expect(within(quality).getByRole('row', { name: /Ready agent/ })).toHaveTextContent('0.50 s0m 25s');
    expect(screen.getByText('Same statistics as the Dashboard · top agents by calls')).toBeVisible();
    const agentsCard = screen.getByRole('region', { name: 'Agents' });
    expect(within(agentsCard).getByText('3 configured')).toBeVisible();
    expect(within(agentsCard).getByText('Issues are counted inside Enabled.', { exact: false })).toBeVisible();
    const attention = screen.getByRole('region', { name: 'Needs attention' });
    expect(within(attention).getByText('No engine selected')).toBeVisible();
    expect(within(attention).getByText('Enabled agents that cannot take a call right now.')).toBeVisible();
    const card = screen.getByRole('article', { name: 'Ready agent' });
    expect(within(card).getByText('Tools')).toBeVisible();
    expect(within(card).getByRole('img')).toHaveClass('h-8', 'w-8');
    for (const caption of ['Calls', 'Transfers', 'Median duration', 'Median latency']) expect(within(card).getByText(caption)).toBeVisible();
    expect(screen.queryByRole('button', { name: /help$/i })).toBeNull();
});

it('takes per-agent calls for the window from the Overview rows when present', async () => {
    const original = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async (url, options) => String(url).includes('section=agents&window=')
        ? { data: { agents: { state: 'ready', issues: 1, rows: [{ slug: 'ready', enabled: true, issues: [], calls: 2 }, { slug: 'broken', enabled: true, issues: [], calls: 6 }, { slug: 'off', enabled: false, issues: [], calls: 0 }] } } }
        : original(url, options));
    view();
    const calls = await screen.findByRole('region', { name: 'Calls by agent' });
    expect(await within(calls).findByText('8')).toBeVisible();
    expect(within(calls).getByText('75%')).toBeVisible();
    const articles = screen.getAllByRole('article').map(article => article.getAttribute('aria-label'));
    expect(articles).toEqual(['Broken agent', 'Ready agent', 'Disabled agent']);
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

it('keeps search, label-inside filters, view controls and count in one toolbar row',async()=>{
    view();await screen.findByRole('article',{name:'Ready agent'});
    const toolbar=screen.getByRole('group',{name:'Agent filters and view'});
    expect(toolbar).toHaveClass('flex','items-center');
    expect(toolbar).not.toHaveClass('flex-wrap');
    expect(screen.getByLabelText('Filter by status')).toHaveDisplayValue('Status · All');
    expect(screen.getByLabelText('Filter by engine')).toHaveDisplayValue('Engine · All');
    expect(toolbar).toContainElement(screen.getByLabelText('Search agents'));
    expect(toolbar).toContainElement(screen.getByRole('group',{name:'Agent view'}));
    expect(toolbar).toHaveTextContent('3 of 3 agents');
});

it('keeps block tooltip content out of paragraphs in agent summary cards and overview rows',async()=>{
    const {container}=view();
    await screen.findAllByText('0.50 s');
    expect(screen.getByRole('region',{name:'Quality by agent'}).querySelector('p div')).toBeNull();
    expect(container.querySelector('p div')).toBeNull();
});
