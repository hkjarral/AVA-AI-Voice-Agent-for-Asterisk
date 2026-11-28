import { ImportAgentModal } from '../components/agents/AgentFileActions';
import SavedAgentActions from '../components/agents/SavedAgentActions';
import { Button, Field, Select, TextArea, TextInput } from '@/components/ui';
import { useQuery } from '../lib/query';
import { Skeleton } from '../components/ui/Skeleton';
import { useState } from 'react';
import axios from 'axios';
import { toast } from 'sonner';
import { Link, useSearchParams } from 'react-router-dom';
import { PageHeader } from '../components/ui/PageHeader';
import { CardRow } from '../components/shell/CardRow';
import { TabStrip } from '../components/shell/TabStrip';
import HelpTooltip from '../components/ui/HelpTooltip';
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
    const [period, setPeriod] = useState('24h');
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
    const topAgents = [...(metrics.error ? [] : (metrics.data?.agents ?? []))]
        .filter(row => row.calls > 0)
        .sort((a, b) => b.calls - a.calls)
        .slice(0, 5);
    const metricText = (value: number | null | undefined, unit: string) =>
        value == null ? '—' : `${Math.round(value)}${unit}`;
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
                .get<{
                    agents: {
                        state: string;
                        issues: number | null;
                        issues_state?: string;
                        rows: {
                            slug: string;
                            enabled: boolean;
                            issues: { code: string; detail: string; href: string }[];
                        }[];
                    };
                }>('/api/home/overview?section=agents')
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
        await Promise.all([directory.refetch(), metrics.refetch()]);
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
                (statsMap[b.slug]?.calls ?? 0) - (statsMap[a.slug]?.calls ?? 0) ||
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
                eyebrow="Voice workspace"
                title="Agents"
                description={`${agents.length} agents · ${enabled} enabled · Default agent: ${defaultName} · ${attentionAvailable ? overview?.issues : '—'} need attention`}
                actions={
                    <div className="flex flex-wrap gap-2">
                        <Button variant="secondary" onClick={() => setImporting(true)}>
                            Import agent file
                        </Button>
                        <button
                            type="button"
                            onClick={loadAll}
                            aria-label="Refresh agents"
                            className="inline-flex h-11 w-11 items-center justify-center rounded-lg border border-border hover:bg-accent"
                        >
                            <RefreshCw className="h-4 w-4" />
                        </button>
                        {canDescribe && (
                            <Link
                                to="/agents/new/describe"
                                className="inline-flex min-h-11 items-center rounded-lg border border-border px-4 text-sm font-medium hover:bg-accent"
                            >
                                Describe an agent
                            </Link>
                        )}
                        <Link
                            to="/agents/new"
                            className="inline-flex min-h-11 items-center gap-2 rounded-lg bg-primary px-4 text-sm font-medium text-primary-foreground"
                        >
                            <Plus className="h-4 w-4" />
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
                    <CardRow
                        cards={[
                            {
                                id: 'agents',
                                label: 'Agents',
                                help: 'Issues are counted inside Enabled, not as an additional group.',
                                figures: [
                                    {
                                        value: enabled,
                                        caption: 'Enabled',
                                        help: 'Enabled agents, including those with blocking issues.',
                                    },
                                    {
                                        value: attentionAvailable ? overview?.issues : '—',
                                        caption: 'Issues',
                                        help: 'Enabled agents with an authoritative blocking configuration issue.',
                                    },
                                    {
                                        value: agents.length - enabled,
                                        caption: 'Disabled',
                                        help: 'Agents that are disabled.',
                                    },
                                    {
                                        value: agents.length,
                                        caption: 'Total',
                                        help: 'All configured agents.',
                                    },
                                ],
                                note: `Default agent: ${defaultName}`,
                            },
                            {
                                id: 'calls',
                                label: 'Calls by agent',
                                help: 'Calls routed to each agent in the selected period.',
                                figures: [],
                                content: (
                                    <div className="mt-3 space-y-3">
                                    <div className="flex items-center gap-1">
                                        <Select
                                            aria-label="Calls by agent period"
                                            className="min-w-0 flex-1 text-xs"
                                            value={period}
                                            onChange={event => setPeriod(event.target.value)}
                                        >
                                            <option value="24h">Last 24 hours · UTC</option>
                                            <option value="7d">7 days · UTC</option>
                                            <option value="30d">30 days · UTC</option>
                                            <option value="all">All</option>
                                        </Select>
                                        <HelpTooltip content="Time range for the calls and shares on this card." />
                                    </div>

                                        {topAgents.map(row => {
                                            const total = metrics.data?.totals.calls ?? 0;
                                            const share = total ? (row.calls / total) * 100 : 0;
                                            return (
                                                <div key={row.agent}>
                                                    <div className="flex items-center justify-between gap-2 text-xs">
                                                        <span>
                                                            {agents.find(
                                                                agent => agent.slug === row.agent
                                                            )?.display_name ?? row.agent}
                                                        </span>
                                                        <span>
                                                            {row.calls} calls{' '}
                                                            <HelpTooltip content="Calls routed to this agent in the selected period." />
                                                        </span>
                                                    </div>
                                                    <div className="mt-1 flex items-center gap-2">
                                                        <div className="h-2 flex-1 overflow-hidden rounded bg-secondary">
                                                            <div
                                                                className="h-full bg-primary"
                                                                style={{ width: `${share}%` }}
                                                            />
                                                        </div>
                                                        <span className="text-xs">
                                                            {share.toFixed(0)}%
                                                        </span>
                                                        <HelpTooltip content="This agent's share of all calls routed in the period." />
                                                    </div>
                                                </div>
                                            );
                                        })}
                                        {!topAgents.length && (
                                            <p className="text-sm text-muted-foreground">
                                                {metrics.loading
                                                    ? 'Loading call statistics…'
                                                    : metrics.error
                                                      ? 'Call statistics unavailable.'
                                                      : 'No calls in this period.'}
                                            </p>
                                        )}
                                    </div>
                                ),
                            },
                            {
                                id: 'quality',
                                label: 'Quality by agent',
                                help: 'Typical reply time and call length (medians) for the busiest agents in the selected period.',
                                figures: [],
                                content: (
                                    <div className="mt-3 space-y-3">
                                        {topAgents.map(row => (
                                            <div key={row.agent} className="text-xs">
                                                <p className="font-medium">
                                                    {agents.find(agent => agent.slug === row.agent)
                                                        ?.display_name ?? row.agent}
                                                </p>
                                                <div>
                                                    {metricText(row.median_duration_s, 's')} median
                                                    duration{' '}
                                                    <HelpTooltip content="Median call duration in the selected period." />
                                                </div>
                                                <div>
                                                    {metricText(row.median_latency_ms, 'ms')} median
                                                    latency{' '}
                                                    <HelpTooltip content="Median measured reply latency in the selected period. An em dash means no measured sample." />
                                                </div>
                                            </div>
                                        ))}
                                        {!topAgents.length && (
                                            <p className="text-sm text-muted-foreground">
                                                {metrics.loading
                                                    ? 'Loading quality statistics…'
                                                    : metrics.error
                                                      ? 'Quality statistics unavailable.'
                                                      : 'No quality data in this period.'}
                                            </p>
                                        )}
                                    </div>
                                ),
                            },
                            {
                                id: 'attention',
                                label: 'Needs attention',
                                help: 'Enabled agents that would fail a call right now, and why.',
                                figures: [
                                    {
                                        value: attentionAvailable ? overview?.issues : '—',
                                        caption: 'Agents',
                                        help: 'Enabled agents with a blocking issue in the overview projection.',
                                    },
                                ],
                                content: (
                                    <div className="mt-3 space-y-2 text-xs">
                                        {attentionAvailable ? (
                                            agents
                                                .filter(agent => issuesFor(agent.slug).length)
                                                .slice(0, 5)
                                                .map(agent => (
                                                    <p key={agent.slug}>
                                                        {agent.display_name}:{' '}
                                                        {issuesFor(agent.slug)
                                                            .map(issue => issue.detail)
                                                            .join(' · ')}
                                                    </p>
                                                ))
                                        ) : (
                                            <p>Agent attention checks are unavailable.</p>
                                        )}
                                        <button
                                            onClick={() => setStatus('attention')}
                                            className="min-h-11 text-brand-text underline"
                                        >
                                            Show these agents →
                                        </button>
                                    </div>
                                ),
                            },
                        ]}
                    />

                    <section aria-label="Manage agents" className="space-y-4">
                        <div role="group" aria-label="Agent filters and view" className="flex flex-wrap items-center gap-3 lg:flex-nowrap">
                            <div className="relative min-w-0 flex-1 basis-64 lg:basis-auto">
                                <Search className="pointer-events-none absolute left-3 top-3.5 h-4 w-4 text-muted-foreground" />
                                <TextInput
                                    aria-label="Search agents"
                                    value={query}
                                    onChange={event => setQuery(event.target.value)}
                                    placeholder="Search agents, voices or tools…"
                                    className="h-11 bg-card pl-10 pr-3 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                />
                            </div>
                            <HelpTooltip content="Search agent names, voices, engines and configured tools." />
                            <Select
                                aria-label="Filter by status"
                                value={status}
                                onChange={event => setStatus(event.target.value)}
                                className="h-11 bg-card focus-visible:ring-2 focus-visible:ring-ring lg:w-44 lg:shrink-0"
                            >
                                <option value="all">All statuses</option>
                                <option value="enabled">Enabled</option>
                                <option value="attention">Needs attention</option>
                                <option value="disabled">Disabled</option>
                            </Select>
                            <HelpTooltip content="Show all agents, enabled agents, agents needing attention or disabled agents." />
                            <Select
                                aria-label="Filter by engine"
                                value={engine}
                                onChange={event => setEngine(event.target.value)}
                                className="h-11 max-w-full bg-card focus-visible:ring-2 focus-visible:ring-ring lg:w-52 lg:shrink-0"
                            >
                                <option value="all">All engines</option>
                                {engines.map(value => (
                                    <option key={value}>{value}</option>
                                ))}
                            </Select>
                            <HelpTooltip content="Show agents that use this engine, or agents with no engine selected." />
                            <div
                                className="flex shrink-0 rounded-lg border border-border bg-card p-1"
                                role="group"
                                aria-label="Agent view"
                            >
                                <button
                                    aria-label="Cards view"
                                    aria-pressed={layout === 'cards'}
                                    onClick={() => changeLayout('cards')}
                                    className={`inline-flex h-11 w-11 items-center justify-center rounded-md focus-visible:ring-2 focus-visible:ring-ring ${layout === 'cards' ? 'bg-secondary text-foreground' : 'text-muted-foreground hover:bg-accent'}`}
                                >
                                    <LayoutGrid className="h-4 w-4" />
                                </button>
                                <button
                                    aria-label="List view"
                                    aria-pressed={layout === 'list'}
                                    onClick={() => changeLayout('list')}
                                    className={`inline-flex h-11 w-11 items-center justify-center rounded-md focus-visible:ring-2 focus-visible:ring-ring ${layout === 'list' ? 'bg-secondary text-foreground' : 'text-muted-foreground hover:bg-accent'}`}
                                >
                                    <List className="h-4 w-4" />
                                </button>
                            </div>
                            <HelpTooltip content="Switch between agent cards and a compact table." />
                            <p aria-live="polite" className="shrink-0 whitespace-nowrap text-sm text-muted-foreground">
                                {visibleAgents.length} of {agents.length} agents
                            </p>
                        </div>
                        {layout === 'cards' ? (
                            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-3">
                                {visibleAgents.map(agent => (
                                    <AgentOverview
                                        key={agent.slug}
                                        agent={agent}
                                        stats={statsMap[agent.slug]}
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
                                                stats={statsMap[agent.slug]}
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
                            Showing {visibleAgents.length} of {agents.length} · sorted by calls ·{' '}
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
