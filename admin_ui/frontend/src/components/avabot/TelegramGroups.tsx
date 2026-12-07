import ExternalSetupGuide from './ExternalSetupGuide';
import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Field, Select, TextInput } from '../ui';
import { allowPendingGroup, updateGroup, whatsappGroups, type ChatGroup, type PickableGroup } from '../../api/avaBotOnboarding';

type Group = ChatGroup;

function telegramGroupInput(value:string) {
    // Private supergroup message links contain the positive MTProto channel ID.
    const link=/^https:\/\/t\.me\/c\/([1-9]\d{0,11})\/[1-9]\d*(?:\/[1-9]\d*)?$/.exec(value);
    if(!link) return value;
    const id=Number(link[1]);
    return id<=997852516352 ? String(-(1000000000000+id)) : value;
}

const NAMES={telegram:'Telegram',slack:'Slack',whatsapp:'WhatsApp'} as const;
const GUIDES={telegram:['Add AVA to a Telegram group','Allow a Telegram group'],slack:['Add AVA to a Slack channel','Allow a Slack channel'],whatsapp:['Pick WhatsApp groups']} as const;

export default function TelegramGroups({epoch,channel="telegram",username}: {epoch:number;channel?:"telegram"|"slack"|"whatsapp";username?:string|null}) {
    const name=NAMES[channel];
    const [pickable,setPickable]=useState<PickableGroup[]|null>(null);
    const [groups,setGroups]=useState<Group[] | null>(null);
    const [id,setId]=useState('');
    const [audience,setAudience]=useState<Group['audience']>('counts');
    const [removal,setRemoval]=useState<string | null>(null);
    // The manual ID form is a fallback for groups joined before automatic approval.
    const [manual,setManual]=useState(false);
    const [busy,setBusy]=useState(false);
    const [error,setError]=useState('');
    const request=useRef(0);
    const reload=useCallback(async()=>{
        const version=++request.current;
        try {
            const {data}=await axios.get<Group[]>('/api/chat/groups');
            if (version===request.current) {setGroups(data.filter(row=>row.channel===channel));setError('');}
        } catch {if(version===request.current) setError('Could not load '+name+' groups. Reopen the Channels tab to reload the list.');}
    },[channel,name]);
    useEffect(()=>{void reload();return ()=>{request.current++;};},[reload]);
    async function change(remove?:string, pick?:string) {
        setBusy(true);setError('');
        try {
            if (remove) {await axios.delete('/api/chat/groups/'+channel+'/'+encodeURIComponent(remove),{params:{expected_epoch:epoch}}); setRemoval(null);}
            else {await axios.put('/api/chat/groups',{channel,group_id:pick ?? id,audience:pick ? 'counts' : audience,expected_epoch:epoch});if(!pick){setId('');setAudience('counts');}}
            await reload();
        } catch {setError('Could not update this '+name+' group. Reopen Channels, check the connected installation and group ID, then retry.');}
        finally {setBusy(false);}
    }
    async function edit(row:Group, task:()=>Promise<unknown>) {
        setBusy(true);setError('');
        try {await task();await reload();}
        catch {setError('Could not update '+(row.title||row.group_id)+'. Reload Channels and try again.');}
        finally {setBusy(false);}
    }
    async function loadPickable() {
        setError('');
        try {setPickable(await whatsappGroups());}
        catch {setError('Could not list the groups on this WhatsApp number. Check that WhatsApp is connected, then try again.');}
    }
    const pending=groups?.filter(g=>g.state==='pending') ?? [];
    const active=groups?.filter(g=>g.state!=='pending') ?? null;
    return <section aria-label={'Allowed '+name+' groups'} className="space-y-3 rounded-lg border bg-card p-4">
        <h2 className="flex items-center gap-1 text-base font-semibold">Allowed {name} groups<HelpTooltip ariaLabel={'About '+name+' groups'} content="Group members can see replies sent there. Counts-only groups receive aggregate call and health information."/></h2>
        {channel==='telegram' && username && <ol aria-label="Add AVA to a Telegram group" className="list-decimal space-y-1 pl-5 text-sm">
            <li>Add @{username} to the group.</li>
            <li>In <a className="text-brand-text underline" href="https://t.me/BotFather" target="_blank" rel="noreferrer">BotFather</a> send /setprivacy → Disable for @{username}, or make AVA a group admin.</li>
        </ol>}
        {GUIDES[channel].map(title=><ExternalSetupGuide key={title} optional title={title}/>)}
        {error && <p role="alert">{error}</p>}
        {pending.length > 0 && <div className="space-y-2 rounded-md border border-brand-text/30 bg-brand-muted p-3">
            <h3 className="text-sm font-semibold">Waiting for your approval</h3>
            <ul className="space-y-2">{pending.map(g=><li key={g.group_id} className="flex flex-wrap items-center gap-3 text-sm">
                <span>{g.title || g.group_id}{g.added_by_name ? ' · added by '+g.added_by_name : ''}</span>
                <Button size="sm" disabled={busy} onClick={()=>void edit(g,()=>allowPendingGroup(g,'counts'))}>Allow {g.title || g.group_id}</Button>
                <Button size="sm" variant="secondary" disabled={busy} onClick={()=>void change(g.group_id)}>Remove {g.title || g.group_id}</Button>
            </li>)}</ul>
        </div>}
        {active?.length === 0 && <p>No {name} groups allowed.</p>}
        <ul className="space-y-2">{active?.map(g=><li key={g.group_id} className="flex flex-wrap items-center gap-3">
            <span>{g.title ? g.title+' · ' : ''}{g.group_id} · {g.audience==='counts'?'Counts only':'Call content'}</span>
            {g.state==='active' && <>
                <Select aria-label={'Audience for '+(g.title||g.group_id)} className="w-auto" value={g.audience} disabled={busy}
                    onChange={e=>void edit(g,()=>updateGroup(g,{audience:e.target.value as Group['audience']}))}>
                    <option value="counts">Counts only</option><option value="call_content">Call content</option></Select>
                <Select aria-label={'Replies in '+(g.title||g.group_id)} className="w-auto" value={g.reply_mode ?? 'always'} disabled={busy}
                    onChange={e=>void edit(g,()=>updateGroup(g,{reply_mode:e.target.value as 'always'|'addressed'}))}>
                    <option value="always">Answers every message</option><option value="addressed">Only when mentioned</option></Select>
                <HelpTooltip ariaLabel={'Help for '+(g.title||g.group_id)+' settings'} content="Audience sets what AVA may share with everyone in the group. Only when mentioned keeps AVA quiet unless someone addresses it."/>
            </>}
            {channel!=='whatsapp' && <Button variant="ghost" onClick={()=>{setId(g.group_id);setAudience(g.audience);setManual(true);}}>Edit {g.group_id}</Button>}
            {removal===g.group_id ? <><Button variant="secondary" disabled={busy} onClick={()=>void change(g.group_id)}>Confirm removal</Button>
                <Button variant="ghost" disabled={busy} onClick={()=>setRemoval(null)}>Cancel</Button></> :
                <Button variant="secondary" onClick={()=>setRemoval(g.group_id)}>Remove {g.group_id}</Button>}
        </li>)}</ul>
        {channel==='whatsapp' ? <div className="space-y-2">
            <Button variant="secondary" onClick={()=>void loadPickable()}>{pickable ? 'Refresh WhatsApp groups' : 'Pick WhatsApp groups'}</Button>
            {pickable?.length === 0 && <p className="text-sm text-muted-foreground">This number is not in any group yet.</p>}
            <ul className="space-y-1">{pickable?.filter(p=>!groups?.some(g=>g.group_id===p.group_id)).map(p=><li key={p.group_id} className="flex flex-wrap items-center gap-3 text-sm">
                <span>{p.title || p.group_id}{p.members != null ? ' · '+p.members+' members' : ''}</span>
                <Button size="sm" disabled={busy} onClick={()=>void change(undefined,p.group_id)}>Add {p.title || p.group_id}</Button>
            </li>)}</ul>
        </div> : !manual ? <p className="text-xs text-muted-foreground">Joined a group before this update?{' '}
            <button type="button" className="text-brand-text underline" onClick={()=>setManual(true)}>Add it by ID</button></p> : <>
        <Field label={name+' group ID'} help={channel==='telegram'?'Paste a private supergroup message link or the numeric chat ID, including its initial minus sign.':'Enter the Slack channel ID.'}>
            <TextInput value={id} onChange={e=>setId(channel==='telegram'?telegramGroupInput(e.target.value.trim()):e.target.value.trim())}/></Field>
        <Field label="Group audience" help="Call content can be shared with everyone in this group, subject to the linked account's permissions.">
            <Select value={audience} onChange={e=>setAudience(e.target.value as Group['audience'])}>
                <option value="counts">Counts only</option><option value="call_content">Call content</option>
            </Select></Field>
        <Button disabled={busy || !(channel==='telegram'?/^-[1-9][0-9]{0,18}$/:/^[CG][A-Z0-9]{2,40}$/).test(id)} onClick={()=>void change()}>Save group</Button>
        </>}
    </section>;
}
