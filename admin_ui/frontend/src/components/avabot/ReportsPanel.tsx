import axios from 'axios';
import {useEffect, useState} from 'react';
import {Button, Field, Select, TextInput, Toggle} from '../ui';

const reportsUrl='/api/chat/me/reports';
const days=['Mon','Tue','Wed','Thu','Fri','Sat','Sun'];
const names={telegram:'Telegram',slack:'Slack',whatsapp:'WhatsApp'} as const;
type Channel=keyof typeof names;
type Link={id:string;channel:Channel;external_id:string;report?:{timezone:string;proactive:boolean;mode:string|null;template_verified:boolean}};
type Group={channel:Channel;group_id:string;audience:string};
type Schedule={link_id:string;group_id:string|null;weekdays:number[];local_time:string};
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

export default function ReportsPanel({named,admin}:{named:boolean;admin:boolean}) {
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
        }).catch(()=>{if(!control.signal.aborted)setError('Could not load report schedules.');});
        return ()=>control.abort();
    },[admin,named,revision]);
    if(!named) return <p>Use a named operator account to manage report schedules.</p>;

    const selected=links.find(link=>link.id===editor?.schedule.link_id);
    const matchingGroups=admin && selected ? groups.filter(g=>g.channel===selected.channel) : [];
    const change=(part:Partial<Schedule>)=>setEditor(current=>current && {...current,schedule:{...current.schedule,...part}});
    function open(row:Row|null) {
        setNotice('');setError('');setCancel(null);
        const schedule=row?{link_id:row.link_id,group_id:row.group_id,weekdays:[...row.weekdays],local_time:row.local_time}:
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
        void mutate(()=>row?axios.put(reportsUrl+'/'+row.handle,{version:row.version,paused:row.paused,schedule}):
            axios.post(reportsUrl,schedule),'Report schedule saved.');
    }
    return <section aria-label="My reports" className="space-y-4 rounded-lg border bg-card p-4">
        <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-lg font-semibold">My reports</h2>
            <Button variant="ghost" onClick={()=>setRevision(v=>v+1)}>Refresh reports</Button>
        </div>
        {error && <p role="alert">{error}</p>}
        {notice && <p role="status">{notice}</p>}
        {!error && rows===null && <p>Loading report schedules…</p>}
        {rows?.length===0 && <p>No scheduled chat reports.</p>}
        {links.some(l=>l.channel==='slack' && l.report?.proactive===false) &&
            <p>Proactive Slack delivery is unavailable. An administrator can grant im:write and reinstall the app.</p>}
        {rows?.map(row=>{
            const url=reportsUrl+'/'+row.handle;
            const link=links.find(item=>item.id===row.link_id);
            return <div key={row.handle} className="space-y-2 border-t pt-3">
                <p className="font-medium">Daily call summary · {names[row.channel]} · {row.group_id || (link?'Direct chat with '+link.external_id:'Unavailable linked account')}</p>
                <p>{row.weekdays.map(day=>days[day]).join(', ')} · {row.local_time} {link?.report?.timezone||'site time'}</p>
                <p className="capitalize">{deliveryState(row)}</p>
                <div className="flex flex-wrap gap-2">
                    <Button variant="secondary" disabled={busy || !links.length} onClick={()=>open(row)}>Edit</Button>
                    <Button variant="secondary" disabled={busy || (!link && row.paused)} onClick={()=>void mutate(()=>axios.put(url,{version:row.version,paused:!row.paused}),'Report updated.')}>{row.paused?'Resume':'Pause'}</Button>
                    <Button variant="secondary" disabled={busy || row.paused || !link || ['claimed','attempted'].includes(row.state)}
                        onClick={()=>void mutate(()=>axios.post(url+'/send'),'Report queued for delivery.')}>Send now</Button>
                    {cancel===row.handle ? <>
                        <Button variant="danger" disabled={busy} onClick={()=>void mutate(()=>axios.delete(url,{params:{version:row.version}}),'Report canceled.')}>Confirm cancellation</Button>
                        <Button variant="ghost" disabled={busy} onClick={()=>setCancel(null)}>Keep report</Button>
                    </>:<Button variant="ghost" disabled={busy} onClick={()=>setCancel(row.handle)}>Cancel report</Button>}
                </div>
            </div>;
        })}
        {rows!==null && !links.length && <p>Link a chat account to schedule a report.</p>}
        {links.length>0 && !editor && <Button onClick={()=>open(null)}>Schedule report</Button>}
        {editor && <div className="space-y-3 border-t pt-4">
            <h3 className="font-medium">{editor.row?'Edit daily call summary':'Schedule daily call summary'}</h3>
            <Field label="Linked account"><Select value={editor.schedule.link_id} onChange={e=>change({link_id:e.target.value,group_id:null})}>
                {!selected && <option value="">Choose a current link</option>}
                {links.map(l=><option key={l.id} value={l.id}>{names[l.channel]} · {l.external_id}</option>)}</Select></Field>
            {matchingGroups.length>0 && <Field label="Approved group"><Select value={editor.schedule.group_id||''}
                onChange={e=>change({group_id:e.target.value||null})}><option value="">My direct chat</option>
                {matchingGroups.map(g=><option key={g.group_id} value={g.group_id}>{g.group_id} · {g.audience==='counts'?'Counts only':'Call content'}</option>)}</Select></Field>}
            <fieldset className="flex flex-wrap gap-3"><legend>Delivery days</legend>{days.map((name,day)=>
                <label key={name} className="flex items-center gap-1"><Toggle role="checkbox" checked={editor.schedule.weekdays.includes(day)}
                    onChange={e=>change({weekdays:e.target.checked?[...editor.schedule.weekdays,day].sort():editor.schedule.weekdays.filter(v=>v!==day)})}/>{name}</label>)}</fieldset>
            <Field label="Local delivery time" hint={'Installation time zone · '+(selected?.report?.timezone||'site time')}>
                <TextInput type="time" value={editor.schedule.local_time} onChange={e=>change({local_time:e.target.value})}/></Field>
            {selected?.report?.mode==='WHATSAPP-BUSINESS' && <p>After 24 hours without an incoming customer message, WhatsApp requires an approved notification template. {selected.report.template_verified?'The configured template has been verified.':'Template delivery has not yet been verified. Unavailable deliveries are held.'}</p>}
            <div className="flex gap-2"><Button disabled={busy||!selected||!editor.schedule.weekdays.length||!editor.schedule.local_time||!!(editor.schedule.group_id&&!matchingGroups.some(g=>g.group_id===editor.schedule.group_id))} onClick={save}>Save schedule</Button>
                <Button variant="secondary" disabled={busy} onClick={()=>setEditor(null)}>Discard changes</Button></div>
        </div>}
    </section>;
}
