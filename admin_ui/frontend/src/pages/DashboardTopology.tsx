import axios from 'axios';
import {Link} from 'react-router-dom';
import {useAuth} from '../auth/AuthContext';
import {useQuery} from '../lib/query';
import {useDashboardHealth} from '../components/dashboard/DashboardHealth';
import {Button} from '../components/ui';
import {useSystemRecovery} from '../hooks/useSystemRecovery';
import {buildDockerAccessHints} from '../utils/apiErrors';
import {localRuntimeHealth,MODEL_NAMES} from '../utils/topologyPresentation';
import {CardRow} from '../components/shell/CardRow';
import HelpTooltip from '../components/ui/HelpTooltip';
import {TopologyAlerts} from './home/TopologyAlerts';
import {SystemTopology} from '../components/SystemTopology';
import type {LiveStatusComponent, LiveStatusSnapshot} from '../hooks/useLiveStatus';
import {cloudProviders, type TopologyCatalog} from '../utils/topologyModel';
const emptyCatalog:TopologyCatalog={state:'unavailable',observed_at:'',providers:[],pipelines:[],agents:[]};
const pct=(value:unknown)=>typeof value==='number'&&Number.isFinite(value)?`${Math.round(value)}%`:'Not checked';
type Recovery=ReturnType<typeof useSystemRecovery>;
export function TopologyTechnicalCards({catalog,snapshot,isStale,isAdmin=false,recovery,readError}:{catalog:TopologyCatalog;snapshot:LiveStatusSnapshot|null;isStale:boolean;isAdmin?:boolean;recovery?:Recovery;readError?:string|null}) {
    const components=snapshot?.components??{};
    const state=(component?:LiveStatusComponent)=>{
        if (!component) return 'Not checked';
        const text=component.state==='ready'?'Ready':component.state==='degraded'?'Needs attention':['error','unreachable'].includes(component.state)?'Unavailable':'Not checked';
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
    const sessionDetails=components.sessions?.details;
    const runtimeCalls=Array.isArray(sessionDetails?.topology_sessions)?sessionDetails.topology_sessions:[];
    const counts=Array.isArray(sessionDetails?.topology_agent_counts)?sessionDetails.topology_agent_counts:[];
    const observedCount=counts.reduce((sum:number,row:{count:number})=>sum+row.count,0);
    const localHealth=localRuntimeHealth(catalog,runtimeCalls,components.local_ai_server,Math.max(0,observedCount-runtimeCalls.length));
    const fault=(key:string)=>['error','unreachable'].includes(components[key]?.state??'')||(key==='asterisk'&&(components.ai_engine?.details?.ari_connected===false||components.asterisk?.details?.live?.ari_reachable===false));
    return <>
        <CardRow cards={[
            {id:'Host resources',label:'Host resources',help:'AVA service readings · storage disk',subLabel:'AVA service readings · storage disk',figures:[],content:<>
                <div className="space-y-3">{([['CPU',metrics?.cpu?.percent],['Memory',metrics?.memory?.percent],['Disk',metrics?.disk?.percent]] as const).map(([label,value])=><div key={label} className="flex items-center justify-between gap-2 text-xs"><span className="text-muted-foreground">{label}</span><strong className="tabular-nums">{pct(value)} <HelpTooltip ariaLabel={`${label} help`} content={`${label} usage from the most recent host resource sample; stale samples are labelled last known.`}/></strong></div>)}</div>
                <p className="mt-auto pt-2 text-[11px] text-muted-foreground">{components.metrics?`${isStale||components.metrics.freshness!=='fresh'?'Last known · ':''}${components.metrics.age_seconds==null?'Last check time unavailable':`${Math.floor(components.metrics.age_seconds)}s since last check`}`:'Resource readings unavailable'}</p>
            </>},
            {id:'Connectivity',label:'Connectivity',help:'Connection status',subLabel:'Connection status',figures:[],content:<>
                <div className="space-y-3">{([['Asterisk ARI','asterisk'],['AI Engine','ai_engine'],['Audio directories','directories']] as const).map(([label,key])=><div key={key} className="flex items-center justify-between gap-2 text-xs"><span className="text-muted-foreground">{label}</span><strong>{state(components[key])} <HelpTooltip ariaLabel={`${label} help`} content={`${label} connection status from the most recent live sample; no sample means not checked.`}/></strong></div>)}</div>
                {isAdmin&&recovery&&<div className="mt-2 flex flex-wrap gap-2">
                    {fault('asterisk')&&<Button size="sm" variant="secondary" loading={recovery.reconnectingAri} onClick={recovery.handleReconnectAri}>Reconnect ARI</Button>}
                    {fault('directories')&&<Button size="sm" variant="secondary" loading={recovery.fixingDirectories} onClick={recovery.handleFixDirectories}>Fix directories</Button>}
                </div>}
                <Link className="mt-auto pt-2 text-xs underline" to="/asterisk">Review connection checks</Link>
            </>},
            {id:'Cloud providers',label:'Cloud providers',help:'Configured voice providers',subLabel:'Configured voice providers',figures:[],content:<>
                <strong className="text-3xl font-semibold tabular-nums">{catalog.state!=='ready'||(!readiness.some(value=>typeof value==='boolean')&&providers.length>0)?'Not checked':`${ready} / ${providers.length}`}</strong>
                <p className="flex items-center gap-1 text-xs text-muted-foreground"><HelpTooltip ariaLabel="Cloud provider count help" content="Providers observed ready out of configured full-agent cloud providers. Unknown checks are counted separately."/>{cloudFresh?'Ready / configured':'Last known ready / configured'}</p>
                <p className="mt-2 text-xs">{catalog.state==='ready'?`${issues} issue${issues===1?'':'s'} · ${unknown} not checked`:'Provider settings unavailable'}</p>
                <Link className="mt-auto pt-2 text-xs underline" to="/providers">Review providers</Link>
            </>},
            {id:'Local runtime',label:'Local runtime',help:'Local speech and responses',subLabel:'Local speech and responses',figures:[],content:<>
                <strong className="text-xl font-semibold">{localHealth.required.length&&!localFresh?'Last known: ':''}{localHealth.label} <HelpTooltip ariaLabel="Local runtime status help" content="Readiness of the local models actually required by configured routes. Optional unused models do not block cloud calls."/></strong>
                <div className="mt-2 space-y-1">{(['stt','llm','tts'] as const).map(role=><div key={role} className="flex justify-between gap-2 text-xs"><span className="text-muted-foreground">{MODEL_NAMES[role]} <HelpTooltip ariaLabel={`${MODEL_NAMES[role]} help`} content={`Whether the ${MODEL_NAMES[role]} model is needed and loaded for the selected runtime mode.`}/></span><span>{!localHealth.required.includes(role)?!localHealth.usageKnown?'Not checked':localHealth.runtimeMode==='minimal'&&role==='llm'?'Not needed in this mode':'Not needed':`${!localFresh?'Last known: ':''}${localHealth.missing.includes(role)?'Unavailable':models?.[role]?.loaded===true?'Loaded':'Status unavailable'}`}</span></div>)}</div>
                <Link className="mt-auto pt-2 text-xs underline" to="/models">Review local models</Link>
            </>},
        ]}/>
        {isAdmin&&readError&&<section aria-label="Docker access troubleshooting" className="rounded-lg border border-warning p-4 text-sm">
            <strong>Some system data could not be loaded</strong><p className="mt-1">Check Docker socket access and its group permissions.</p>
            <ul className="mt-2 list-disc space-y-1 pl-5">{buildDockerAccessHints({kind:'unknown',message:readError}).map(hint=><li key={hint}>{hint}</li>)}</ul>
            <Link className="mt-2 inline-block underline" to="/docker">Open Docker settings</Link>
        </section>}
    </>;
}
export default function DashboardTopology() {
    const {isAdmin,capabilities,user}=useAuth();
    const permitted=isAdmin||capabilities.includes('config.read');
    const canReadCalls=isAdmin||capabilities.includes('calls.read');
    const live=useDashboardHealth();
    const recovery=useSystemRecovery();
    const catalog=useQuery<TopologyCatalog>('home/topology',async()=>{
        const {data}=await axios.get<TopologyCatalog>('/api/home/topology',{timeout:10_000});
        if (!data||!Array.isArray(data.providers)||!Array.isArray(data.pipelines)||!Array.isArray(data.agents)||!['ready','unavailable'].includes(data.state)) throw new Error('Topology catalog unavailable');
        return data;
    },{enabled:permitted,staleMs:15_000});
    if (!permitted) return <p className="text-sm text-muted-foreground">You do not have permission to view these system settings.</p>;
    return <div className="space-y-4">
        <TopologyTechnicalCards catalog={catalog.data??emptyCatalog} snapshot={live.snapshot} isStale={live.isStale} isAdmin={isAdmin} recovery={recovery} readError={live.error}/>
        {catalog.loading&&!catalog.data&&<p className="text-sm text-muted-foreground">Loading agents and providers…</p>}
        {!!catalog.error&&<p role="status" className="text-sm text-muted-foreground">Agent and provider settings could not be loaded. Earlier call routes remain visible.</p>}
        <SystemTopology catalog={catalog.data??emptyCatalog} snapshot={live.snapshot} isStale={live.isStale} canReadCalls={canReadCalls} storageKey={`ava.topology.visibility.v1:${window.location.origin}:${user?.username??'unknown'}`}/>
        <TopologyAlerts/>
    </div>;
}
