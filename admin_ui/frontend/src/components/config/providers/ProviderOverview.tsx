import type {ReactNode} from 'react';
import {Figure, PeriodChips, StatusBadge, SummaryCard, type BadgeTone, type Period} from '../../ui';
import {bestStageProviders,type ProviderSummary} from './providerSummary';
export interface ProviderCost {rate_table_date:string|null;total_estimate:number|null;currency?:string;providers:{provider:string;unit:string;status:string;rate?:number|null;total?:number|null}[]|null}
type Health=Record<string,{status:string;total:number;failures:number;summary?:string}>;
export const PERIOD_CAPTION:Record<Period,string>={'24h':'Last 24 hours','7d':'Last 7 days','30d':'Last 30 days',all:'All time'};
const STAGES=[['stt','Speech to text','Speech recognised'],['llm','Language model','First reply token'],['tts','Text to speech','First audio']] as const;
const seconds=(ms:number|null|undefined,measured:number,digits=1)=>measured>0&&ms!=null&&Number.isFinite(ms)&&ms>=0?`${(ms/1000).toFixed(digits)} s`:'No measured calls';
const plural=(n:number,word:string)=>`${n.toLocaleString('en-US')} ${word}${n===1?'':'s'}`;
const tinted=(value:number,tone:string)=><span className={value>0?tone:'text-muted-foreground'}>{value}</span>;
const cards='grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4';
/** Aligned label · value · value rows with a small muted column header (mock "share" table). */
function Rows({label,columns,rows}:{label:string;columns:string[];rows:{key:string;cells:ReactNode[]}[]}) {
 const grid=columns.length===3?'grid-cols-[minmax(0,1fr)_auto_auto_auto]':'grid-cols-[minmax(0,1fr)_auto_auto]';
 return <div role="table" aria-label={label} className={`mt-3 grid ${grid} gap-x-4 gap-y-2 text-sm`}>
  <div role="row" className="contents text-xs text-muted-foreground"><span aria-hidden="true"/>{columns.map(column=><span key={column} role="columnheader" className="text-right">{column}</span>)}</div>
  {rows.map(row=><div key={row.key} role="row" className="contents">{row.cells.map((cell,index)=><span key={index} role="cell" className={index?'text-right tabular-nums':'min-w-0 truncate'}>{cell}</span>)}</div>)}
 </div>;
}
export function ProviderOverview({tab,entries,config,health,healthUnavailable,summary,summaryUnavailable,period='all',onPeriodChange,onAttention}:{tab:'full'|'modular';entries:[string,any][];config:any;health:Health;healthUnavailable:boolean;summary:ProviderSummary|null;summaryUnavailable:boolean;cost:ProviderCost|null;costUnavailable:boolean;period?:Period;onPeriodChange?:(period:Period)=>void;onAttention:()=>void}) {
 const enabled=entries.filter(([,p])=>p.enabled!==false).length;
 const contexts=Object.values(config.contexts||{}) as any[];
 const usages=entries.filter(([key])=>contexts.some(agent=>agent.provider===key)).length;
 const usedPipelines=Object.values(config.pipelines||{}).filter((pipeline:any)=>entries.some(([key])=>['stt','llm','tts'].some(kind=>pipeline[kind]===key||pipeline[kind]?.provider===key))).length;
 const statusOf=(key:string)=>health[key.toLowerCase()]?.status||'no_data';
 const counts=(status:string,scope=entries)=>scope.filter(([key])=>statusOf(key)===status).length;
 const fullRows=(summary?.full_agents||[]).filter(row=>entries.some(([key])=>key===row.provider));
 const modularRows=(summary?.modular||[]).filter(row=>entries.some(([key])=>key===row.provider));
 const best=bestStageProviders(modularRows);
 const ofKind=(kind:string)=>entries.filter(([key,p])=>p.capabilities?.includes(kind)||key.endsWith('_'+kind));
 const local=entries.filter(([key,p])=>p.type==='local'||key==='local'||key.startsWith('local_')).length;
 const defaultKey=config.default_provider;
 const defaultRow=fullRows.find(row=>row.provider===defaultKey);
 const leadingRows=[...fullRows].sort((a,b)=>b.calls-a.calls||a.provider.localeCompare(b.provider)).slice(0,4);
 const measured=fullRows.reduce((sum,row)=>sum+(row.measured_calls||0),0);
 const calls=fullRows.reduce((sum,row)=>sum+(row.calls||0),0);
 const periodCaption=PERIOD_CAPTION[period];
 const attention=entries.filter(([key])=>['error','degraded'].includes(statusOf(key))).sort(([a],[b])=>(statusOf(a)==='error'?0:1)-(statusOf(b)==='error'?0:1)||a.localeCompare(b));
 const attentionChips=healthUnavailable?null:attention.slice(0,3).map(([key])=>{
  const tone:BadgeTone=statusOf(key)==='error'?'failed':'abandoned';
  return <StatusBadge key={key} tone={tone}>{key} · {health[key.toLowerCase()]?.summary||(tone==='failed'?'failing':'degraded')}</StatusBadge>;
 });
 const attentionLink=<button type="button" onClick={onAttention} className="mt-auto pt-3 text-left text-xs text-brand-text hover:underline">Show providers that need attention →</button>;
 const inventory=tab==='full'
  ? <SummaryCard title="Full agents" meta={`${entries.length} configured`} footnote={defaultKey&&config.pipelines?.[defaultKey]?`Default: pipeline ${defaultKey} · see the Modular tab`:defaultKey?`Default full agent: ${defaultKey} · ${defaultRow?plural(defaultRow.calls,'call'):'call count unavailable'} · ${periodCaption.toLowerCase()}`:'No default full agent set'}>
     <div className="mt-3 grid grid-cols-3 gap-4"><Figure value={enabled} caption="Enabled"/><Figure value={tinted(entries.length-enabled,'')} caption="Disabled"/><Figure value={usages} caption="Used by agents"/></div>
     <div className="mt-3 flex flex-wrap gap-2"><StatusBadge>{entries.length-local} cloud</StatusBadge><StatusBadge>{local} on this server</StatusBadge><StatusBadge>{entries.length-usages} unused</StatusBadge></div>
    </SummaryCard>
  : <SummaryCard title="Modular providers" meta={`${entries.length} configured`} footnote={`${local} on this server · ${entries.length-local} cloud`}>
     <div className="mt-3 grid grid-cols-3 gap-4">{STAGES.map(([kind])=><Figure key={kind} value={ofKind(kind).length} caption={kind.toUpperCase()}/>)}</div>
     <div className="mt-3 flex flex-wrap gap-2"><StatusBadge>{enabled} enabled</StatusBadge><StatusBadge>{entries.length-enabled} disabled</StatusBadge><StatusBadge>{plural(usedPipelines,'pipeline')} use them</StatusBadge></div>
    </SummaryCard>;
 const healthCard=<SummaryCard title="Health" meta={tab==='full'?'Last 24 hours · full agents':'Last 24 hours · by component'}>
  {healthUnavailable?<p className="mt-3 text-sm text-muted-foreground">Health unavailable</p>:tab==='full'
   ? <div className="mt-3 grid grid-cols-4 gap-3">
      <Figure value={tinted(counts('healthy'),'text-success')} caption="Healthy"/><Figure value={tinted(counts('degraded'),'text-brand-text')} caption="Degraded"/>
      <Figure value={tinted(counts('error'),'text-danger')} caption="Failing"/><Figure value={tinted(counts('no_data'),'')} caption="No recent calls"/>
     </div>
   : <Rows label="Health by component" columns={['Healthy','Failing','No calls']} rows={STAGES.map(([kind,label])=>{const scope=ofKind(kind);return {key:kind,cells:[label,tinted(counts('healthy',scope),'text-success'),tinted(counts('error',scope)+counts('degraded',scope),'text-danger'),counts('no_data',scope)]};})}/>}
  {!!attentionChips?.length&&<div className="mt-3 flex flex-wrap gap-2">{attentionChips}</div>}
  {attentionLink}
 </SummaryCard>;
 const periodRow=(caption:string)=>onPeriodChange&&<div className="mt-3 flex items-center justify-between gap-2">
  <span className="text-xs text-muted-foreground">{caption}</span>
  <PeriodChips label="Period" value={period} storageKey="providers" onChange={onPeriodChange}/>
 </div>;
 const latencyBody=summaryUnavailable?<p className="mt-3 text-sm text-muted-foreground">Latency unavailable</p>:!summary?<p className="mt-3 text-sm text-muted-foreground">Loading latency…</p>:null;
 const latency=tab==='full'
  ? <SummaryCard title="Latency by provider" meta={periodCaption} footnote={`Full-agent calls only · same statistic as the Dashboard · caller stops speaking to first reply audio · ${measured.toLocaleString('en-US')} of ${plural(calls,'call')} measured`}>
     {periodRow('Period')}
     {latencyBody??<>{leadingRows.length?<Rows label="Provider first reply latency" columns={['Median first reply','Calls']} rows={leadingRows.map(row=>({key:row.provider,cells:[row.provider,seconds(row.median_first_reply_ms,row.measured_calls),row.calls.toLocaleString('en-US')]}))}/>:<p className="mt-3 text-sm text-muted-foreground">No measured calls</p>}
      <a href="#provider-list" className="mt-2 inline-block text-xs text-brand-text hover:underline">All providers →</a></>}
    </SummaryCard>
  : <SummaryCard title="Stage latency" meta={periodCaption} footnote="Pipeline calls only · the three stages add up to the Dashboard's response latency">
     {periodRow('Period')}
     {latencyBody??<Rows label="Stage latency" columns={['Best median','Provider']} rows={STAGES.map(([kind,,label])=>({key:kind,cells:[label,best[kind]?seconds(best[kind]!.median_stage_ms,best[kind]!.measured_calls,2):'—',best[kind]?.provider||'No measured calls']}))}/>}
    </SummaryCard>;
 const cost=<SummaryCard title="Cost" meta={`Estimate · ${periodCaption}`} footnote="Estimate from published list prices, not an invoice · your own rates arrive in 8.1">
  <Figure className="mt-3" inline size="lg" value="—" caption="estimated"/>
  <p className="mt-2 text-sm text-muted-foreground">No rate table yet · estimate arrives in 8.1</p>
  <div className="mt-3"><button type="button" disabled className="rounded-md border px-3 py-1.5 text-xs disabled:cursor-not-allowed disabled:opacity-50">Set my rates</button></div>
 </SummaryCard>;
 return <div className={cards}>{inventory}{healthCard}{latency}{cost}</div>;
}
