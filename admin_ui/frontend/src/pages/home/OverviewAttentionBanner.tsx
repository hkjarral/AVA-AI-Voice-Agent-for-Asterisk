import {Link} from 'react-router-dom';
import {Pill} from '../../components/ui';
import HelpTooltip from '../../components/ui/HelpTooltip';
import type {Alert,Overview,OverviewCall} from './types';
export function OverviewAttentionBanner({alerts=[],calls=[],total,window}:{alerts?:Alert[];calls?:OverviewCall[];total?:number|null;window?:Overview['window']}) {
 const service=alerts.filter(alert=>alert.state==='open'&&['warning','danger'].includes(alert.severity));
 const attention=calls.filter(call=>['failed','abandoned'].includes(call.outcome));
 const more=Math.max(0,(total??attention.length)-attention.length);
 if(!service.length&&!attention.length)return null;
 const params=new URLSearchParams({outcome:'failed,error,abandoned',...(window?.since?{start_date:window.since}:{}),...(window?{end_date:window.until}:{})});
 return <section aria-label="Needs attention" className="space-y-3 rounded-xl border border-warning bg-surface-1 px-4 py-3">
  <Pill tone="danger">Needs attention</Pill>
  {attention.length>0&&<ul className="space-y-2">{attention.map((call,index)=><li key={call.record_id??index} className="flex flex-wrap items-center justify-between gap-2 text-sm"><span>{call.agent_name} · {call.outcome==='failed'?'Failed call':'Abandoned call'} · {call.start_time?new Date(call.start_time).toLocaleTimeString(): 'Time unavailable'} <HelpTooltip ariaLabel="Call attention help" content="A call in this window that failed or was abandoned. Open it to see where it stopped."/></span>{call.record_id?<Link className="text-brand-text underline" to={'/history?id='+encodeURIComponent(call.record_id)+'&tab=details'}>Review call →</Link>:<span>Call details unavailable</span>}</li>)}</ul>}
  {more>0&&<Link className="inline-block text-sm text-brand-text underline" to={'/history?'+params.toString()}>and {more} more → Call history (filtered)</Link>}
  {service.length>0&&<div className="space-y-2">{service.map(alert=><div key={alert.id} className="flex flex-wrap items-center justify-between gap-2 text-sm"><div><strong>{alert.summary}</strong><p className="text-muted-foreground">{alert.subject} · {alert.detail}</p></div><Link className="text-brand-text underline" to="/?view=topology">View details</Link></div>)}</div>}
 </section>;
}
