import { useEffect, useState } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { Button, Card, Skeleton } from '../../components/ui';
import { useQuery, useQueryStore } from '../../lib/query';
import {OverviewAttentionBanner} from './OverviewAttentionBanner';
import { ChecklistCard } from './ChecklistCard';
import { OverviewCards } from './OverviewCards';
import {useUiPreferences, type CallsWindow, type DashboardPeriod} from '../../lib/uiPreferences';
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

function usePeriodHistory(period:DashboardPeriod, allowed:boolean) {
    return useQuery<OverviewHistory>('home/overview/history/' + period, async () => {
        const {data} = await axios.get(`/api/home/overview?window=${period}&calls_window=24h&section=history`, {timeout:10_000});
        const parsed = parseOverviewHistory(data);
        const expectedHours = {'24h':24,'7d':168,'30d':720,all:null}[period];
        if (!parsed || parsed.window.hours !== expectedHours) throw new Error('Unexpected Dashboard history response');
        return parsed;
    }, {enabled:allowed, staleMs:HOME_STALE_MS});
}

export default function Home() {
    const { isAdmin, capabilities, user, token } = useAuth();
    const config = isAdmin || capabilities.includes('config.read');
    const calls = isAdmin || capabilities.includes('calls.read');
    const preferences = useUiPreferences();
    const account = `${user?.username ?? ''}\0${token ?? ''}`;
    const [chosen,setChosen] = useState<{account:string;calls_window?:CallsWindow;outcomes_period?:DashboardPeriod;quality_period?:DashboardPeriod}>({account});
    const local = chosen.account === account ? chosen : undefined;
    const callsWindow = local?.calls_window ?? preferences.preferences.dashboard?.calls_window ?? '24h';
    function select(key:'calls_window',value:CallsWindow):void;
    function select(key:'outcomes_period'|'quality_period',value:DashboardPeriod):void;
    function select(key:'calls_window'|'outcomes_period'|'quality_period',value:CallsWindow|DashboardPeriod) {
        setChosen(previous=>({...(previous.account===account?previous:{account}),[key]:value}));
        void preferences.save({dashboard:{[key]:value}});
    }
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
    const overview = usePeriodHistory('24h',config);
    const initialFallback = !overview.error && !preferences.loading && !preferences.error && overview.data?.period_counts?.['24h'] === 0
        ? (['7d','30d','all'] as const).find(period=>(overview.data?.period_counts?.[period] ?? 0)>0) ?? '24h' : '24h';
    const [automatic,setAutomatic] = useState<{account:string;period:DashboardPeriod}|null>(null);
    const fallback = automatic?.account === account ? automatic.period : initialFallback;
    useEffect(()=>{
        if (!preferences.loading && !preferences.error && !overview.error && overview.data?.period_counts) {
            setAutomatic(previous=>previous?.account === account ? previous : {account,period:initialFallback});
        }
    },[account,initialFallback,overview.data?.period_counts,overview.error,preferences.error,preferences.loading]);
    const outcomesChoice = local?.outcomes_period ?? preferences.preferences.dashboard?.outcomes_period;
    const qualityChoice = local?.quality_period ?? preferences.preferences.dashboard?.quality_period;
    const outcomesPeriod = outcomesChoice ?? fallback;
    const qualityPeriod = qualityChoice ?? fallback;
    const outcomesRead = usePeriodHistory(outcomesPeriod, config && outcomesPeriod !== '24h');
    const qualityRead = usePeriodHistory(qualityPeriod, config && qualityPeriod !== '24h');
    const outcomeSummary = outcomesPeriod === '24h' ? overview : outcomesRead;
    const qualitySummary = qualityPeriod === '24h' ? overview : qualityRead;
    const agentOverview = useQuery<OverviewAgents>('home/overview/agents', async () => {
        const {data} = await axios.get('/api/home/overview?section=agents', {timeout:10_000});
        const parsed = parseOverviewAgents(data);
        if (!parsed) throw new Error('Unexpected Dashboard agents response');
        return parsed;
    }, {enabled:config, staleMs:HOME_STALE_MS});
    const arrivals = useQuery<Overview['arrivals']>('home/arrivals/' + callsWindow, async () => {
        const {data} = await axios.get(`/api/home/overview?window=24h&calls_window=${callsWindow}&section=history`, {timeout:10_000});
        const parsed = parseOverviewArrivals(data);
        const expectedMinutes = {'30m':30,'1h':60,'3h':180,'6h':360,'12h':720,'24h':1440}[callsWindow];
        if (!parsed || parsed.minutes !== expectedMinutes) throw new Error('Unexpected Dashboard arrivals response');
        return parsed;
    }, {enabled:config && callsWindow !== '24h', staleMs:HOME_STALE_MS});
    const arrivalRead = callsWindow === '24h' ? overview : arrivals;
    const arrivalData = callsWindow === '24h' ? overview.data?.arrivals : arrivals.data;
    const arrivalLoading = arrivalRead.loading && !arrivalRead.data;
    const arrivalFailed = !!arrivalRead.error;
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
    async function update(_kind: 'checklist', url: string) {
        if (!isAdmin || job) return;
        setJob('checklist');
        setError('');
        try {
            await axios.post(url);
            store.invalidate(
                ['home/checklist']
            );
        } catch {
            setError('Could not dismiss the checklist.');
        } finally {
            setJob('');
        }
    }
    const reads = [
        ...(isAdmin ? [engineRecovery] : []),
        ...(config ? [overview, agentOverview] : []),
        ...(config && callsWindow !== '24h' ? [arrivals] : []),
        ...(config && outcomesPeriod !== '24h' ? [outcomesRead] : []),
        ...(config && qualityPeriod !== '24h' ? [qualityRead] : []),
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
            {config && <OverviewCards canDescribe={isAdmin && capabilities.includes('config.approve')}
                data={{history:outcomeSummary.error ? undefined : outcomeSummary.data?.history, agents:agentOverview.error ? undefined : agentOverview.data?.agents}}
                qualityHistory={qualitySummary.error ? null : qualitySummary.data?.history ?? null}
                loading={outcomeSummary.loading && !outcomeSummary.data} qualityLoading={qualitySummary.loading && !qualitySummary.data}
                agentsLoading={agentOverview.loading && !agentOverview.data} activeLoading={live.loading && !live.snapshot} activeCalls={active}
                observedAt={session?.updated_at} outcomesWindow={outcomeSummary.error ? undefined : outcomeSummary.data?.window} callsWindow={callsWindow} setCallsWindow={value=>select('calls_window',value)}
                outcomesPeriod={outcomesPeriod} setOutcomesPeriod={value=>select('outcomes_period',value)}
                qualityPeriod={qualityPeriod} setQualityPeriod={value=>select('quality_period',value)}
                outcomesFallback={!outcomesChoice && fallback!=='24h'} qualityFallback={!qualityChoice && fallback!=='24h'}
                arrivalData={arrivalFailed ? null : arrivalData ?? null} arrivalsLoading={arrivalLoading}/>}
            {config && preferences.error && <div role="alert" className="flex flex-wrap items-center gap-2 text-sm text-danger">{preferences.error}<Button variant="secondary" size="sm" onClick={preferences.retry}>Retry preferences</Button></div>}

            <OnboardingBanner />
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
            {config && <OverviewAttentionBanner alerts={alerts.data?.alerts} calls={overview.error ? [] : overview.data?.history.attention_calls} total={overview.error ? 0 : overview.data?.history.attention_total} window={overview.data?.window}/>}
            <div className="grid items-stretch gap-4 xl:grid-cols-[minmax(0,1fr)_320px]">
                <div className="flex min-w-0 flex-col">{calls && <RecentCallsCard calls={overview.data?.history.state === 'ready' ? overview.data.history.recent_calls : []}
                    loading={overview.loading && !overview.data} forbidden={overview.data?.history.state === 'forbidden'}
                    unavailable={!!overview.error || overview.data?.history.state === 'unavailable'} total={overview.data?.history.total} observedAt={overview.data?.observed_at} canContent={isAdmin || capabilities.includes('calls.content')}/>}</div>
                <AvaBotSummary />
            </div>
            {checklist.data && config && <ChecklistCard value={checklist.data} canEdit={isAdmin} busy={Boolean(job)}
                dismiss={() => void update('checklist', '/api/home/checklist/dismiss')}/>}
            {config && (health.data || !!health.error) && (
                <SystemSummaryCard health={health.data} failed={!!health.error} isAdmin={isAdmin}
                    onRecovered={() => store.invalidate(['home/system'])} noticesOnly/>
            )}
        </div>
    );
}
