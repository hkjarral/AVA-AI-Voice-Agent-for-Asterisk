import DashboardCard from '../../components/dashboard/DashboardCard';
import type { Overview } from './types';
const value = (n: number | null | undefined) => n == null ? 'Unavailable' : n.toLocaleString();
const duration = (n: number | null | undefined) => n == null ? 'No samples yet' : `${Math.floor(Math.round(n) / 60)}m ${Math.round(n) % 60}s`;
export function OverviewCards({ data, activeCalls, observedAt, minutes, setMinutes, loading = false, activeLoading = false }: {
    loading?: boolean; activeLoading?: boolean; data?: Overview; activeCalls: number | null; observedAt?: string; minutes: 5 | 30; setMinutes: (n: 5 | 30) => void;
}) {
    const label = loading ? 'Loading…' : 'Unavailable';
    const metric = (n: number | null | undefined) => n == null ? label : value(n);
    const history = data?.history.state === 'ready' ? data.history : undefined;
    const agents = data?.agents.state === 'ready' ? data.agents : undefined;
    const buckets = data?.arrivals.state === 'ready' ? data.arrivals.buckets : undefined;
    const max = Math.max(1, ...(buckets?.map(b => b.calls) ?? []));
    const outcomes = [['Completed','completed'],['Transferred','transferred'],['Abandoned','abandoned'],['No response','no_response'],['Failed','failed'],['Unknown','unknown']] as const;
    return <div className="grid gap-[13px] sm:grid-cols-2 xl:grid-cols-4">
        <DashboardCard title="Calls" action={<div className="flex rounded-md border p-0.5" aria-label="Arrival chart window">{([5,30] as const).map(n => <button key={n} type="button" aria-pressed={minutes === n} onClick={()=>setMinutes(n)} className={`rounded px-2 py-1 text-xs focus-visible:outline focus-visible:outline-brand-text ${minutes===n?'bg-accent font-semibold':''}`}>{n}m</button>)}</div>}>
            <div className="flex items-baseline gap-2"><strong className="text-3xl font-semibold tabular-nums">{activeCalls == null && activeLoading ? 'Loading…' : value(activeCalls)}</strong><span className="text-xs text-muted-foreground">active calls</span></div>
            <p className="mt-1 text-[11px] text-muted-foreground">{activeCalls == null ? 'Live session observation unavailable' : observedAt ? `Observed ${new Date(observedAt).toLocaleTimeString()}` : 'Current session observation'}</p>
            <div className="mt-auto pt-2"><div className="flex h-9 items-end gap-1" role="img" aria-label={buckets ? `Call starts per minute: ${buckets.map(b=>b.calls).join(', ')}` : 'Call starts unavailable'}>{buckets?.map(b=><span key={b.since} className="min-w-0 flex-1 rounded-t-sm bg-brand-text/65" style={{height:`${b.calls===0?0:Math.max(8,b.calls/max*100)}%`}}/>)}</div><p className="mt-1 text-[11px] text-muted-foreground">Call starts per minute</p></div>
        </DashboardCard>
        <DashboardCard title="Call outcomes" description="Last 24 hours · UTC">
            <div className="grid grid-cols-3 gap-x-3 gap-y-2">{outcomes.map(([label,key])=><div key={key}><p className="text-[11px] text-muted-foreground">{label}</p><strong className="text-lg tabular-nums">{metric(history?.outcomes?.[key])}</strong></div>)}</div>
            <p className="mt-auto pt-2 text-xs text-muted-foreground">Total <strong className="text-foreground">{metric(history?.total)}</strong> recorded calls</p>
        </DashboardCard>
        <DashboardCard title="Conversation quality" description="Last 24 hours · UTC">
            <strong className="text-2xl font-semibold">{history ? history.latency.median_ms == null ? 'Not measured for this agent type' : `${(history.latency.median_ms/1000).toFixed(2)} s` : label}</strong>
            <p className="text-xs text-muted-foreground">Median observed response latency</p>
            <p className="mt-1 text-[11px] text-muted-foreground">{history ? `${history.latency.sample_calls} pipeline calls · ${history.latency.sample_turns} turns` : 'Pipeline measurements unavailable'}</p>
            <p className="text-[11px] text-muted-foreground">{history?.latency.definition || 'Processing start to first audio · pipeline calls only'}</p>
            <div className="mt-auto flex justify-between gap-2 pt-2 text-xs"><span>Average duration <strong>{history ? duration(history.duration.average_seconds) : label}</strong></span><span className="text-muted-foreground">{history ? `${history.duration.sample_calls} duration samples` : ''}</span></div>
        </DashboardCard>
        <DashboardCard title="Agents" description="Configured roster">
            <div className="grid grid-cols-2 gap-3">{([['Enabled',agents?.enabled],['Issues',agents?.issues],['Disabled',agents?.disabled],['Total',agents?.total]] as const).map(([label,n])=><div key={label}><p className="text-xs text-muted-foreground">{label}</p><strong className="text-2xl tabular-nums">{metric(n)}</strong></div>)}</div>
            <p className="mt-auto pt-2 text-[11px] text-muted-foreground">Issues are a subset of enabled agents.</p>
        </DashboardCard>
    </div>;
}
