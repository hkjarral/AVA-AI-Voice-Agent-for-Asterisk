import {Link} from 'react-router-dom';
import {CardRow} from '../../components/shell/CardRow';
import HelpTooltip from '../../components/ui/HelpTooltip';
import type {Overview, OverviewCardData} from './types';
const value=(n:number|null|undefined)=>n==null?'Unavailable':n.toLocaleString();
const duration=(n:number|null|undefined)=>n==null?'No samples yet':`${Math.floor(Math.round(n)/60)}m ${Math.round(n)%60}s`;
export function OverviewCards({data,activeCalls,observedAt,minutes,setMinutes,loading=false,agentsLoading=loading,activeLoading=false,arrivalData,arrivalsLoading=false,canDescribe=false}:{
 canDescribe?:boolean;arrivalData?:Overview['arrivals']|null;arrivalsLoading?:boolean;loading?:boolean;agentsLoading?:boolean;activeLoading?:boolean;data?:OverviewCardData;activeCalls:number|null;observedAt?:string;minutes:5|30;setMinutes:(n:5|30)=>void;
}) {
 const label=agentsLoading?'Loading…':'Unavailable';
 const metric=(n:number|null|undefined)=>n==null?label:value(n);
 const history=data?.history?.state==='ready'?data.history:undefined;
 const agents=data?.agents?.state==='ready'?data.agents:undefined;
 const arrivals=arrivalData===undefined?data?.arrivals:arrivalData;
 const buckets=!arrivalsLoading&&arrivals?.state==='ready'&&arrivals.minutes===minutes?arrivals.buckets:undefined;
 const historyLabel=data?.history?.state==='forbidden'?'No access':loading?'Loading…':'Unavailable';
 const historyMetric=(n:number|null|undefined)=>n==null?historyLabel:value(n);
 const max=Math.max(1,...(buckets?.map(b=>b.calls)??[]));
 const outcomes=[['Completed','completed'],['Transferred','transferred'],['Abandoned','abandoned'],['No response','no_response'],['Failed','failed'],['Unknown','unknown']] as const;
 return <CardRow cards={[
  {id:'calls',label:'Calls',help:'Current ordinary agent calls and recent call starts. Internal service sessions are excluded.',
   action:<div className="flex items-center gap-1"><div className="flex rounded-md border p-0.5" aria-label="Arrival chart window">{([5,30] as const).map(n=><button key={n} type="button" aria-pressed={minutes===n} onClick={()=>setMinutes(n)} className={`rounded px-2 py-1 text-xs focus-visible:outline focus-visible:outline-brand-text ${minutes===n?'bg-accent font-semibold':''}`}>{n}m</button>)}</div><HelpTooltip ariaLabel="Arrival chart window help" content="Choose the last 5 or 30 minutes of call starts. This does not change the 24-hour totals."/></div>,
   figures:[{value:activeCalls==null&&activeLoading?'Loading…':value(activeCalls),caption:'active calls',help:'Live ordinary agent calls from a fresh engine session sample. Unavailable means no verified current count.'}],
   content:<><p className="mt-1 text-xs text-muted-foreground">{activeCalls==null?'Current call count is unavailable.':observedAt?`Updated ${new Date(observedAt).toLocaleTimeString()}`:'Current call count'}</p><div className="mt-auto pt-2">{arrivalsLoading?<p role="status" className="text-xs text-muted-foreground">Loading call starts…</p>:arrivals?.state==='forbidden'?<p className="text-xs text-muted-foreground">You do not have access to call activity.</p>:!buckets?<p className="text-xs text-muted-foreground">Call starts unavailable.</p>:null}<div className="flex h-9 items-end gap-1" role="img" aria-label={arrivalsLoading?'Loading call starts':arrivals?.state==='forbidden'?'Call activity access denied':buckets?`Call starts per minute: ${buckets.map(b=>b.calls).join(', ')}`:'Call starts unavailable'}>{buckets?.map(b=><span key={b.since} className="min-w-0 flex-1 rounded-t-sm bg-brand-text/65" style={{height:`${b.calls===0?0:Math.max(8,b.calls/max*100)}%`}}/>)}</div><div className="mt-1 flex items-center gap-1 text-xs text-muted-foreground">Call starts per minute<HelpTooltip ariaLabel="Call starts help" content="Ordinary call records grouped by start time in one-minute buckets for the selected window."/></div></div></>},
  {id:'outcomes',label:'Call outcomes',help:'Recorded ordinary calls, grouped by their stored outcome.',subLabel:'Last 24 hours · UTC',
   figures:outcomes.map(([caption,key])=>({caption,value:historyMetric(history?.outcomes?.[key]),help:`${caption} ordinary call records in the last 24 hours. Unknown outcomes remain separate.`})),
   note:<span>Total <strong className="text-foreground">{historyMetric(history?.total)}</strong> recorded calls <HelpTooltip ariaLabel="Total recorded calls help" content="All ordinary call records in this same rolling 24-hour UTC window, including unknown outcomes."/></span>},
  {id:'quality',label:'Conversation quality',help:'Observed pipeline response timing and recorded call duration have independent sample counts.',subLabel:'Last 24 hours · UTC',
   figures:[{caption:'Median observed response latency',value:history?history.latency.median_ms==null?'Not measured for this agent type':`${(history.latency.median_ms/1000).toFixed(2)} s`:historyLabel,help:'Pipeline calls only: from processing caller speech to first reply audio. Full-agent provider timings are not measured here.'},{caption:'Average duration',value:history?duration(history.duration.average_seconds):historyLabel,help:'Average finite recorded call duration in this 24-hour window.'}],
   note:<><div>{history?`${history.latency.sample_calls} calls · ${history.latency.sample_turns} measured replies`:data?.history?.state==='forbidden'?'You do not have access to call history.':'Response timings unavailable'}<HelpTooltip ariaLabel="Latency samples help" content="Number of pipeline calls and replies that contributed a measured response latency."/></div><p>Pipeline calls only · from the start of processing caller speech to first reply audio</p><div>{history?`${history.duration.sample_calls} measured calls`:''}<HelpTooltip ariaLabel="Duration samples help" content="Calls with a usable recorded duration; this can differ from the latency sample count."/></div></>},
  {id:'agents',label:'Agents',help:'Current configured agent roster and routing issues.',subLabel:'Agent settings',
   figures:([['Enabled',agents?.enabled],['Issues',agents?.issues],['Disabled',agents?.disabled],['Total',agents?.total]] as const).map(([caption,n])=>({caption,value:caption==='Issues'?<Link aria-label={`${metric(n)} issues`} className="text-brand-text underline" to="/agents?status=attention">{metric(n)}</Link>:metric(n),help:caption==='Issues'?'Opens Agents showing only the agents that need attention.':`${caption} configured agents. Enabled includes agents that need attention.`})),
   note:<><p>Agents needing attention are included in Enabled.</p>{canDescribe&&<Link className="mt-2 inline-flex min-h-11 items-center text-brand-text underline" to="/agents/new/describe">Describe an agent</Link>}</>},
 ]}/>;
}
