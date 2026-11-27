import { useEffect, useState } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';
import { Search } from 'lucide-react';
import { useAuth } from '../../auth/AuthContext';
import { openAskAva } from '../../components/assistant/AskAvaDrawer';
import { Button, Card, Skeleton, TextInput } from '../../components/ui';
import { useQuery, useQueryStore } from '../../lib/query';
import { AlertsCard } from './AlertsCard';
import { AttentionBanner } from './AttentionBanner';
import { ChecklistCard } from './ChecklistCard';
import WhatsNewCard from './WhatsNewCard';
import { OverviewCards } from './OverviewCards';
import { useDashboardHealth } from '../../components/dashboard/DashboardHealth';
import { AvaBotSummary } from './AvaBotSummary';
import OnboardingBanner from '../../components/OnboardingBanner';
import { RecentCallsCard } from './RecentCallsCard';
import { SystemSummaryCard } from './SystemSummaryCard';
import { parseOverviewHistory, parseOverviewAgents, parseOverviewArrivals, type Alert, type Checklist, type Health, type EngineRecovery, type Overview, type OverviewHistory, type OverviewAgents } from './types';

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

export default function Home() {
    const { isAdmin, capabilities, user } = useAuth();
    const config = isAdmin || capabilities.includes('config.read');
    const calls = isAdmin || capabilities.includes('calls.read');
    const [question, setQuestion] = useState('');
    const [minutes, setMinutes] = useState<5 | 30>(5);
    const live = useDashboardHealth();
    const [job, setJob] = useState('');
    const [error, setError] = useState('');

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
    const overview = useQuery<OverviewHistory>('home/overview/history/5', async () => {
        const {data} = await axios.get('/api/home/overview?minutes=5&section=history', {timeout:10_000});
        const parsed = parseOverviewHistory(data);
        if (!parsed) throw new Error('Unexpected Dashboard history response');
        if (parsed.arrivals?.minutes !== 5) delete parsed.arrivals;
        return parsed;
    }, {enabled:config, staleMs:HOME_STALE_MS});
    const agentOverview = useQuery<OverviewAgents>('home/overview/agents', async () => {
        const {data} = await axios.get('/api/home/overview?section=agents', {timeout:10_000});
        const parsed = parseOverviewAgents(data);
        if (!parsed) throw new Error('Unexpected Dashboard agents response');
        return parsed;
    }, {enabled:config, staleMs:HOME_STALE_MS});
    const arrivals = useQuery<Overview['arrivals']>('home/arrivals/' + minutes, async () => {
        const {data} = await axios.get('/api/home/overview?minutes=' + minutes + '&section=history', {timeout:10_000});
        const parsed = parseOverviewArrivals(data);
        if (!parsed || parsed.minutes !== minutes) throw new Error('Unexpected Dashboard arrivals response');
        return parsed;
    }, {enabled:config && minutes !== 5, staleMs:HOME_STALE_MS});
    const arrivalData = minutes === 5 ? overview.data?.arrivals : arrivals.data;
    const arrivalLoading = minutes === 5 ? overview.loading && !overview.data : arrivals.loading && !arrivals.data;
    const arrivalFailed = minutes === 5 ? !!overview.error : !!arrivals.error;
    const health = useHomeQuery<Health>('system', '/api/v1/health', config,
        value => typeof value.state === 'string' && Array.isArray(value.components) &&
            value.components.every(component => typeof component?.name === 'string' && typeof component.state === 'string'));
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
        ...(config ? [overview, agentOverview] : []),
        ...(config && minutes !== 5 ? [arrivals] : []),
        ...(config ? [alerts, checklist, health] : []),

    ];
    const failed = reads.filter(q => q.error);
    const loading = reads.some(q => q.loading && !q.data);
    const session = live.snapshot?.components.sessions;
    const active = !live.isStale && session?.freshness === 'fresh' && session.details?.count_scope === 'ordinary_agent_calls' && session.state === 'ready' && Number.isInteger(session.details?.active_calls) && session.details.active_calls >= 0 ? session.details.active_calls as number : null;
    const recoveryItem = engineRecovery.data?.item;
    const recoveryCommand = recoveryItem?.state === 'recovery_configuration'
        ? recoveryItem.host_command : recoveryItem?.inspection_command;
    return (
        <div className="space-y-4">
            {config && <OverviewCards data={{history:overview.error ? undefined : overview.data?.history, agents:agentOverview.error ? undefined : agentOverview.data?.agents}} loading={overview.loading && !overview.data} agentsLoading={agentOverview.loading && !agentOverview.data} activeLoading={live.loading && !live.snapshot} activeCalls={active}
                observedAt={session?.updated_at} minutes={minutes} setMinutes={setMinutes}
                arrivalData={arrivalFailed ? null : arrivalData ?? null} arrivalsLoading={arrivalLoading}/>}

            <OnboardingBanner />
            {isAdmin && user?.is_recovery === false && capabilities.includes('config.read') && <Link className="inline-flex min-h-11 items-center text-sm text-brand-text underline" to="/ava-bot#phone-lines">Phone lines</Link>}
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
            {!agentOverview.error && agentOverview.data?.agents.state === 'ready' && agentOverview.data.agents.rows.some(agent => agent.enabled && agent.issues.length > 0) && <section aria-label="Agent routing attention" className="rounded-xl border border-warning/40 bg-warning/5 p-4 text-sm">
                <h2 className="font-semibold">Agents need attention</h2>
                <ul className="mt-2 space-y-2">{agentOverview.data.agents.rows.filter(agent => agent.enabled && agent.issues.length > 0).slice(0,3).map(agent => <li key={agent.slug}><strong>{agent.name}</strong><ul className="mt-1 space-y-1">{agent.issues.map((issue, index) => <li key={`${issue.code}-${index}`}>{issue.detail} <Link className="text-brand-text underline" to={issue.href}>Review settings</Link></li>)}</ul></li>)}</ul>
                <Link className="mt-2 inline-flex min-h-11 items-center text-brand-text underline" to="/agents">Review all agents</Link>
            </section>}
            <div className="grid items-start gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
                <div className="min-w-0">{calls && <RecentCallsCard calls={overview.data?.history.state === 'ready' ? overview.data.history.recent_calls : []}
                    loading={overview.loading && !overview.data} forbidden={overview.data?.history.state === 'forbidden'}
                    unavailable={!!overview.error || overview.data?.history.state === 'unavailable'} canContent={isAdmin || capabilities.includes('calls.content')}/>}</div>
                <AvaBotSummary />
            </div>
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
            {config && (health.data || !!health.error) && (
                <SystemSummaryCard health={health.data} failed={!!health.error} isAdmin={isAdmin}
                    onRecovered={() => store.invalidate(['home/system'])} noticesOnly/>
            )}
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
        </div>
    );
}
