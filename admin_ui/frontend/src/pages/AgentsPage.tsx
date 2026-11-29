import { ImportAgentModal } from '../components/agents/AgentFileActions';
import SavedAgentActions from '../components/agents/SavedAgentActions';
import { Button, Field, Select, TextArea, TextInput } from '@/components/ui';
import { PeriodChips, useStoredPeriod, type Period } from '../components/ui/PeriodChips';
import { ShareBar } from '../components/ui/ShareBar';
import { Figure, SummaryCard } from '../components/ui/SummaryCard';
import { useQuery } from '../lib/query';
import { Skeleton } from '../components/ui/Skeleton';
import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Link, useSearchParams } from 'react-router-dom';
import { PageHeader } from '../components/ui/PageHeader';
import { TabStrip } from '../components/shell/TabStrip';
import AgentDefaults from './AgentDefaults';
import { useConfirmDialog } from '../hooks/useConfirmDialog';
import { Plus, Users, AlertCircle, Search, LayoutGrid, List, RefreshCw } from 'lucide-react';
import { Modal } from '../components/ui/Modal';
import AgentOverview from '../components/agents/AgentOverview';
import { agentEngine, configuredTools } from '../components/agents/agentSummary';
import type { ToolDef } from '../components/agents/agentToolConfig';
import type { Agent } from '../components/agents/AgentForm';
import { copyTextToClipboard } from '../utils/clipboard';

// ── Types ────────────────────────────────────────────────────────────────────

interface AgentMetric {
    agent: string;
    calls: number;
    transfers: number;
    median_duration_s: number | null;
    median_latency_ms: number | null;
    measured_calls: number;
    issues: number;
}
interface AgentMetrics {
    period: string;
    agents: AgentMetric[];
    totals: { calls: number };
}

interface OverviewAgents {
    state: string;
    issues: number | null;
    issues_state?: string;
    rows: {
        slug: string;
        enabled: boolean;
        issues: { code: string; detail: string; href: string }[];
        /** Calls for the requested window (O5); null without calls.read, absent on older builds. */
        calls?: number | null;
    }[];
}

const AGENTS_PERIOD_KEY = 'agents';
const periodTitle = (period: Period) =>
    period === 'all' ? 'All time' : period === '24h' ? 'Last 24 hours' : period === '7d' ? 'Last 7 days' : 'Last 30 days';
const seconds = (ms: number | null | undefined) => (ms == null ? '—' : `${(ms / 1000).toFixed(2)} s`);
const clockDuration = (value: number | null | undefined) => {
    if (value == null) return '—';
    const rounded = Math.round(value);
    return `${Math.floor(rounded / 60)}m ${String(rounded % 60).padStart(2, '0')}s`;
};
// Short labels for the reason codes the overview projection supplies (src: services/dashboard.py `_issues`).
const ISSUE_LABELS: Record<string, string> = {
    route_missing: 'No engine selected',
    route_invalid: 'Route unreadable',
    credential_missing: 'Missing credential',
    provider_missing: 'Provider missing',
    component_missing: 'Provider missing',
    provider_disabled: 'Provider disabled',
    component_disabled: 'Provider disabled',
    provider_invalid: 'Provider invalid',
    pipeline_missing: 'Pipeline missing',
    pipeline_disabled: 'Pipeline disabled',
};

interface MigrationStatus {
    drift: boolean;
    last_default_promotion?: string | null;
}

