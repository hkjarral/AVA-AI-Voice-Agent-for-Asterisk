import { useEffect, useState } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';
import { topologyPage } from '../../components/layout/nav';
import { Search } from 'lucide-react';
import { useAuth } from '../../auth/AuthContext';
import { openAskAva } from '../../components/assistant/AskAvaDrawer';
import { Button, Card, PageHeader, Skeleton, TextInput } from '../../components/ui';
import { focusRing } from '../../components/ui/fieldControl';
import { useQuery, useQueryStore } from '../../lib/query';
import { AlertsCard } from './AlertsCard';
import { AgentsHealthCard } from './AgentsHealthCard';
import { AttentionBanner } from './AttentionBanner';
import { ChecklistCard } from './ChecklistCard';
import WhatsNewCard from './WhatsNewCard';
import { MetricTiles } from './MetricTiles';
import { ViewerRecentCallsCard as RecentCallsCard } from './ViewerRecentCallsCard';
import { SystemSummaryCard } from './SystemSummaryCard';
import type { Alert, Agent, Activity, Checklist, Call, Health, Latency, Stats, EngineRecovery } from './types';

const HOME_STALE_MS = 15_000;

function useHomeQuery<T>(key: string, url: string, allowed: boolean, usable: (value: T) => boolean) {
    return useQuery<T>('home/' + key, async () => {
        const {data} = await axios.get<T>(url, {timeout: 10_000});
        if (!data || typeof data !== 'object' || !usable(data)) {
            throw new Error('Unexpected Home response');
        }
        return data;
    }, {
        staleMs: HOME_STALE_MS,
        enabled: allowed,
    });
}

