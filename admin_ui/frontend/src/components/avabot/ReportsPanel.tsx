import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import {useEffect, useState} from 'react';
import {Button, Field, Select, TextInput, Toggle} from '../ui';

const reportsUrl='/api/chat/me/reports';
const days=['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
const names={telegram:'Telegram',slack:'Slack',whatsapp:'WhatsApp'} as const;
type Channel=keyof typeof names;
type Link={id:string;channel:Channel;external_id:string;report?:{timezone:string;proactive:boolean;mode:string|null;template_verified:boolean}};
type Group={channel:Channel;group_id:string;audience:string};
const reportNames={scheduled:'Daily call summary',after_call:'After-call summary',alert:'Needs attention alert'} as const;
type Kind=keyof typeof reportNames;
type Outcome='all'|'failed'|'transferred';
type Schedule={
    link_id:string;group_id:string|null;weekdays:number[];local_time:string;kind?:Kind;
    agent?:string|null;outcome?:Outcome;quiet_start?:string|null;quiet_end?:string|null;
};
type Row=Schedule & {handle:string;version:number;paused:boolean;state:string;reason:string|null;channel:Channel};
type Editor={row:Row|null;schedule:Schedule};
const defaultDays=[0,1,2,3,4];

function deliveryState(row:Row) {
    if(row.state==='uncertain') return 'Delivery uncertain. The channel may have received this report.';
    if(row.reason==='installation_changed') return 'Paused · channel installation changed';
    if(row.paused) return 'Paused';
    if(row.reason) return row.state.replace(/_/g,' ')+' · '+row.reason.replace(/_/g,' ');
    return row.state.replace(/_/g,' ');
}

type ReportAccess = {named:boolean;admin:boolean;capabilities?:readonly string[]};
function HeldReport({url}:{url:string}) {
    const [opened,setOpened]=useState(false);
    const [text,setText]=useState('');
    const [failed,setFailed]=useState(false);
    useEffect(()=>{
        if(!opened)return;
        const control=new AbortController();
        setText('');setFailed(false);
        axios.get<{text:string}>(url+'/content',{signal:control.signal}).then(({data})=>{
            if(!control.signal.aborted)setText(data.text);
        }).catch(()=>{if(!control.signal.aborted)setFailed(true);});
        return ()=>control.abort();
    },[opened,url]);
    return <div className="space-y-2">
        <Button variant="secondary" aria-expanded={opened} onClick={()=>{
            setText('');setFailed(false);setOpened(!opened);
        }}>{opened?'Close held report':'Open held report'}</Button>
        {opened && <p role="status" className="whitespace-pre-wrap">{failed?'AVA could not open the held report. Select Refresh reports and check its current status and your access.':text || 'Loading held report…'}</p>}
    </div>;
}

export default function ReportsPanel({named,admin,capabilities=[]}:ReportAccess) {
    const canReadCalls=capabilities.includes('calls.read');
    const canReadContent=capabilities.includes('calls.content');
    const canReadConfig=capabilities.includes('config.read');
    const [links,setLinks]=useState<Link[]>([]);
    const [groups,setGroups]=useState<Group[]>([]);
    const [rows,setRows]=useState<Row[]|null>(null);
    const [editor,setEditor]=useState<Editor|null>(null);
    const [cancel,setCancel]=useState<string|null>(null);
    const [revision,setRevision]=useState(0);
    const [error,setError]=useState('');
    const [notice,setNotice]=useState('');
    const [busy,setBusy]=useState(false);
    useEffect(()=>{
        if(!named)return;
        const control=new AbortController();
        const options={signal:control.signal};
        Promise.all([
            axios.get<Row[]>(reportsUrl,options),axios.get<Link[]>('/api/chat/me/links',options),
            admin?axios.get<Group[]>('/api/chat/groups',options):Promise.resolve({data:[] as Group[]}),
        ]).then(([r,l,g])=>{
            if(control.signal.aborted)return;
            if(!Array.isArray(r.data)||!Array.isArray(l.data)||!Array.isArray(g.data)) throw new Error();
            setRows(r.data);setLinks(l.data);setGroups(g.data);setError('');
        }).catch(()=>{if(!control.signal.aborted)setError('AVA could not load your schedules. Check your Admin connection and select Refresh reports.');});
        return ()=>control.abort();
    },[admin,named,revision]);
    if(!named) return <p>Use a named operator account to manage report schedules.</p>;

    const selected=links.find(link=>link.id===editor?.schedule.link_id);
    const matchingGroups=admin && selected ? groups.filter(g=>g.channel===selected.channel) : [];
    const kind=editor?.schedule.kind ?? 'scheduled';
    const selectedGroup=matchingGroups.find(g=>g.group_id===editor?.schedule.group_id);
    const countsOnly=!canReadContent || (!!editor?.schedule.group_id && selectedGroup?.audience!=='call_content');
    const alertAllowed=canReadConfig && !editor?.schedule.group_id;
    const invalidAgent=kind==='after_call' && !!editor?.schedule.agent?.trim() &&
        !/^[a-zA-Z0-9_-]{1,64}$/.test(editor.schedule.agent.trim());
    const invalidTime=kind==='scheduled'
        ? !editor?.schedule.weekdays.length || !editor.schedule.local_time
        : kind==='alert' && (!!editor?.schedule.quiet_start !== !!editor?.schedule.quiet_end ||
            (!!editor?.schedule.quiet_start && editor.schedule.quiet_start===editor.schedule.quiet_end));
    const change=(part:Partial<Schedule>)=>setEditor(current=>current && {...current,schedule:{...current.schedule,...part}});
    function open(row:Row|null) {
        setNotice('');setError('');setCancel(null);
        const schedule=row?{link_id:row.link_id,group_id:row.group_id,weekdays:[...(row.weekdays ?? defaultDays)],
            local_time:row.local_time||'18:00',kind:row.kind,agent:row.agent,outcome:row.outcome,
            quiet_start:row.quiet_start,quiet_end:row.quiet_end}:
            {link_id:links[0]?.id ?? '',group_id:null,local_time:'18:00',weekdays:[...defaultDays]};
        setEditor({row,schedule});
    }
    async function mutate(action:()=>Promise<unknown>,message:string) {
        if(busy)return;
        setBusy(true);setError('');setNotice('');
        try {
            await action();setEditor(null);setCancel(null);setNotice(message);setRevision(v=>v+1);
        } catch {
            setError('The report could not be updated. Refresh and check its current destination and status.');
        } finally {setBusy(false);}
    }
    function save() {
        if(!editor||!selected)return;
        const {row,schedule}=editor;
        const destination={link_id:schedule.link_id,group_id:schedule.group_id};
        let spec;
        if(kind==='after_call') {
            spec={...destination,kind,outcome:schedule.outcome||'all',agent:schedule.agent?.trim()||null};
        } else if(kind==='alert') {
            spec={...destination,kind,quiet_start:schedule.quiet_start||null,quiet_end:schedule.quiet_end||null};
        } else {
            spec={...destination,weekdays:schedule.weekdays,local_time:schedule.local_time};
        }
        void mutate(()=>row?axios.put(reportsUrl+'/'+row.handle,{version:row.version,paused:row.paused,schedule:spec}):
            axios.post(reportsUrl,spec),'Report schedule saved.');
    }
    return <section aria-label="My reports" className="space-y-4 rounded-lg border bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-lg font-semibold">My reports</h2>
            <Button variant="ghost" onClick={()=>setRevision(v=>v+1)}>Refresh reports</Button>
        </div>
        {error && <p role="alert">{error}</p>}
        {notice && <p role="status">{notice}</p>}
        {!error && rows===null && <p>Loading report schedules…</p>}
        {rows?.length===0 && <p>No chat reports.</p>}
        {!canReadCalls && <p>Call history access is required to create or send reports.</p>}
        {links.some(l=>l.channel==='slack' && l.report?.proactive===false) &&
            <p>Proactive Slack delivery is unavailable. An administrator can grant im:write and reinstall the app.</p>}
        {rows?.map(row=>{
            const url=reportsUrl+'/'+row.handle;
            const link=links.find(item=>item.id===row.link_id);
            const rowKind=row.kind ?? 'scheduled';
            const zone=link?.report?.timezone||'site time';
            const canOpenHeld=row.state==='held' && !row.paused && !row.group_id && canReadCalls &&
                (rowKind!=='alert' || canReadConfig) && row.channel==='whatsapp' &&
                link?.report?.mode==='WHATSAPP-BUSINESS' &&
                ['awaiting_customer','template_unavailable','customer_window_unverified'].includes(row.reason || '');
            const canSendNow=rowKind==='scheduled' || ['held','uncertain'].includes(row.state);
            return <div key={row.handle} className="space-y-2 border-t pt-3">
                <p className="font-medium">{reportNames[rowKind]} · {names[row.channel]} · {row.group_id || (link?'Direct chat with '+link.external_id:'Unavailable linked account')}</p>
                {rowKind==='scheduled' && <p>{row.weekdays.map(day=>days[day]).join(', ')} · {row.local_time} {zone}</p>}
                {rowKind==='after_call' && <p>{row.agent || 'All agents'} · {row.outcome==='failed'?'Failed calls':row.outcome==='transferred'?'Transferred calls':'All outcomes'}</p>}
                {rowKind==='alert' && <p>{row.quiet_start && row.quiet_end ? 'Quiet hours '+row.quiet_start+'–'+row.quiet_end+' '+zone : 'No quiet hours'}</p>}
                <p className="capitalize">{deliveryState(row)}</p>
                {canOpenHeld && <HeldReport key={[row.handle,row.version,revision,canReadContent,canReadConfig].join('/')} url={url}/>}
                <div className="flex flex-wrap gap-2">
                    <Button variant="secondary" disabled={busy || !link || !canReadCalls} onClick={()=>open(row)}>Edit</Button>
                    <Button variant="secondary" disabled={busy || (row.paused && (!link || !canReadCalls || (rowKind==='alert' && !canReadConfig)))} onClick={()=>void mutate(()=>axios.put(url,{version:row.version,paused:!row.paused}),'Report updated.')}>{row.paused?'Resume':'Pause'}</Button>
                    {canSendNow && <Button variant="secondary" disabled={busy || row.paused || !link || !canReadCalls || (rowKind==='alert' && !canReadConfig) || ['claimed','attempted'].includes(row.state)}
                        onClick={()=>void mutate(()=>axios.post(url+'/send'),'Report queued for delivery.')}>Send now</Button>}
                    {cancel===row.handle ? <>
                        <Button variant="danger" disabled={busy} onClick={()=>void mutate(()=>axios.delete(url,{params:{version:row.version}}),'Report canceled.')}>Confirm cancellation</Button>
                        <Button variant="ghost" disabled={busy} onClick={()=>setCancel(null)}>Keep report</Button>
                    </>:<Button variant="ghost" disabled={busy} onClick={()=>setCancel(row.handle)}>Cancel report</Button>}
                </div>
            </div>;
        })}
        {canReadCalls && rows!==null && !links.length && <p>Link a chat account to schedule a report.</p>}
        {canReadCalls && links.length>0 && !editor && <Button onClick={()=>open(null)}>Schedule report</Button>}
        {canReadCalls && editor && <div className="space-y-3 border-t pt-4">
            <h3 className="font-medium">{editor.row?'Edit report':'New report'}</h3>
            <Field help="Choose which report or alert this schedule delivers." label="Report type"><Select value={kind} onChange={e=>change({kind:e.target.value as Kind})}>
                {(Object.keys(reportNames) as Kind[]).filter(k=>k!=='alert' || alertAllowed || k===kind).map(k=><option key={k} value={k}>{reportNames[k]}</option>)}
            </Select></Field>
            <Field help="Linked chat account that owns this report delivery." label="Linked account"><Select disabled={!!editor.row} value={editor.schedule.link_id} onChange={e=>change({link_id:e.target.value,group_id:null})}>
                {!selected && <option value="">Choose a current link</option>}
                {links.map(l=><option key={l.id} value={l.id}>{names[l.channel]} · {l.external_id}</option>)}</Select></Field>
            {kind!=='alert' && matchingGroups.length>0 && <Field help="Approved group destination, or your direct chat. The selected group audience limits delivered content." label="Approved group"><Select disabled={!!editor.row} value={editor.schedule.group_id||''}
                onChange={e=>change({group_id:e.target.value||null})}><option value="">My direct chat</option>
                {matchingGroups.map(g=><option key={g.group_id} value={g.group_id}>{g.group_id} · {g.audience==='counts'?'Counts only':'Call content'}</option>)}</Select></Field>}
            {kind==='after_call' && countsOnly && <p>This destination receives counts only.</p>}
            {kind==='after_call' && <>
                <Field help="Restrict this report to one agent slug; leave blank to include all agents." label="Agent filter" hint="Enter an agent slug, or leave blank for all agents.">
                    <TextInput value={editor.schedule.agent||''} onChange={e=>change({agent:e.target.value})}/></Field>
                <Field help="Restrict after-call reports to the selected result." label="Call outcome"><Select value={editor.schedule.outcome||'all'} onChange={e=>change({outcome:e.target.value as Outcome})}>
                    <option value="all">All outcomes</option><option value="failed">Failed</option><option value="transferred">Transferred</option>
                </Select></Field>
            </>}
            {kind==='alert' && <fieldset className="space-y-2"><legend>Optional quiet hours · {selected?.report?.timezone||'site time'}</legend>
                <Field help="Local start time for pausing alert delivery in the displayed time zone." label="Quiet hours start"><TextInput type="time" value={editor.schedule.quiet_start||''}
                    onChange={e=>change({quiet_start:e.target.value})}/></Field>
                <Field help="Local end time for resuming alert delivery in the displayed time zone." label="Quiet hours end"><TextInput type="time" value={editor.schedule.quiet_end||''}
                    onChange={e=>change({quiet_end:e.target.value})}/></Field>
            </fieldset>}
            {kind==='scheduled' && <><fieldset className="flex flex-wrap gap-3"><legend>Delivery days</legend>{days.map((name,day)=>
                <div key={name} className="flex items-center gap-1"><label key={name} className="flex items-center gap-1"><Toggle role="checkbox" checked={editor.schedule.weekdays.includes(day)}
                    onChange={e=>change({weekdays:e.target.checked?[...editor.schedule.weekdays,day].sort():editor.schedule.weekdays.filter(v=>v!==day)})}/>{name}</label><HelpTooltip content="Choose this weekday for scheduled report delivery."/></div>)}</fieldset>
            <Field help="Local time to send this report on the selected weekdays." label="Local delivery time" hint={'Installation time zone · '+(selected?.report?.timezone||'site time')}>
                <TextInput type="time" value={editor.schedule.local_time} onChange={e=>change({local_time:e.target.value})}/></Field></>}
            {selected?.report?.mode==='WHATSAPP-BUSINESS' && <p>After 24 hours without an incoming customer message, WhatsApp requires an approved notification template. {selected.report.template_verified?'The configured template has been verified.':'Template delivery has not yet been verified. Unavailable deliveries are held.'}</p>}
            <div className="flex gap-2"><Button disabled={busy||!selected||invalidAgent||invalidTime||(kind==='alert'&&!alertAllowed)||!!(editor.schedule.group_id&&!matchingGroups.some(g=>g.group_id===editor.schedule.group_id))} onClick={save}>Save schedule</Button>
                <Button variant="secondary" disabled={busy} onClick={()=>setEditor(null)}>Discard changes</Button></div>
        </div>}
    </section>;
}
