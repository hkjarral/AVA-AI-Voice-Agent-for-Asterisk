import { Link } from 'react-router-dom';
import { Copy, Star, Trash2 } from 'lucide-react';
import type { Agent } from './AgentForm';
import { AgentAvatar } from './AgentAvatar';
import { StatusBadge } from '../ui/StatusBadge';
import { Figure } from '../ui/SummaryCard';
import {ExportAgentButton} from './AgentFileActions';
import { agentEngine, toolLabel } from './agentSummary';

export interface AgentStat {
    agent: string;
    calls: number;
    transfers: number;
    median_duration_s: number | null;
    median_latency_ms: number | null;
}
const duration = (seconds: number | null) => {
    if (seconds == null) return '—';
    const rounded = Math.round(seconds);
    return `${Math.floor(rounded / 60)}m ${String(rounded % 60).padStart(2, '0')}s`;
};
const latency = (ms: number | null) => (ms == null ? '—' : `${(ms / 1000).toFixed(2)} s`);
type Issue = { code: string; detail: string; href: string };
export default function AgentOverview({
    agent,
    stats,
    tools,
    catalogAvailable,
    layout,
    onDefault,
    onCopy,
    onDelete,
    actions,
    issues = [],
}: {
    agent: Agent;
    stats?: AgentStat;
    tools: string[];
    catalogAvailable: boolean;
    layout: 'cards' | 'list';
    issues?: Issue[];
    actions?: React.ReactNode;
    onDefault: () => void;
    onCopy: () => void;
    onDelete: () => void;
}) {
    const href = `/agents/${encodeURIComponent(agent.slug)}/edit`;
    const noEngine = agentEngine(agent) === 'No engine selected';
    const iconButton =
        'inline-flex h-11 w-11 items-center justify-center rounded-lg text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring';
    const status = (
        <span className="flex flex-wrap items-center gap-2 text-xs">
            <StatusBadge tone={agent.is_active === 1 ? 'completed' : 'neutral'}>{agent.is_active === 1 ? 'Enabled' : 'Disabled'}</StatusBadge>
            <span className={`break-words ${noEngine ? 'text-brand-text' : 'text-muted-foreground'}`}>{agentEngine(agent)}</span>
        </span>
    );
    const details = [agent.role_label, agent.extension && `Extension ${agent.extension}`, agent.voice && `Voice: ${agent.voice}`].filter(Boolean).join(' · ');
    const identity = (
        <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2">
                <Link to={href} className="break-words font-semibold hover:underline">
                    {agent.display_name}
                </Link>
                {agent.is_default === 1 && <StatusBadge>Default</StatusBadge>}
            </div>
            {status}
            {details && <p className="text-xs text-muted-foreground">{details}</p>}
        </div>
    );
    const source = (
        <span className="text-xs text-muted-foreground">
            {agent.is_operator_managed ? 'Managed in Admin UI' : 'Imported from YAML'}
        </span>
    );
    const problem = issues.length > 0 && (
        <p className="text-xs text-brand-text">
            {issues.some(issue => issue.code === 'route_missing')
                ? 'No engine selected'
                : issues.map(issue => issue.detail).join(' · ')}{' '}
            · calls to this agent fail ·{' '}
            <Link to={href} className="font-medium underline">
                Fix in settings →
            </Link>
        </p>
    );
    const toolChips = (
        <div>
            <p className="mb-1 text-xs text-muted-foreground">Tools</p>
            <Link
                to={`${href}?section=tools`}
                className="inline-flex flex-wrap items-center gap-1.5 text-xs"
            >
                <span className="sr-only">Configured tools: </span>
                {tools.slice(0, 2).map(tool => (
                    <span
                        key={tool}
                        className="rounded-md border border-border bg-secondary/40 px-2 py-1"
                    >
                        {toolLabel(tool)}
                    </span>
                ))}
                {tools.length > 2 && (
                    <span className="rounded-md border border-border px-2 py-1">
                        +{tools.length - 2}
                    </span>
                )}
                {!tools.length && (
                    <span className="text-muted-foreground">
                        {catalogAvailable ? 'No tools configured' : 'Review tools'}
                    </span>
                )}
            </Link>
            {!catalogAvailable && (
                <p className="text-xs text-muted-foreground">Global tool summary unavailable</p>
            )}
        </div>
    );
    const figures = stats ? ([
        [stats.calls.toLocaleString(), 'Calls'],
        [stats.transfers.toLocaleString(), 'Transfers'],
        [duration(stats.median_duration_s), 'Median duration'],
        [latency(stats.median_latency_ms), 'Median latency'],
    ] as const) : null;
    const metrics = figures ? (
        <div aria-label={`${agent.display_name} call statistics`} className="grid grid-cols-4 gap-2">
            {figures.map(([value, caption]) => <Figure key={caption} size="sm" value={value} caption={caption} />)}
        </div>
    ) : (
        <span className="text-sm text-muted-foreground">Statistics unavailable</span>
    );
    const controls = (
        <div className="flex flex-wrap items-center gap-2">
            {actions}
            <Link
                to={href}
                aria-label={`Edit ${agent.display_name}`}
                className="inline-flex h-9 items-center rounded-lg border border-border px-3 text-sm font-medium hover:bg-accent"
            >
                Edit
            </Link>
            <details className="relative">
                <summary
                    aria-label={`More actions for ${agent.display_name}`}
                    className="flex h-9 cursor-pointer list-none items-center rounded-lg border border-border px-3"
                >
                    ⋯
                </summary>
                <div className="absolute right-0 z-10 min-w-48 rounded-lg border border-border bg-card p-2 shadow-lg">
                    <ExportAgentButton slug={agent.slug} displayName={agent.display_name}/>
                    {agent.is_active === 1 && agent.is_default !== 1 && (
                        <button
                            onClick={onDefault}
                            className={iconButton}
                            aria-label={`Make ${agent.display_name} default`}
                            title="Make default"
                        >
                            <Star className="h-4 w-4" />
                        </button>
                    )}
                    <button
                        onClick={onCopy}
                        className={iconButton}
                        aria-label={`Copy dialplan for ${agent.display_name}`}
                        title="Copy dialplan"
                    >
                        <Copy className="h-4 w-4" />
                    </button>
                    <button
                        onClick={onDelete}
                        className={`${iconButton} hover:text-destructive`}
                        aria-label={`Delete ${agent.display_name}`}
                        title="Delete agent"
                    >
                        <Trash2 className="h-4 w-4" />
                    </button>
                </div>
            </details>
        </div>
    );
    if (layout === 'list')
        return (
            <tr aria-label={agent.display_name} className="border-t border-border align-top">
                <td className="p-4">
                    <div className="flex gap-3">
                        <AgentAvatar appearance={agent} size="tiny" />
                        <div className="min-w-0 space-y-1.5">{identity}{source}</div>
                    </div>
                    {problem}
                </td>
                <td className="p-4">{toolChips}</td>
                <td className="p-4">{metrics}</td>
                <td className="p-4">{controls}</td>
            </tr>
        );
    return (
        <article
            aria-label={agent.display_name}
            className="flex min-w-0 flex-col gap-3 rounded-xl border border-border bg-card p-4"
        >
            <div className="flex items-start gap-3">
                <AgentAvatar appearance={agent} size="tiny" />
                {identity}
            </div>
            {problem}
            {toolChips}
            <div className="mt-auto border-t border-border pt-3">{metrics}</div>
            <div className="flex flex-wrap items-center justify-between gap-2 border-t border-border pt-3">
                {source}
                {controls}
            </div>
        </article>
    );
}
