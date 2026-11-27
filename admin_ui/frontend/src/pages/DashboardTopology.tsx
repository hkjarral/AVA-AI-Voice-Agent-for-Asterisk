import axios from 'axios';
import {Link} from 'react-router-dom';
import {useAuth} from '../auth/AuthContext';
import {useQuery} from '../lib/query';
import {useDashboardHealth} from '../components/dashboard/DashboardHealth';
import DashboardCard from '../components/dashboard/DashboardCard';
import {SystemTopology} from '../components/SystemTopology';
import type {LiveStatusComponent, LiveStatusSnapshot} from '../hooks/useLiveStatus';
import {cloudProviders, type TopologyCatalog} from '../utils/topologyModel';
const emptyCatalog:TopologyCatalog={state:'unavailable',observed_at:'',providers:[],pipelines:[],agents:[]};
const pct=(value:unknown)=>typeof value==='number'&&Number.isFinite(value)?`${Math.round(value)}%`:'Unverified';
export function TopologyTechnicalCards({catalog,snapshot,isStale}:{catalog:TopologyCatalog;snapshot:LiveStatusSnapshot|null;isStale:boolean}) {
    const components=snapshot?.components??{};
    const state=(component?:LiveStatusComponent)=>{
        if (!component) return 'Unverified';
        const text=component.state==='ready'?'Ready':component.state==='degraded'?'Needs attention':['error','unreachable'].includes(component.state)?'Unavailable':'Unverified';
        return isStale||component.freshness!=='fresh'?`Last known: ${text.toLowerCase()}`:text;
    };
    const metrics=components.metrics?.metrics;
    const providers=cloudProviders(catalog);
    const observed=components.ai_engine?.details?.providers;
    const readiness=providers.map(p=>observed?.[p.name]?.ready);
    const ready=readiness.filter(value=>value===true).length, issues=readiness.filter(value=>value===false).length;
    const unknown=readiness.filter(value=>typeof value!=='boolean').length;
    const cloudFresh=!isStale&&components.ai_engine?.freshness==='fresh';
    const models=components.local_ai_server?.details?.models;
    const localFresh=!isStale&&components.local_ai_server?.freshness==='fresh';
    return <>
        <div className="grid gap-[13px] sm:grid-cols-2 xl:grid-cols-4">
            <DashboardCard title="Host resources" description="Admin namespace · AVA storage disk">
                <div className="space-y-3">{([['CPU',metrics?.cpu?.percent],['Memory',metrics?.memory?.percent],['Disk',metrics?.disk?.percent]] as const).map(([label,value])=><div key={label} className="flex items-center justify-between gap-2 text-xs"><span className="text-muted-foreground">{label}</span><strong className="tabular-nums">{pct(value)}</strong></div>)}</div>
                <p className="mt-auto pt-2 text-[11px] text-muted-foreground">{components.metrics?`${isStale||components.metrics.freshness!=='fresh'?'Last known · ':''}${components.metrics.age_seconds==null?'Sample age unavailable':`${Math.floor(components.metrics.age_seconds)}s since sample`}`:'Resource sample unavailable'}</p>
            </DashboardCard>
            <DashboardCard title="Connectivity" description="Independent observations">
                <div className="space-y-3">{([['Asterisk ARI','asterisk'],['AI Engine','ai_engine'],['Audio directories','directories']] as const).map(([label,key])=><div key={key} className="flex items-center justify-between gap-2 text-xs"><span className="text-muted-foreground">{label}</span><strong>{state(components[key])}</strong></div>)}</div>
                <Link className="mt-auto pt-2 text-xs underline" to="/health">Review connection checks</Link>
            </DashboardCard>
            <DashboardCard title="Cloud providers" description="Full-agent provider instances">
                <strong className="text-3xl font-semibold tabular-nums">{catalog.state!=='ready'||(!readiness.some(value=>typeof value==='boolean')&&providers.length>0)?'Unverified':`${ready} / ${providers.length}`}</strong>
                <p className="text-xs text-muted-foreground">{cloudFresh?'Observed ready / configured':'Last known ready / configured'}</p>
                <p className="mt-2 text-xs">{catalog.state==='ready'?`${issues} observed issues · ${unknown} unverified`:'Provider catalog unavailable'}</p>
                <Link className="mt-auto pt-2 text-xs underline" to="/providers">Review providers</Link>
            </DashboardCard>
            <DashboardCard title="Local runtime" description="Shared inference service">
                <strong className="text-xl font-semibold">{state(components.local_ai_server)}</strong>
                <div className="mt-2 space-y-1">{(['stt','llm','tts'] as const).map(role=><div key={role} className="flex justify-between gap-2 text-xs"><span className="text-muted-foreground">{role.toUpperCase()}</span><span>{!localFresh?'Last known: ':''}{models?.[role]?.loaded===true?'Loaded':models?.[role]?.loaded===false?'Not loaded':'Unverified'}</span></div>)}</div>
                <Link className="mt-auto pt-2 text-xs underline" to="/models">Review models and required roles</Link>
            </DashboardCard>
        </div>
    </>;
}
export default function DashboardTopology() {
    const {isAdmin,capabilities,user}=useAuth();
    const permitted=isAdmin||capabilities.includes('config.read');
    const canReadCalls=isAdmin||capabilities.includes('calls.read');
    const live=useDashboardHealth();
    const catalog=useQuery<TopologyCatalog>('home/topology',async()=>{
        const {data}=await axios.get<TopologyCatalog>('/api/home/topology',{timeout:10_000});
        if (!data||!Array.isArray(data.providers)||!Array.isArray(data.pipelines)||!Array.isArray(data.agents)||!['ready','unavailable'].includes(data.state)) throw new Error('Topology catalog unavailable');
        return data;
    },{enabled:permitted,staleMs:15_000});
    if (!permitted) return <p className="text-sm text-muted-foreground">Topology configuration is unavailable with your current permissions.</p>;
    return <div className="space-y-4">
        <TopologyTechnicalCards catalog={catalog.data??emptyCatalog} snapshot={live.snapshot} isStale={live.isStale}/>
        {catalog.loading&&!catalog.data&&<p className="text-sm text-muted-foreground">Loading configured topology…</p>}
        {!!catalog.error&&<p role="status" className="text-sm text-muted-foreground">Configured topology is unavailable. Last-known runtime routes remain visible.</p>}
        <SystemTopology catalog={catalog.data??emptyCatalog} snapshot={live.snapshot} isStale={live.isStale} canReadCalls={canReadCalls} storageKey={`ava.topology.visibility.v1:${window.location.origin}:${user?.username??'unknown'}`}/>
    </div>;
}