export default function ViewerHome() {
    const { isAdmin, capabilities, user } = useAuth();
    const config = isAdmin || capabilities.includes('config.read');
    const calls = isAdmin || capabilities.includes('calls.read');
    const [question, setQuestion] = useState('');
    const [cursors, setCursors] = useState<string[]>(['']);
    const [job, setJob] = useState('');
    const [error, setError] = useState('');
    const cursor = cursors[cursors.length - 1];
    const store = useQueryStore();
    const alerts = useHomeQuery<{ alerts: Alert[]; attention: Alert | null }>(
        'alerts',
        '/api/alerts?limit=6',
        config, value => Array.isArray(value.alerts)
    );
    const checklist = useHomeQuery<Checklist>('checklist', '/api/home/checklist', config,
        value => Array.isArray(value.items) && typeof value.dismissed === 'boolean');
    const engineRecovery = useHomeQuery<{ item: EngineRecovery | null }>(
        'engine-recovery', '/api/home/engine-recovery', isAdmin,
        value => value.item === null || (
            ['recovery_configuration', 'unverified'].includes(value.item?.state) &&
            typeof value.item?.message === 'string' && typeof value.item?.guidance === 'string' &&
            (value.item.host_command === null || typeof value.item.host_command === 'string') &&
            (value.item.inspection_command == null || typeof value.item.inspection_command === 'string') &&
            (value.item.reason == null || typeof value.item.reason === 'string') &&
            (value.item.steps === undefined || (Array.isArray(value.item.steps) &&
                value.item.steps.length === 3 && value.item.steps.every((step: unknown) => typeof step === 'string' && step.length > 0)))
        ));
    const agents = useHomeQuery<{ agents: Agent[]; next_after: string | null }>(
        'agents/' + cursor,
        '/api/home/agents?limit=12' + (cursor ? '&after=' + encodeURIComponent(cursor) : ''),
        config && calls, value => Array.isArray(value.agents) && value.agents.every(agent => Array.isArray(agent?.outcomes))
    );
    const stats = useHomeQuery<Stats>('stats', '/api/v1/calls/stats?window_hours=24', calls,
        value => [value.total,value.completed,value.transferred,value.window_hours].every(Number.isFinite));
    const latency = useHomeQuery<Latency>('latency', '/api/calls/latency?hours=24', calls,
        value => Array.isArray(value.stacks) && Number.isFinite(value.window_hours));
    const recent = useHomeQuery<{ calls: Call[] }>('recent', '/api/v1/calls?limit=5', calls,
        value => Array.isArray(value.calls));
    const health = useHomeQuery<Health>('system', '/api/v1/health', config,
        value => typeof value.state === 'string' && Array.isArray(value.components) &&
            value.components.every(component => typeof component?.name === 'string' && typeof component.state === 'string'));
    const activity = useHomeQuery<Activity>('activity', '/api/home/activity', calls,
        value => value.buckets === null || Array.isArray(value.buckets));
    useEffect(() => {
        const timer = window.setInterval(() => {
            if (!document.hidden) store.refreshStale(['home'], HOME_STALE_MS);
        }, 60_000);
        const onVisible = () => {
            if (!document.hidden) store.refreshStale(['home'], HOME_STALE_MS);
        };
        document.addEventListener('visibilitychange', onVisible);
        return () => {
            window.clearInterval(timer);
            document.removeEventListener('visibilitychange', onVisible);
        };
    }, [store]);
    async function update(kind: 'alerts' | 'checklist' | 'chat' | 'whats-new' | 'agents-reviewed', url: string) {
        if (!isAdmin || job) return;
        setJob(kind);
        setError('');
        try {
            await axios.post(url);
            store.invalidate(
                kind === 'alerts' ? ['home/alerts', 'home/system'] : ['home/checklist']
            );
        } catch {
            setError(
                kind === 'alerts'
                    ? 'Could not acknowledge this alert.'
                    : kind === 'chat' ? 'Could not dismiss the chat card.'
                    : kind === 'agents-reviewed' ? 'Could not save the agent review acknowledgment. Try again.'
                    : kind === 'whats-new' ? 'Could not dismiss the 8.0 card. Try again.' : 'Could not dismiss the checklist.'
            );
        } finally {
            setJob('');
        }
    }
    const reads = [
        ...(isAdmin ? [engineRecovery] : []),
        ...(calls ? [stats, latency, recent, activity] : []),
        ...(config ? [alerts, checklist, health] : []),
        ...(calls && config ? [agents] : []),
    ];
    const failed = reads.filter(q => q.error);
    const loading = reads.some(q => q.loading && !q.data);
    const recoveryItem = engineRecovery.data?.item;
    const recoveryCommand = recoveryItem?.state === 'recovery_configuration'
        ? recoveryItem.host_command : recoveryItem?.inspection_command;
    return (
        <div className="mx-auto max-w-7xl space-y-4 p-4 sm:p-6">
            <PageHeader title="Dashboard" actions={config && (
                <div className="flex flex-wrap gap-2">
                {isAdmin && user?.is_recovery === false && capabilities.includes('config.read') &&
                    <Link className={`rounded-lg border px-3 py-1.5 text-sm font-medium hover:bg-accent ${focusRing}`} to="/ava-bot#phone-lines">Phone lines</Link>}
                <Link to={topologyPage.path} className={`rounded-lg border px-3 py-1.5 text-sm font-medium hover:bg-accent ${focusRing}`}>
                    Live System Topology
                </Link>
                </div>
            )}/>
            {calls && (
                <Card title="Ask AVA">
                    <form
                        className="flex items-center gap-2"
                        onSubmit={e => {
                            e.preventDefault();
                            if (question.trim())
                                openAskAva({ question: question.trim(), submit: true });
                        }}
                    >
                        <Search
                            className="hidden text-muted-foreground sm:block"
                            size={18}
                            aria-hidden="true"
                        />
                        <TextInput
                            aria-label="Ask AVA"
                            placeholder="Ask about your calls or system"
                            value={question}
                            maxLength={4000}
                            onChange={e => setQuestion(e.target.value)}
                        />
                        <Button type="submit" disabled={!question.trim()}>
                            Ask
                        </Button>
                    </form>
                    {isAdmin && capabilities.includes('config.approve') && <Link className="mt-3 inline-flex min-h-11 items-center text-sm text-primary underline" to="/agents/new/describe">Describe an agent</Link>}
                </Card>
            )}
            {isAdmin && !engineRecovery.loading && !engineRecovery.error && recoveryItem && (
                <Card title="Engine recovery needs attention">
                    <p>{recoveryItem.message}</p>
                    <p className="mt-2">{recoveryItem.guidance}</p>
                    {recoveryItem.reason && <p className="mt-2">{recoveryItem.reason}</p>}
                    {recoveryItem.steps ? (
                        <ol aria-label="Engine recovery steps" className="mt-3 list-decimal space-y-2 pl-5">
                            {recoveryItem.steps.map((step, index) => (
                                <li key={index}>
                                    {step}
                                    {index === 1 && recoveryCommand && (
                                        <pre className="mt-2 overflow-x-auto whitespace-pre-wrap break-all rounded bg-surface-2 p-3 text-sm">{recoveryCommand}</pre>
                                    )}
                                </li>
                            ))}
                        </ol>
                    ) : recoveryCommand && (
                        <pre className="mt-3 overflow-x-auto whitespace-pre-wrap break-all rounded bg-surface-2 p-3 text-sm">{recoveryCommand}</pre>
                    )}
                    <Link className="mt-2 inline-block text-brand-text underline" to="/docker">Review Docker Services</Link>
                </Card>
            )}
            {loading && <Skeleton lines={3} />}
            {failed.length > 0 && (
                <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-danger">
                    Some Dashboard data could not be refreshed.{' '}
                    <Button
                        variant="secondary"
                        size="sm"
                        onClick={() => failed.forEach(q => void q.refetch())}
                    >
                        Retry
                    </Button>
                </div>
            )}
            {error && (
                <p role="alert" className="text-sm text-danger">
                    {error}
                </p>
            )}
            {config && <AttentionBanner alert={alerts.data?.attention} canUndo={isAdmin}/>}
            {config && <WhatsNewCard value={checklist.data?.whats_new} access={{isAdmin, capabilities}}
                named={user?.is_recovery === false} busy={Boolean(job)}
                dismiss={() => void update('whats-new', '/api/home/checklist/dismiss?item=whats-new-8.0')}
                acknowledgeAgents={() => void update('agents-reviewed', '/api/home/checklist/dismiss?item=agents-reviewed-8.0')}/>}
            {isAdmin && checklist.data?.show_chat_card && (
                <Card title="Put AVA in your chat app" actions={<Button variant="ghost" size="sm" disabled={Boolean(job)}
                    onClick={() => void update('chat', '/api/home/checklist/dismiss?item=chat')}>Dismiss chat card</Button>}>
                    <p className="mb-2 text-sm">Link your account to ask about calls in your chat app.</p>
                    <Link to="/ava-bot" className="text-sm text-brand-text underline">Set up AVA Bot</Link>
                </Card>
            )}
            {(checklist.data || alerts.data) && config && (
                <div className="grid gap-4 lg:grid-cols-2 lg:[&>:only-child]:col-span-2">
                    {checklist.data && (
                        <ChecklistCard
                            value={checklist.data}
                            canEdit={isAdmin}
                            busy={Boolean(job)}
                            dismiss={() => void update('checklist', '/api/home/checklist/dismiss')}
                        />
                    )}
                    {alerts.data && (
                        <AlertsCard
                            rows={alerts.data.alerts}
                            canEdit={isAdmin}
                            busy={Boolean(job)}
                            acknowledge={id =>
                                void update(
                                    'alerts',
                                    '/api/alerts/' + encodeURIComponent(id) + '/acknowledge'
                                )
                            }
                        />
                    )}
                </div>
            )}
            {calls && (
                <MetricTiles stats={stats.data} latency={latency.data} activity={activity.data}
                    statsFailed={!!stats.error} latencyFailed={!!latency.error} activityFailed={!!activity.error} />
            )}
            <div className="grid gap-4 lg:grid-cols-2">
                {config && calls && agents.data && (
                    <AgentsHealthCard
                        agents={agents.data.agents}
                        previous={
                            cursors.length > 1
                                ? () => setCursors(prev => prev.slice(0, -1))
                                : undefined
                        }
                        next={
                            agents.data.next_after
                                ? () => setCursors(prev => [...prev, agents.data!.next_after!])
                                : undefined
                        }
                    />
                )}
                {calls && recent.data && <RecentCallsCard calls={recent.data.calls} />}
            </div>
            {config && (health.data || !!health.error) && (
                <SystemSummaryCard health={health.data} failed={!!health.error} isAdmin={isAdmin}
                    onRecovered={() => store.invalidate(['home/system'])}/>
            )}
        </div>
    );
}
