import { Link } from 'react-router-dom';
import { Copy, Star, Trash2, ArrowUpRight } from 'lucide-react';
import type { Agent } from './AgentForm';
import { AgentAvatar } from './AgentAvatar';
import HelpTooltip from '../ui/HelpTooltip';
import {ExportAgentButton} from './AgentFileActions';
import { agentEngine, toolLabel } from './agentSummary';

export interface AgentStat {
    agent: string;
    calls: number;
    transfers: number;
    median_duration_s: number | null;
    median_latency_ms: number | null;
}
const duration = (seconds: number) => {
    const rounded = Math.round(seconds);
    return rounded < 60 ? `${rounded}s` : `${Math.floor(rounded / 60)}m ${rounded % 60}s`;
};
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
    const identity = (
        <div className="min-w-0 space-y-2">
            <div className="flex flex-wrap items-center gap-2">
                <Link to={href} className="break-words font-semibold hover:underline">
                    {agent.display_name}
                </Link>
                {agent.is_default === 1 && (
                    <span className="rounded-md bg-primary/10 px-2 py-1 text-xs text-primary">
                        Default
                    </span>
                )}
            </div>
            <span className="inline-flex rounded-full bg-secondary px-2 py-1 text-xs text-muted-foreground">
                {agent.is_active === 1 ? 'Enabled' : 'Disabled'}
            </span>
            {agent.role_label && (
                <p className="text-sm text-muted-foreground">{agent.role_label}</p>
            )}
            <p
                className={`break-words text-sm ${noEngine ? 'text-danger' : 'text-muted-foreground'}`}
            >
                {agentEngine(agent)}
            </p>
            {agent.extension && (
                <p className="text-xs text-muted-foreground">Extension {agent.extension}</p>
            )}
            {agent.voice && <p className="text-xs text-muted-foreground">Voice: {agent.voice}</p>}
            <p className="text-xs text-muted-foreground">
                {agent.is_operator_managed ? 'Managed in Admin UI' : 'Imported from YAML'}
            </p>
        </div>
    );
    const problem = issues.length > 0 && (
        <div className="text-sm text-danger">
            {issues.some(issue => issue.code === 'route_missing')
                ? 'No engine selected'
                : issues.map(issue => issue.detail).join(' · ')}{' '}
            · calls to this agent fail ·{' '}
            <Link to={href} className="underline">
                Fix in settings →
            </Link>
            <HelpTooltip content={issues.map(issue => issue.detail).join(' ')} />
        </div>
    );
    const toolChips = (
        <div>
            <Link
                to={`${href}?section=tools`}
                className="inline-flex min-h-11 flex-wrap items-center gap-1.5 text-xs"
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
                <ArrowUpRight className="h-3 w-3" />
            </Link>
            {!catalogAvailable && (
                <p className="text-xs text-muted-foreground">Global tool summary unavailable</p>
            )}
        </div>
    );
    const metrics = stats ? (
        <div className="space-y-1 text-xs text-muted-foreground">
            <div>
                <span className="font-medium text-foreground">{stats.calls}</span> calls{' '}
                <HelpTooltip content="Calls routed to this agent in the selected period." /> ·{' '}
                {stats.transfers} transfers{' '}
                <HelpTooltip content="Calls with a transferred outcome in the selected period." />
            </div>
            <div>
                {stats.median_duration_s == null ? '—' : duration(stats.median_duration_s)} median
                duration{' '}
                <HelpTooltip content="Median length of calls routed to this agent in the selected period." />
            </div>
            <div>
                {stats.median_latency_ms == null ? '—' : `${Math.round(stats.median_latency_ms)}ms`}{' '}
                median latency{' '}
                <HelpTooltip content="Median measured reply latency in the selected period. An em dash means no measured sample." />
            </div>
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
                className="inline-flex min-h-11 items-center rounded-lg border border-border px-4 text-sm font-medium hover:bg-accent"
            >
                Edit
            </Link>
            <details className="relative">
                <summary
                    aria-label={`More actions for ${agent.display_name}`}
                    className="flex h-11 cursor-pointer items-center rounded-lg border border-border px-3"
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
                        <AgentAvatar appearance={agent} size="small" />
                        {identity}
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
            className="flex min-w-0 flex-col gap-4 rounded-xl border border-border bg-card p-5 shadow-sm"
        >
            <div className="flex justify-between gap-4">
                {identity}
                <AgentAvatar appearance={agent} />
            </div>
            {problem}
            {toolChips}
            <div className="mt-auto border-t border-border pt-4">{metrics}</div>
            <div className="border-t border-border pt-3">{controls}</div>
        </article>
    );
}
