import {useState} from 'react';
import axios from 'axios';
import {Link} from 'react-router-dom';
import {Card,DataTable,Pill,Button} from '../../components/ui';
import HelpTooltip from '../../components/ui/HelpTooltip';
import {CallRecordingPlayer} from '../../components/calls/CallRecordingPlayer';
import {useQuery} from '../../lib/query';
import type {OverviewCall} from './types';
const outcomeBadges={completed:{label:'Completed',tone:'success'},transferred:{label:'Transferred',tone:'info'},abandoned:{label:'Abandoned',tone:'brand'},no_response:{label:'No response',tone:'neutral'},failed:{label:'Failed',tone:'danger'},unknown:{label:'Unknown',tone:'neutral'}} as const;
const header=(label:string,help:string)=><span className="inline-flex items-center gap-1">{label}<HelpTooltip ariaLabel={`${label} column help`} content={help}/></span>;
function OutcomeBadge({outcome}:{outcome:string}){const badge=outcomeBadges[outcome as keyof typeof outcomeBadges]??outcomeBadges.unknown;return <Pill tone={badge.tone}>{badge.label}</Pill>;}
function RecordingAction({id,open}:{id:string;open:()=>void}){
 const info=useQuery<{has_recording:boolean;duration_hint?:string}>(`home/recording/${id}`,async()=>{
  const {data}=await axios.get(`/api/calls/${encodeURIComponent(id)}/recording`,{timeout:10_000});
  if(typeof data?.has_recording!=='boolean')throw Error('Recording status unavailable');
  return data;
 },{staleMs:15_000});
 if(info.error||info.data?.has_recording!==true||info.data.duration_hint==='empty')return null;
 return <span className="inline-flex items-center gap-1"><button type="button" className="text-brand-text underline" onClick={open}>Audio</button><HelpTooltip ariaLabel="Audio help" content="Plays the call recording. Shown only when the call was recorded."/></span>;
}
export function RecentCallsCard({calls,unavailable=false,canContent=false,loading=false,forbidden=false,total,observedAt}:{calls:OverviewCall[];loading?:boolean;forbidden?:boolean;unavailable?:boolean;canContent?:boolean;total?:number|null;observedAt?:string}){
 const [recording,setRecording]=useState<string|null>(null);
 const shown=calls.slice(0,5);
 const available=!loading&&!forbidden&&!unavailable;
 const activeRecording=available&&canContent&&shown.some(call=>call.record_id===recording)?recording:null;
 const age=observedAt?Math.max(0,Math.floor((Date.now()-Date.parse(observedAt))/1000)):null;
 return <Card title="Latest calls" actions={<Link className="text-sm text-brand-text underline" to="/history">Call history</Link>}>
  {loading?<p role="status" className="text-sm text-muted-foreground">Loading recent calls…</p>:forbidden?<p className="text-sm text-muted-foreground">You do not have access to recent calls.</p>:unavailable?<p className="text-sm text-muted-foreground">Recent calls unavailable.</p>:<DataTable rows={shown} rowKey={r=>r.record_id||`${r.start_time}-${r.agent_name}`} caption="Five most recent recorded calls · last 24 hours · UTC" empty="No recorded calls." columns={[
   {key:'start',header:header('Started','Recorded call start time in your browser time zone.'),render:r=>r.start_time?<time dateTime={r.start_time}>{new Date(r.start_time).toLocaleTimeString(undefined,{timeZoneName:'short'})}</time>:'Unknown'},
   {key:'caller',header:header('Caller','Full caller number requires call content access; otherwise only the last four digits are shown.'),render:r=>!r.caller_label||/^\[.*\]$/.test(r.caller_label)?'Unknown caller':r.caller_label},
   {key:'agent',header:header('Agent','The matched agent, or an unmatched or removed agent label.'),render:r=>r.agent_name},
   {key:'duration',header:header('Duration','Recorded call duration, rounded to the nearest second.'),render:r=>r.duration_seconds==null?'Unavailable':`${Math.floor(Math.round(r.duration_seconds)/60)}m ${Math.round(r.duration_seconds)%60}s`},
   {key:'outcome',header:header('Outcome','The recorded call outcome; missing or unrecognized outcomes remain unknown.'),render:r=><OutcomeBadge outcome={r.outcome}/>},
   {key:'details',header:header('Details','Open protected call details, transcript or recording when available to your account.'),render:r=>r.record_id?<div className="flex flex-wrap items-center gap-3"><Link className="text-brand-text underline" to={'/history?id='+encodeURIComponent(r.record_id)+'&tab=details'}>Details</Link>{canContent&&r.has_transcript===true&&<Link className="text-brand-text underline" aria-label="Transcript in call details" to={'/history?id='+encodeURIComponent(r.record_id)+'&tab=transcript'}>Transcript</Link>}{canContent&&r.has_recording!==false&&<RecordingAction id={r.record_id} open={()=>setRecording(r.record_id)}/>}</div>:'Unavailable'},
  ]}/>}
  {activeRecording&&<div className="mt-3"><Button variant="ghost" size="sm" onClick={()=>setRecording(null)}>Close recording</Button><CallRecordingPlayer key={activeRecording} recordId={activeRecording}/></div>}
  {available&&<div className="mt-3 flex flex-wrap items-center gap-1 text-xs text-muted-foreground"><span>Showing {shown.length} of {total??'unavailable'} recorded calls · Last 24 hours · UTC · {age!==null&&Number.isFinite(age)?`Last updated ${age}s ago`:'Refresh time unavailable'}</span><HelpTooltip ariaLabel="Latest calls footer help" content="How many recorded calls in the last 24 hours are listed, and when this list last refreshed."/></div>}
 </Card>;
}
