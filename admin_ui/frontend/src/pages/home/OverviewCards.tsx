import {Link} from 'react-router-dom';
import {HangupSplit} from '../../components/calls/ConversationQualityCard';
import {ChipGroup, PeriodChips} from '../../components/ui/PeriodChips';
import {OutcomeBadge} from '../../components/ui/StatusBadge';
import {CardFootnote, Figure, SummaryCard} from '../../components/ui/SummaryCard';
import {formatAgo} from '../../utils/formatDate';
import type {CallsWindow,DashboardPeriod} from '../../lib/uiPreferences';
import type {Overview, OverviewCardData} from './types';
const value=(n:number|null|undefined)=>n==null?'Unavailable':n.toLocaleString();
const duration=(n:number|null|undefined)=>n==null?'No samples yet':`${Math.floor(Math.round(n)/60)}m ${Math.round(n)%60}s`;
const plural=(n:number,word:string)=>`${word}${n===1?'':'s'}`;
const callsOptions=([{value:'30m',label:'30m'},{value:'1h',label:'1h'},{value:'3h',label:'3h'},{value:'6h',label:'6h'},{value:'12h',label:'12h'},{value:'24h',label:'24h'}] as const);
const dashboardPeriodLabel=(period:DashboardPeriod)=>period==='all'?'All time':period==='24h'?'Last 24 hours':period==='7d'?'Last 7 days':'Last 30 days';
const fallbackLabel=(period:DashboardPeriod)=>`No calls in the last 24 h · showing ${dashboardPeriodLabel(period).toLowerCase()}`;
// Dashboard outcome keys → the stored outcome values Call history filters on (Unknown has no single stored value).
const historyOutcomes={completed:'completed',transferred:'transferred',abandoned:'abandoned',no_response:'no_input_timeout',failed:'failed,error'} as const;
function historyLink(outcome:keyof typeof historyOutcomes,window?:Overview['window']) {
 const params=new URLSearchParams({outcome:historyOutcomes[outcome],...(window?.since?{start_date:window.since}:{}),...(window?{end_date:window.until}:{})});
 return '/history?'+params.toString();
}
interface Props {
 canDescribe?:boolean;arrivalData?:Overview['arrivals']|null;arrivalsLoading?:boolean;loading?:boolean;agentsLoading?:boolean;activeLoading?:boolean;
 data?:OverviewCardData;activeCalls:number|null;observedAt?:string;outcomesWindow?:Overview['window'];
 callsWindow?:CallsWindow;setCallsWindow?:(value:CallsWindow)=>void;
 outcomesPeriod?:DashboardPeriod;setOutcomesPeriod?:(value:DashboardPeriod)=>void;outcomesFallback?:boolean;
 qualityPeriod?:DashboardPeriod;setQualityPeriod?:(value:DashboardPeriod)=>void;qualityFallback?:boolean;
 qualityHistory?:Overview['history']|null;qualityLoading?:boolean;
}
export function OverviewCards({data,activeCalls,observedAt,outcomesWindow,callsWindow='24h',setCallsWindow=()=>{},outcomesPeriod='24h',setOutcomesPeriod=()=>{},qualityPeriod='24h',setQualityPeriod=()=>{},qualityHistory,qualityLoading= false,outcomesFallback=false,qualityFallback=false,loading=false,agentsLoading=loading,activeLoading=false,arrivalData,arrivalsLoading=false,canDescribe=false}:Props) {
 const label=agentsLoading?'Loading…':'Unavailable';
 const metric=(n:number|null|undefined)=>n==null?label:value(n);
 const history=data?.history?.state==='ready'?data.history:undefined;
 const qualitySource=qualityHistory === undefined ? data?.history : qualityHistory;
 const quality=qualitySource?.state==='ready'?qualitySource:undefined;
 const agents=data?.agents?.state==='ready'?data.agents:undefined;
 const arrivals=arrivalData===undefined?data?.arrivals:arrivalData;
 const expectedMinutes=({ '30m':30,'1h':60,'3h':180,'6h':360,'12h':720,'24h':1440 } as const)[callsWindow];
 const buckets=!arrivalsLoading&&arrivals?.state==='ready'&&arrivals.minutes===expectedMinutes?arrivals.buckets:undefined;
 const historyLabel=data?.history?.state==='forbidden'?'No access':loading?'Loading…':'Unavailable';
 const qualityLabel=qualitySource?.state==='forbidden'?'No access':qualityLoading?'Loading…':'Unavailable';
 const historyMetric=(n:number|null|undefined)=>n==null?historyLabel:value(n);
 const max=Math.max(1,...(buckets?.map(b=>b.calls)??[]));
 const measured=quality?.latency.sample_calls??0;
 const qualityTotal=quality?.total;
 const qualityFootnote=quality?`Latency: AVA's first reply after the caller stops · ${qualityTotal==null?`${measured.toLocaleString()} ${plural(measured,'call')}`:`${measured.toLocaleString()} of ${qualityTotal.toLocaleString()} ${plural(qualityTotal,'call')}`} measured`
  :qualitySource?.state==='forbidden'?'You do not have access to call history.':'Response timings unavailable';
 const issues=agents?.issues;
 return <div className="grid grid-cols-2 gap-4 lg:grid-cols-4">
  <SummaryCard title="Calls" meta="Live snapshot">
   <Figure className="mt-3" inline size="lg" value={activeCalls==null&&activeLoading?'Loading…':value(activeCalls)} caption="Active"/>
   <p className="mt-1 text-xs text-muted-foreground">{activeCalls==null?'Current call count is unavailable.':observedAt?`Last session sample · ${formatAgo(observedAt)}`:'Current call count'}</p>
   <div className="mt-auto pt-3">
    <div className="flex items-center justify-between gap-2"><span className="text-xs text-muted-foreground">Call starts</span><ChipGroup label="Calls window" value={callsWindow} options={callsOptions} onChange={setCallsWindow}/></div>
    {arrivalsLoading?<p role="status" className="mt-2 text-xs text-muted-foreground">Loading call starts…</p>:arrivals?.state==='forbidden'?<p className="mt-2 text-xs text-muted-foreground">You do not have access to call activity.</p>:!buckets?<p className="mt-2 text-xs text-muted-foreground">Call starts unavailable.</p>:null}
    <div className="mt-2 flex h-9 items-end gap-px rounded-sm bg-muted/40" role="img" aria-label={arrivalsLoading?'Loading call starts':arrivals?.state==='forbidden'?'Call activity access denied':buckets?`Call starts: ${buckets.map(b=>b.calls).join(', ')}`:'Call starts unavailable'}>{buckets?.map(b=><span key={b.since} className="min-w-0 flex-1 rounded-t-sm bg-brand-text" style={{height:`${b.calls===0?0:Math.max(8,b.calls/max*100)}%`}}/>)}</div>
   </div>
  </SummaryCard>
  <SummaryCard title="Call outcomes" meta={<PeriodChips label="Call outcomes period" value={outcomesPeriod} onChange={setOutcomesPeriod}/>}
   footnote={outcomesFallback?fallbackLabel(outcomesPeriod):`Recorded calls · ${dashboardPeriodLabel(outcomesPeriod).toLowerCase()} · UTC`}>
   <div className="mt-3 grid grid-cols-3 gap-4">{([['Completed',history?.outcomes?.completed],['Transferred',history?.outcomes?.transferred],['Total',history?.total]] as const).map(([caption,n])=><Figure key={caption} value={historyMetric(n)} caption={caption}/>)}</div>
   {history?.outcomes&&<div className="mt-3 grid grid-cols-2 gap-2">{(['abandoned','no_response','failed','unknown'] as const).map(key=><OutcomeBadge key={key} outcome={key} count={history.outcomes?.[key]??0} to={key==='unknown'?undefined:historyLink(key,outcomesWindow)}/>)}</div>}
  </SummaryCard>
  <SummaryCard title="Conversation quality" meta={<PeriodChips label="Conversation quality period" value={qualityPeriod} onChange={setQualityPeriod}/>} footnote={qualityFootnote}>
   {qualityFallback&&<p className="mt-1 text-xs text-muted-foreground">{fallbackLabel(qualityPeriod)}</p>}
   <HangupSplit endedBy={quality?.hangup} unavailable={quality?undefined:qualityLabel}/>
   <div className="mt-3 grid grid-cols-2 gap-4">
    <Figure size="sm" value={quality?quality.latency.median_ms==null?'Not measured for this agent type':`${(quality.latency.median_ms/1000).toFixed(2)} s`:qualityLabel} caption="Median response latency"/>
    <Figure size="sm" value={quality?duration(quality.duration.median_seconds):qualityLabel} caption="Median duration"/>
   </div>
  </SummaryCard>
  <SummaryCard title="Agents" meta={agents?.total==null?undefined:`${agents.total.toLocaleString()} configured`}>
   <div className="mt-3 grid grid-cols-4 gap-2">
    <Figure value={metric(agents?.enabled)} caption="Enabled"/>
    <Figure value={<Link aria-label={`${metric(issues)} issues`} className={`underline ${issues?'text-brand-text':''}`} to="/agents?status=attention">{metric(issues)}</Link>} caption="Issues"/>
    <Figure value={<span className="text-muted-foreground">{metric(agents?.disabled)}</span>} caption="Disabled"/>
    <Figure value={metric(agents?.total)} caption="Total"/>
   </div>
   <CardFootnote>Agents with issues are included in Enabled.<br/>Issue counts are not added to the total.</CardFootnote>
   {canDescribe&&<Link className="mt-1 inline-flex min-h-11 items-center text-xs text-brand-text underline" to="/agents/new/describe">Describe an agent</Link>}
  </SummaryCard>
 </div>;
}
