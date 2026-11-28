import {Link} from 'react-router-dom';
import {CardRow} from '../../components/shell/CardRow';
import {PeriodChips} from '../../components/shell/PeriodChips';
import {conversationQualityCard} from '../../components/calls/ConversationQualityCard';
import HelpTooltip from '../../components/ui/HelpTooltip';
import type {CallsWindow,DashboardPeriod} from '../../lib/uiPreferences';
import type {Overview, OverviewCardData} from './types';
const value=(n:number|null|undefined)=>n==null?'Unavailable':n.toLocaleString();
const duration=(n:number|null|undefined)=>n==null?'No samples yet':`${Math.floor(Math.round(n)/60)}m ${Math.round(n)%60}s`;
const callsOptions=([{value:'30m',label:'30m'},{value:'1h',label:'1h'},{value:'3h',label:'3h'},{value:'6h',label:'6h'},{value:'12h',label:'12h'},{value:'24h',label:'24h'}] as const);
const periodOptions=([{value:'24h',label:'24h'},{value:'7d',label:'7d'},{value:'30d',label:'30d'},{value:'all',label:'All'}] as const);
const dashboardPeriodLabel=(period:DashboardPeriod)=>period==='all'?'All time':period==='24h'?'Last 24 hours':period==='7d'?'Last 7 days':'Last 30 days';
const fallbackLabel=(period:DashboardPeriod)=>`No calls in the last 24 h · showing ${dashboardPeriodLabel(period).toLowerCase()}`;
interface Props {
 canDescribe?:boolean;arrivalData?:Overview['arrivals']|null;arrivalsLoading?:boolean;loading?:boolean;agentsLoading?:boolean;activeLoading?:boolean;
 data?:OverviewCardData;activeCalls:number|null;observedAt?:string;
 callsWindow?:CallsWindow;setCallsWindow?:(value:CallsWindow)=>void;
 outcomesPeriod?:DashboardPeriod;setOutcomesPeriod?:(value:DashboardPeriod)=>void;outcomesFallback?:boolean;
 qualityPeriod?:DashboardPeriod;setQualityPeriod?:(value:DashboardPeriod)=>void;qualityFallback?:boolean;
 qualityHistory?:Overview['history']|null;qualityLoading?:boolean;
}
export function OverviewCards({data,activeCalls,observedAt,callsWindow='24h',setCallsWindow=()=>{},outcomesPeriod='24h',setOutcomesPeriod=()=>{},qualityPeriod='24h',setQualityPeriod=()=>{},qualityHistory,qualityLoading= false,outcomesFallback=false,qualityFallback=false,loading=false,agentsLoading=loading,activeLoading=false,arrivalData,arrivalsLoading=false,canDescribe=false}:Props) {
 const label=agentsLoading?'Loading…':'Unavailable';
 const metric=(n:number|null|undefined)=>n==null?label:value(n);
 const history=data?.history?.state==='ready'?data.history:undefined;
 const qualitySource=qualityHistory === undefined ? data?.history : qualityHistory;
 const quality=qualitySource?.state==='ready'?qualitySource:undefined;
 const latencyDefinition=quality?.latency.definition?.trim()||'Response timing definition unavailable';
 const agents=data?.agents?.state==='ready'?data.agents:undefined;
 const arrivals=arrivalData===undefined?data?.arrivals:arrivalData;
 const expectedMinutes=({ '30m':30,'1h':60,'3h':180,'6h':360,'12h':720,'24h':1440 } as const)[callsWindow];
 const buckets=!arrivalsLoading&&arrivals?.state==='ready'&&arrivals.minutes===expectedMinutes?arrivals.buckets:undefined;
 const historyLabel=data?.history?.state==='forbidden'?'No access':loading?'Loading…':'Unavailable';
 const qualityLabel=qualitySource?.state==='forbidden'?'No access':qualityLoading?'Loading…':'Unavailable';
 const historyMetric=(n:number|null|undefined)=>n==null?historyLabel:value(n);
 const max=Math.max(1,...(buckets?.map(b=>b.calls)??[]));
 const outcomes=[['Completed','completed'],['Transferred','transferred'],['Abandoned','abandoned'],['No response','no_response'],['Failed','failed'],['Unknown','unknown']] as const;
 const bucketLabel='Call starts';
 const bucketSize=arrivals?.bucket_seconds;
 const bucketHelp=bucketSize ? `Each bar covers ${bucketSize < 60 ? `${bucketSize} seconds` : `${bucketSize/60} minutes`} of ordinary call starts. The selected window is divided into 60 buckets.` : 'Recorded ordinary call starts for the selected window. Bucket size is unavailable.';
 return <CardRow cards={[
  {id:'calls',label:'Calls',help:'Current ordinary agent calls and recent call starts. Internal service sessions are excluded.',
   action:<PeriodChips label="Calls window" value={callsWindow} options={callsOptions} onChange={setCallsWindow} help="Choose the call-start chart window. This does not change Call outcomes or Conversation quality."/>,
   figures:[{value:activeCalls==null&&activeLoading?'Loading…':value(activeCalls),caption:'active calls',help:'Live ordinary agent calls from a fresh engine session sample. Unavailable means no verified current count.'}],
   content:<><p className="mt-1 text-xs text-muted-foreground">{activeCalls==null?'Current call count is unavailable.':observedAt?`Updated ${new Date(observedAt).toLocaleTimeString()}`:'Current call count'}</p><div className="mt-auto pt-2">{arrivalsLoading?<p role="status" className="text-xs text-muted-foreground">Loading call starts…</p>:arrivals?.state==='forbidden'?<p className="text-xs text-muted-foreground">You do not have access to call activity.</p>:!buckets?<p className="text-xs text-muted-foreground">Call starts unavailable.</p>:null}<div className="flex h-9 items-end gap-1" role="img" aria-label={arrivalsLoading?'Loading call starts':arrivals?.state==='forbidden'?'Call activity access denied':buckets?`${bucketLabel}: ${buckets.map(b=>b.calls).join(', ')}`:'Call starts unavailable'}>{buckets?.map(b=><span key={b.since} className="min-w-0 flex-1 rounded-t-sm bg-brand-text/65" style={{height:`${b.calls===0?0:Math.max(8,b.calls/max*100)}%`}}/>)}</div><div className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">{bucketLabel}<HelpTooltip ariaLabel="Call starts help" content={bucketHelp}/></div></div></>},
  {id:'outcomes',label:'Call outcomes',help:'Recorded ordinary calls, grouped by their stored outcome.',subLabel:`${dashboardPeriodLabel(outcomesPeriod)} · UTC`,
   action:<PeriodChips label="Call outcomes period" value={outcomesPeriod} options={periodOptions} onChange={setOutcomesPeriod} help="Choose the recorded outcomes period. Your choice is remembered for this account and does not change the other cards."/>,
   figures:outcomes.map(([caption,key])=>({caption,value:historyMetric(history?.outcomes?.[key]),help:`${caption} ordinary call records for ${dashboardPeriodLabel(outcomesPeriod).toLowerCase()}. Unknown outcomes remain separate.`})),
   note:<>{outcomesFallback&&<p>{fallbackLabel(outcomesPeriod)}</p>}<span>Total <strong className="text-foreground font-semibold tabular-nums">{historyMetric(history?.total)}</strong> recorded calls <HelpTooltip ariaLabel="Total recorded calls help" content="All ordinary call records in this card's selected UTC period, including unknown outcomes."/></span></>},
  conversationQualityCard({subLabel:`${dashboardPeriodLabel(qualityPeriod)} · UTC`,
   action:<PeriodChips label="Conversation quality period" value={qualityPeriod} options={periodOptions} onChange={setQualityPeriod} help="Choose the conversation quality period. Your choice is remembered for this account and does not change the other cards."/>,
   figures:[{caption:'Median observed response latency',value:quality?quality.latency.median_ms==null?'Not measured for this agent type':`${(quality.latency.median_ms/1000).toFixed(2)} s`:qualityLabel,help:latencyDefinition},{caption:'Median duration',value:quality?duration(quality.duration.median_seconds):qualityLabel,help:`Median recorded call duration in this ${qualityPeriod==='24h'?'24-hour window':dashboardPeriodLabel(qualityPeriod).toLowerCase()+' period'}.`}],
   endedBy:quality?.hangup, unavailable:quality ? undefined : qualityLabel,
   footnote:<>{qualityFallback&&<p>{fallbackLabel(qualityPeriod)}</p>}<div>{quality?`${quality.latency.sample_calls} calls · ${quality.latency.sample_turns} measured replies`:qualitySource?.state==='forbidden'?'You do not have access to call history.':'Response timings unavailable'}<HelpTooltip ariaLabel="Latency samples help" content="Number of calls and measured replies contributing to the response latency summary."/></div><p>{latencyDefinition}</p><div>{quality?`${quality.duration.sample_calls} measured calls`:''}<HelpTooltip ariaLabel="Duration samples help" content="Calls with a usable recorded duration; this can differ from the latency sample count."/></div></>}),
  {id:'agents',label:'Agents',help:'Current configured agent roster and routing issues.',subLabel:'Agent settings',
   figures:([['Enabled',agents?.enabled],['Issues',agents?.issues],['Disabled',agents?.disabled],['Total',agents?.total]] as const).map(([caption,n])=>({caption,value:caption==='Issues'?<Link aria-label={`${metric(n)} issues`} className="text-brand-text underline" to="/agents?status=attention">{metric(n)}</Link>:metric(n),help:caption==='Issues'?'Opens Agents showing only the agents that need attention.':`${caption} configured agents. Enabled includes agents that need attention.`})),
   note:<><p>Agents needing attention are included in Enabled.</p>{canDescribe&&<Link className="mt-2 inline-flex min-h-11 items-center text-brand-text underline" to="/agents/new/describe">Describe an agent</Link>}</>},
 ]}/>;
}
