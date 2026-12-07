import {useState} from 'react';
import axios from 'axios';
import {Link} from 'react-router-dom';
import {AlignLeft, ArrowUpRight, Play} from 'lucide-react';
import {DataTable,Button} from '../../components/ui';
import {OutcomeBadge} from '../../components/ui/StatusBadge';
import {focusRing} from '../../components/ui/fieldControl';
import {CallRecordingPlayer} from '../../components/calls/CallRecordingPlayer';
import {useQuery} from '../../lib/query';
import {formatAgo, formatClockDuration} from '../../utils/formatDate';
import type {OverviewCall} from './types';
const reviewButton=`inline-flex items-center gap-1 rounded-md border px-2 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-foreground ${focusRing}`;
const plural=(total:number|null|undefined)=>total===1?'call':'calls';
function RecordingAction({id,open}:{id:string;open:()=>void}){
 const info=useQuery<{has_recording:boolean;duration_hint?:string}>(`home/recording/${id}`,async()=>{
  const {data}=await axios.get(`/api/calls/${encodeURIComponent(id)}/recording`,{timeout:10_000});
  if(typeof data?.has_recording!=='boolean')throw Error('Recording status unavailable');
  return data;
 },{staleMs:15_000});
 if(info.error||info.data?.has_recording!==true||info.data.duration_hint==='empty')return null;
 return <button type="button" aria-label="Audio" className={reviewButton} onClick={open}><Play aria-hidden size={12}/>Audio</button>;
}
export function RecentCallsCard({calls,unavailable=false,canContent=false,loading=false,forbidden=false,total,observedAt}:{calls:OverviewCall[];loading?:boolean;forbidden?:boolean;unavailable?:boolean;canContent?:boolean;total?:number|null;observedAt?:string}){
 const [recording,setRecording]=useState<string|null>(null);
 const shown=calls.slice(0,5);
 const available=!loading&&!forbidden&&!unavailable;
 const activeRecording=available&&canContent&&shown.some(call=>call.record_id===recording)?recording:null;
 const age=formatAgo(observedAt);
 return <section aria-label="Latest calls" className="flex h-full min-w-0 flex-col rounded-xl border bg-surface-1 text-foreground">
  <div className="flex flex-wrap items-center justify-between gap-3 border-b px-4 py-3">
   <div className="min-w-0"><h2 className="text-sm font-medium">Latest calls</h2><p className="mt-1 text-xs text-muted-foreground">The 5 most recent recorded calls · last 24 hours</p></div>
   <Link className={`text-xs text-brand-text ${focusRing}`} to="/history">All call history →</Link>
  </div>
  <div className="flex-1">
  {loading?<p role="status" className="p-4 text-sm text-muted-foreground">Loading recent calls…</p>:forbidden?<p className="p-4 text-sm text-muted-foreground">You do not have access to recent calls.</p>:unavailable?<p className="p-4 text-sm text-muted-foreground">Recent calls unavailable.</p>:<DataTable rows={shown} rowKey={r=>r.record_id||`${r.start_time}-${r.agent_name}`} caption="Five most recent recorded calls · last 24 hours · times in your time zone" empty="No recorded calls." columns={[
   {key:'caller',header:'Time / caller',render:r=><><span className="block font-medium">{r.start_time?<time dateTime={r.start_time}>{new Date(r.start_time).toLocaleTimeString(undefined,{hour:'numeric',minute:'2-digit'})}</time>:'Time unavailable'}</span><span className="mt-1 block text-xs text-muted-foreground">{!r.caller_label||/^\[.*\]$/.test(r.caller_label)?'Unknown caller':r.caller_label}</span></>},
   {key:'agent',header:'Agent',render:r=>r.agent_name},
   {key:'duration',header:'Duration',render:r=>r.duration_seconds==null?'Unavailable':formatClockDuration(r.duration_seconds)},
   {key:'outcome',header:'Outcome',render:r=><OutcomeBadge outcome={r.outcome}/>},
   {key:'review',header:'Review',render:r=>r.record_id?<div className="flex flex-wrap items-center gap-2"><Link className={reviewButton} to={'/history?id='+encodeURIComponent(r.record_id)+'&tab=details'}><ArrowUpRight aria-hidden size={12}/>Details</Link>{canContent&&r.has_transcript===true&&<Link className={reviewButton} aria-label="Transcript in call details" to={'/history?id='+encodeURIComponent(r.record_id)+'&tab=transcript'}><AlignLeft aria-hidden size={12}/>Transcript</Link>}{canContent&&r.has_recording!==false&&<RecordingAction id={r.record_id} open={()=>setRecording(r.record_id)}/>}</div>:'Unavailable'},
  ]}/>}
  {activeRecording&&<div className="p-4"><Button variant="ghost" size="sm" onClick={()=>setRecording(null)}>Close recording</Button><CallRecordingPlayer key={activeRecording} recordId={activeRecording}/></div>}
  </div>
  {available&&<div className="flex flex-wrap items-center justify-between gap-2 border-t px-4 py-3 text-xs text-muted-foreground tabular-nums"><span>Showing {shown.length} of {total==null?'unavailable':total.toLocaleString()} recorded {plural(total)} · last 24 hours</span><span>{age?`Last updated · ${age}`:'Refresh time unavailable'}</span></div>}
 </section>;
}