const AgentsPage = ({ canDescribe = false }: { canDescribe?: boolean }) => {
    const { confirm } = useConfirmDialog();
    const [importing, setImporting] = useState(false);
    const [creatingStarters, setCreatingStarters] = useState(false);
    const [query, setQuery] = useState('');
    const [params, setParams] = useSearchParams();
    const status = ['enabled', 'attention', 'disabled'].includes(params.get('status') || '')
        ? params.get('status')!
        : 'all';
    const setStatus = (value: string) => {
        const next = new URLSearchParams(params);
        if (value === 'all') next.delete('status');
        else next.set('status', value);
        setParams(next);
    };
    const defaults = params.get('tab') === 'defaults';
    const [engine, setEngine] = useState('all');
    const storedPeriod = useStoredPeriod(AGENTS_PERIOD_KEY);
    const [chosenPeriod, setPeriod] = useState<Period | null>(null);
    const period: Period = chosenPeriod ?? storedPeriod.period ?? '24h';
    const metrics = useQuery<AgentMetrics>(
        'agents/metrics/' + period,
        async () => {
            const { data } = await axios.get('/api/calls/summary/by-agent?period=' + period);
            if (
                data?.period !== period ||
                !Array.isArray(data.agents) ||
                !data.totals ||
                typeof data.totals.calls !== 'number' ||
                !data.agents.every(
                    (row: AgentMetric) =>
                        typeof row.agent === 'string' &&
                        typeof row.calls === 'number' &&
                        typeof row.transfers === 'number' &&
                        (row.median_duration_s === null ||
                            typeof row.median_duration_s === 'number') &&
                        (row.median_latency_ms === null ||
                            typeof row.median_latency_ms === 'number')
                )
            )
                throw new Error('Agent call statistics are unavailable.');
            return data;
        },
        { enabled: !defaults }
    );
    const statsMap: Record<string, AgentMetric> = Object.fromEntries(
        (metrics.error ? [] : (metrics.data?.agents ?? [])).map(row => [row.agent, row])
    );
    // Per-agent calls for the chosen window come from the Overview agent rows (O5); fall back to the
    // call-summary count when the field is absent (older backend) or null (no calls.read).
    const windowCalls = useQuery<Record<string, number> | null>(
        'agents/window-calls/' + period,
        async () => {
            const { data } = await axios.get<{ agents?: OverviewAgents }>('/api/home/overview?section=agents&window=' + period);
            const rows = data?.agents?.rows;
            if (!Array.isArray(rows) || !rows.some(row => typeof row.calls === 'number')) return null;
            return Object.fromEntries(rows.map(row => [row.slug, typeof row.calls === 'number' ? row.calls : 0]));
        },
        { enabled: !defaults }
    );
    const callsMap = windowCalls.error ? null : (windowCalls.data ?? null);
    const callsFor = (slug: string) => callsMap ? (callsMap[slug] ?? 0) : (statsMap[slug]?.calls ?? 0);
    const routed = callsMap ? Object.values(callsMap).reduce((sum, n) => sum + n, 0) : (metrics.error ? null : (metrics.data?.totals.calls ?? null));
    const ranked = (callsMap ? Object.keys(callsMap) : Object.keys(statsMap))
        .map(slug => ({ slug, calls: callsFor(slug) }))
        .filter(row => row.calls > 0)
        .sort((a, b) => b.calls - a.calls);
    const topAgents = ranked.slice(0, 3);
    const statsFor = (slug: string): AgentMetric | undefined => {
        const row = statsMap[slug];
        if (!row && !callsMap) return undefined;
        const empty: AgentMetric = { agent: slug, calls: 0, transfers: 0, median_duration_s: null, median_latency_ms: null, measured_calls: 0, issues: 0 };
        return { ...(row ?? empty), calls: callsFor(slug) };
    };
    const [layout, setLayout] = useState<'cards' | 'list'>(() => {
        try {
            return localStorage.getItem('agents-layout') === 'list' ? 'list' : 'cards';
        } catch {
            return 'cards';
        }
    });
    const changeLayout = (value: 'cards' | 'list') => {
        setLayout(value);
        try {
            localStorage.setItem('agents-layout', value);
        } catch {
            /* Optional preference. */
        }
    };
    const [manualDialplan, setManualDialplan] = useState<{ slug: string; dialplan: string } | null>(
        null
    );

    const directory = useQuery('agents/directory', async () => {
        const [agentsRes, migRes, overviewRes, catalogRes] = await Promise.all([
            axios.get<Agent[]>('/api/agents'),
            axios.get<MigrationStatus>('/api/agents-migration/status').catch(() => null),
            axios
                .get<{ agents: OverviewAgents }>('/api/home/overview?section=agents')
                .catch(() => null),
            axios.get<{ tools: ToolDef[] }>('/api/tools/catalog').catch(() => null),
        ]);

        if (migRes) {
            if (migRes.data.last_default_promotion) {
                toast.info(
                    `Default agent was auto-promoted: ${migRes.data.last_default_promotion}`
                );
            }
        }

        return {
            agents: Array.isArray(agentsRes.data) ? agentsRes.data : [],
            catalog: Array.isArray(catalogRes?.data?.tools) ? catalogRes.data.tools : [],
            catalogAvailable: !!catalogRes,
            overview: overviewRes?.data?.agents ?? null,
        };
    });
    const {
        agents = [],
        catalog = [],
        catalogAvailable = false,
        overview = null,
    } = directory.data ?? {};
    const error = directory.error
        ? axios.isAxiosError(directory.error) && directory.error.response?.status === 401
            ? 'Not authenticated. Please refresh and log in again.'
            : 'Failed to load agents. Check backend logs and try again.'
        : null;
    const loadAll = async () => {
        await Promise.all([directory.refetch(), metrics.refetch(), windowCalls.refetch()]);
    };

    const handleCopyDialplan = async (slug: string) => {
        try {
            const res = await axios.get<{ dialplan: string }>(`/api/agents/${slug}/dialplan`);
            const dialplan = res.data?.dialplan;
            if (typeof dialplan !== 'string' || dialplan.length === 0) {
                toast.error('Dialplan snippet was empty');
                return;
            }

            const copied = await copyTextToClipboard(dialplan);
            if (copied) {
                toast.success('Dialplan snippet copied to clipboard');
            } else {
                setManualDialplan({ slug, dialplan });
                toast.error('Clipboard unavailable. Copy the snippet manually.');
            }
        } catch {
            toast.error('Failed to load dialplan snippet');
        }
    };

    const handleMakeDefault = async (slug: string) => {
        try {
            await axios.post(`/api/agents/${slug}/default`);
            toast.success('Default agent updated');
            loadAll();
        } catch (e: unknown) {
            const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            toast.error(detail ?? 'Failed to set default');
        }
    };

    const handleDelete = async (agent: Agent) => {
        const confirmed = await confirm({
            title: 'Delete Agent?',
            description: `Are you sure you want to delete "${agent.display_name}"? This cannot be undone.`,
            confirmText: 'Delete',
            variant: 'destructive',
        });
        if (!confirmed) return;
        try {
            await axios.delete(`/api/agents/${agent.slug}`);
            toast.success('Agent deleted');
            loadAll();
        } catch (e: unknown) {
            const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            toast.error(detail ?? 'Failed to delete agent');
        }
    };

    const handleCreateStarters = async () => {
        setCreatingStarters(true);
        try {
            const response = await axios.post('/api/agents/starter-set', {});
            const created = response.data?.created || [];
            if (created.length) toast.success('Receptionist, Sales, and Support created');
            else toast.info('Agents are already configured');
            await loadAll();
        } catch (e: unknown) {
            const detail = (e as { response?: { data?: { detail?: string } } })?.response?.data?.detail;
            toast.error(detail ?? 'Failed to create starter agents');
        } finally {
            setCreatingStarters(false);
        }
    };

    const engines = [...new Set([...agents.map(agentEngine), 'No engine selected'])].sort();
    const attentionAvailable =
        !directory.error &&
        overview?.state === 'ready' &&
        overview.issues_state !== 'unavailable' &&
        typeof overview.issues === 'number';
    const issuesFor = (slug: string) =>
        attentionAvailable
            ? (overview?.rows?.find(row => row.slug === slug && row.enabled)?.issues ?? [])
            : [];
    const enabled = agents.filter(agent => agent.is_active === 1).length;
    const defaultName = agents.find(agent => agent.is_default === 1)?.display_name ?? 'None';
    const visibleAgents = agents
        .filter(agent => {
            const text = [
                agent.display_name,
                agent.slug,
                agent.role_label,
                agent.extension,
                agent.voice,
                agentEngine(agent),
                ...configuredTools(agent, catalog),
            ]
                .join(' ')
                .toLowerCase();
            return (
                text.includes(query.trim().toLowerCase()) &&
                (status === 'all' ||
                    (status === 'attention'
                        ? agent.is_active === 1 && issuesFor(agent.slug).length > 0
                        : status === 'enabled'
                          ? agent.is_active === 1
                          : agent.is_active === 0)) &&
                (engine === 'all' || agentEngine(agent) === engine)
            );
        })
        .sort(
            (a, b) =>
                callsFor(b.slug) - callsFor(a.slug) ||
                a.display_name.localeCompare(b.display_name)
        );

    if (directory.loading) return <Skeleton label="Loading agents…" />;

    return (
        <div className="mx-auto max-w-screen-2xl space-y-6 pb-6">
            {importing && (
                <ImportAgentModal
                    onClose={() => setImporting(false)}
                    onImported={() => void loadAll()}
                />
            )}
            {/* Error banner */}
            {error && (
                <div className="bg-red-500/15 border border-red-500/30 text-red-700 dark:text-red-400 p-4 rounded-md flex items-center justify-between">
                    <div className="flex items-center gap-2">
                        <AlertCircle className="w-5 h-5" />
                        {error}
                    </div>
                    <button
                        onClick={loadAll}
                        className="flex items-center text-xs px-3 py-1.5 rounded transition-colors bg-red-500 text-white hover:bg-red-600 font-medium"
                    >
                        Reload
                    </button>
                </div>
            )}

            <PageHeader
                title="Agents"
                readiness={{
                    label: `${agents.length} ${agents.length === 1 ? 'agent' : 'agents'} · ${enabled} enabled`,
                    ready: attentionAvailable ? overview?.issues === 0 : undefined,
                    facts: [`Default agent: ${defaultName}`, `${attentionAvailable ? overview?.issues : '—'} need attention`],
                }}
                actions={
                    <div className="flex flex-wrap gap-2">
                        <Button variant="secondary" onClick={() => setImporting(true)}>
                            Import agent file
                        </Button>
                        {canDescribe && (
                            <Link
                                to="/agents/new/describe"
                                className="inline-flex items-center rounded-lg border border-border bg-surface-1 px-3 py-2 text-sm font-medium hover:bg-surface-2"
                            >
                                Describe an agent
                            </Link>
                        )}
                        <button
                            type="button"
                            onClick={loadAll}
                            aria-label="Refresh agents"
                            title="Refresh agents"
                            className="inline-flex h-9 w-9 items-center justify-center rounded-lg border border-border hover:bg-accent"
                        >
                            <RefreshCw aria-hidden="true" className="h-4 w-4" />
                        </button>
                        <Link
                            to="/agents/new"
                            className="inline-flex items-center gap-2 rounded-lg bg-primary px-3 py-2 text-sm font-medium text-primary-foreground"
                        >
                            <Plus aria-hidden="true" className="h-4 w-4" />
                            New agent
                        </Link>
                    </div>
                }
            />
            <TabStrip
                tabs={[
                    { id: 'agents', label: 'Agents' },
                    { id: 'defaults', label: 'Defaults' },
                ]}
            />
            {defaults ? (
                <AgentDefaults agents={agents} />
            ) : (
                <>
                    {metrics.error != null && (
                        <p role="status" className="text-sm text-muted-foreground">
                            Agent call statistics are unavailable.{' '}
                            <button
                                onClick={() => void metrics.refetch()}
                                className="text-brand-text underline"
                            >
                                Retry statistics
                            </button>
                        </p>
                    )}
                    <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
                        <SummaryCard title="Agents" meta={`${agents.length.toLocaleString()} configured`}
                            footnote={<>Default agent <span className="font-medium text-foreground">{defaultName}</span> takes calls without a specific target.<br />Issues are counted inside Enabled.</>}>
                            <div className="mt-3 grid grid-cols-4 gap-2">
                                <Figure value={enabled} caption="Enabled" />
                                <Figure value={<span className={attentionAvailable && (overview?.issues ?? 0) > 0 ? 'text-brand-text' : undefined}>{attentionAvailable ? overview?.issues : '—'}</span>} caption="Issues" />
                                <Figure value={<span className="text-muted-foreground">{agents.length - enabled}</span>} caption="Disabled" />
                                <Figure value={agents.length} caption="Total" />
                            </div>
                        </SummaryCard>
                        <SummaryCard title="Calls by agent" meta={periodTitle(period)}>
                            <Figure className="mt-3" inline size="lg" value={routed == null ? '—' : routed.toLocaleString()} caption="Routed" />
                            <div className="mt-2 flex items-center justify-between gap-2">
                                <span className="text-xs text-muted-foreground">Share of calls</span>
                                <PeriodChips label="Calls by agent period" storageKey={AGENTS_PERIOD_KEY} value={period} onChange={setPeriod} />
                            </div>
                            <div className="mt-3 grid gap-2">
                                {topAgents.map(row => (
                                    <ShareBar key={row.slug} value={row.calls} max={routed ?? 0}
                                        label={agents.find(agent => agent.slug === row.slug)?.display_name ?? row.slug}
                                        valueLabel={`${routed ? Math.round((row.calls / routed) * 100) : 0}%`} />
                                ))}
                                {!topAgents.length && (
                                    <p className="text-xs text-muted-foreground">
                                        {metrics.loading || windowCalls.loading
                                            ? 'Loading call statistics…'
                                            : metrics.error && !callsMap
                                              ? 'Call statistics unavailable.'
                                              : 'No calls in this period.'}
                                    </p>
                                )}
                            </div>
                        </SummaryCard>
                        <SummaryCard title="Quality by agent" meta={periodTitle(period)} footnote="Same statistics as the Dashboard · top agents by calls">
                            {topAgents.length ? (
                                <table className="mt-3 w-full text-xs tabular-nums">
                                    <caption className="sr-only">Quality by agent</caption>
                                    <thead>
                                        <tr className="text-muted-foreground">
                                            <th scope="col" className="pb-1 text-left font-normal"><span className="sr-only">Agent</span></th>
                                            <th scope="col" className="pb-1 text-right font-normal">Median latency</th>
                                            <th scope="col" className="pb-1 pl-3 text-right font-normal">Median duration</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {topAgents.map(row => (
                                            <tr key={row.slug}>
                                                <th scope="row" className="truncate py-1 text-left font-normal">{agents.find(agent => agent.slug === row.slug)?.display_name ?? row.slug}</th>
                                                <td className="py-1 text-right font-medium">{seconds(statsMap[row.slug]?.median_latency_ms)}</td>
                                                <td className="py-1 pl-3 text-right font-medium">{clockDuration(statsMap[row.slug]?.median_duration_s)}</td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            ) : (
                                <p className="mt-3 text-xs text-muted-foreground">
                                    {metrics.loading
                                        ? 'Loading quality statistics…'
                                        : metrics.error
                                          ? 'Quality statistics unavailable.'
                                          : 'No quality data in this period.'}
                                </p>
                            )}
                        </SummaryCard>
                        <SummaryCard title="Needs attention" meta="Now">
                            {attentionAvailable ? (() => {
                                const counts = new Map<string, number>();
                                for (const agent of agents) {
                                    const labels = new Set(issuesFor(agent.slug).map(issue => ISSUE_LABELS[issue.code] ?? issue.detail));
                                    for (const label of labels) counts.set(label, (counts.get(label) ?? 0) + 1);
                                }
                                const reasons = [...counts].sort((a, b) => b[1] - a[1]);
                                const issues = overview?.issues ?? 0;
                                return <>
                                    <Figure className="mt-3" inline size="lg" value={<span className={issues > 0 ? 'text-brand-text' : undefined}>{issues}</span>} caption={issues === 1 ? 'Agent' : 'Agents'} />
                                    {reasons.length > 0 && <div className="mt-3 grid grid-cols-3 gap-2">
                                        {reasons.slice(0, 3).map(([label, count]) => <Figure key={label} size="sm" value={count} caption={label} />)}
                                    </div>}
                                    {reasons.slice(3).map(([label, count]) => <p key={label} className="mt-1 text-xs text-muted-foreground tabular-nums">{count} · {label}</p>)}
                                </>;
                            })() : <p className="mt-3 text-xs text-muted-foreground">Agent attention checks are unavailable.</p>}
                            <p className="mt-auto pt-3 text-xs text-muted-foreground">Enabled agents that cannot take a call right now.</p>
                            <button type="button" onClick={() => setStatus('attention')} className="mt-1 self-start text-left text-xs text-brand-text hover:underline">
                                Show these agents →
                            </button>
                        </SummaryCard>
                    </div>

                    <section aria-label="Manage agents" className="space-y-4">
                        <div role="group" aria-label="Agent filters and view" className="flex min-w-0 items-center gap-2 rounded-xl border bg-card p-3">
                            <div className="relative min-w-0 flex-1">
                                <Search aria-hidden="true" className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
                                <TextInput
                                    aria-label="Search agents"
                                    value={query}
                                    onChange={event => setQuery(event.target.value)}
                                    placeholder="Search agents, voices or tools…"
                                    className="h-9 py-1.5 pl-9"
                                />
                            </div>
                            <Select
                                aria-label="Filter by status"
                                value={status}
                                onChange={event => setStatus(event.target.value)}
                                className="h-9 w-auto py-1.5"
                            >
                                <option value="all">Status · All</option>
                                <option value="enabled">Enabled</option>
                                <option value="attention">Needs attention</option>
                                <option value="disabled">Disabled</option>
                            </Select>
                            <Select
                                aria-label="Filter by engine"
                                value={engine}
                                onChange={event => setEngine(event.target.value)}
                                className="h-9 w-auto max-w-56 py-1.5"
                            >
                                <option value="all">Engine · All</option>
                                {engines.map(value => (
                                    <option key={value}>{value}</option>
                                ))}
                            </Select>
                            <div className="flex shrink-0 rounded-lg border border-border p-0.5" role="group" aria-label="Agent view">
                                <button
                                    type="button"
                                    aria-label="Cards view"
                                    aria-pressed={layout === 'cards'}
                                    onClick={() => changeLayout('cards')}
                                    className={`inline-flex h-8 items-center gap-1.5 rounded-md px-2 text-xs ${layout === 'cards' ? 'bg-secondary text-foreground' : 'text-muted-foreground hover:bg-accent'}`}
                                >
                                    <LayoutGrid aria-hidden="true" className="h-3.5 w-3.5" />Cards
                                </button>
                                <button
                                    type="button"
                                    aria-label="List view"
                                    aria-pressed={layout === 'list'}
                                    onClick={() => changeLayout('list')}
                                    className={`inline-flex h-8 items-center gap-1.5 rounded-md px-2 text-xs ${layout === 'list' ? 'bg-secondary text-foreground' : 'text-muted-foreground hover:bg-accent'}`}
                                >
                                    <List aria-hidden="true" className="h-3.5 w-3.5" />List
                                </button>
                            </div>
                            <p aria-live="polite" className="shrink-0 whitespace-nowrap text-xs text-muted-foreground tabular-nums">
                                {visibleAgents.length} of {agents.length} agents
                            </p>
                        </div>
                        {layout === 'cards' ? (
                            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
                                {visibleAgents.map(agent => (
                                    <AgentOverview
                                        key={agent.slug}
                                        agent={agent}
                                        stats={statsFor(agent.slug)}
                                        tools={configuredTools(agent, catalog)}
                                        issues={issuesFor(agent.slug)}
                                        catalogAvailable={catalogAvailable}
                                        layout={layout}
                                        actions={<SavedAgentActions agent={agent} showExport={false} />}
                                        onDefault={() => handleMakeDefault(agent.slug)}
                                        onCopy={() => handleCopyDialplan(agent.slug)}
                                        onDelete={() => handleDelete(agent)}
                                    />
                                ))}
                            </div>
                        ) : (
                            <div className="overflow-x-auto rounded-xl border border-border bg-card">
                                <table className="w-full text-left">
                                    <caption className="sr-only">Agents</caption>
                                    <thead className="text-xs text-muted-foreground">
                                        <tr>
                                            <th scope="col" className="p-4">
                                                Agent
                                            </th>
                                            <th scope="col" className="p-4">
                                                Tools
                                            </th>
                                            <th scope="col" className="p-4">
                                                Call statistics
                                            </th>
                                            <th scope="col" className="p-4">
                                                Actions
                                            </th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {visibleAgents.map(agent => (
                                            <AgentOverview
                                                key={agent.slug}
                                                agent={agent}
                                                stats={statsFor(agent.slug)}
                                                tools={configuredTools(agent, catalog)}
                                                issues={issuesFor(agent.slug)}
                                                catalogAvailable={catalogAvailable}
                                                layout={layout}
                                                actions={<SavedAgentActions agent={agent} showExport={false} />}
                                                onDefault={() => handleMakeDefault(agent.slug)}
                                                onCopy={() => handleCopyDialplan(agent.slug)}
                                                onDelete={() => handleDelete(agent)}
                                            />
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        )}
                        {!error && agents.length === 0 && (
                            <div className="rounded-xl border border-dashed border-border p-8 text-center">
                                <Users className="mx-auto mb-3 h-10 w-10 text-muted-foreground" />
                                <h2 className="font-semibold">Create your first agent</h2>
                                <p className="mt-2 text-sm text-muted-foreground">
                                    Start with Receptionist, Sales and Support, or create an agent
                                    of your own.
                                </p>
                                <div className="mt-4 flex flex-wrap justify-center gap-2">
                                    <button
                                        onClick={handleCreateStarters}
                                        disabled={creatingStarters}
                                        className="min-h-11 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground disabled:opacity-50"
                                    >
                                        {creatingStarters ? 'Creating…' : 'Create starter agents'}
                                    </button>
                                    <Link
                                        to="/agents/new"
                                        className="inline-flex min-h-11 items-center rounded-lg border border-border px-4 text-sm font-medium hover:bg-accent"
                                    >
                                        Create one agent
                                    </Link>
                                </div>
                            </div>
                        )}
                        {agents.length > 0 && !visibleAgents.length && (
                            <div className="rounded-xl border border-dashed border-border p-8 text-center">
                                <h2 className="font-semibold">No matching agents</h2>
                                <p className="mt-2 text-sm text-muted-foreground">
                                    Try another name, voice, tool or filter.
                                </p>
                                <button
                                    onClick={() => {
                                        setQuery('');
                                        setStatus('all');
                                        setEngine('all');
                                    }}
                                    className="mt-3 min-h-11 rounded-lg border border-border px-4 text-sm hover:bg-accent"
                                >
                                    Clear filters
                                </button>
                            </div>
                        )}
                    </section>

                    <footer className="flex flex-wrap justify-between gap-3 text-sm text-muted-foreground">
                        <span>
                            Showing {visibleAgents.length} of {agents.length} agents · sorted by calls ·{' '}
                            <button
                                onClick={() => {
                                    setQuery('');
                                    setStatus('all');
                                    setEngine('all');
                                }}
                                className="text-brand-text underline"
                            >
                                Show all
                            </button>
                        </span>
                        <Link to="/agents/migration" className="text-brand-text underline">
                            Legacy YAML definitions? Import report →
                        </Link>
                    </footer>
                </>
            )}

            <Modal
                isOpen={manualDialplan !== null}
                onClose={() => setManualDialplan(null)}
                title="Copy Dialplan Manually"
                size="lg"
                footer={
                    <button
                        type="button"
                        onClick={() => setManualDialplan(null)}
                        className="px-4 py-2 rounded-md border border-border bg-card hover:bg-accent text-sm font-medium transition-colors"
                    >
                        Close
                    </button>
                }
            >
                <div className="space-y-3">
                    <p className="text-sm text-muted-foreground">
                        Clipboard access is unavailable in this browser context. Select the snippet
                        below and copy it manually.
                    </p>
                    <Field
                        help="Copy this dialplan snippet into your Asterisk dialplan."
                        label={<>Dialplan for {manualDialplan?.slug}</>}
                        htmlFor="manual-dialplan-snippet"
                    >
                        <TextArea
                            id="manual-dialplan-snippet"
                            readOnly
                            value={manualDialplan?.dialplan ?? ''}
                            onFocus={event => event.currentTarget.select()}
                            className="min-h-64 border-border p-3 font-mono leading-6 text-foreground focus:outline-none focus:ring-ring"
                        />
                    </Field>
                </div>
            </Modal>
        </div>
    );
};

export default AgentsPage;
