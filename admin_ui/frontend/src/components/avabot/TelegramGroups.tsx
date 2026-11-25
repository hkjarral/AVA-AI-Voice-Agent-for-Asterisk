import ExternalSetupGuide from './ExternalSetupGuide';
import axios from 'axios';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Button, Field, Select, TextInput } from '../ui';

type Group = {group_id:string; channel:string; audience:'counts'|'call_content'};

function telegramGroupInput(value:string) {
    // Private supergroup message links contain the positive MTProto channel ID.
    const link=/^https:\/\/t\.me\/c\/([1-9]\d{0,11})\/[1-9]\d*(?:\/[1-9]\d*)?$/.exec(value);
    if(!link) return value;
    const id=Number(link[1]);
    return id<=997852516352 ? String(-(1000000000000+id)) : value;
}

export default function TelegramGroups({epoch,channel="telegram"}: {epoch:number;channel?:"telegram"|"slack"}) {
    const name=channel==="slack"?"Slack":"Telegram";
    const [groups,setGroups]=useState<Group[] | null>(null);
    const [id,setId]=useState('');
    const [audience,setAudience]=useState<Group['audience']>('counts');
    const [removal,setRemoval]=useState<string | null>(null);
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
    async function change(remove?:string) {
        setBusy(true);setError('');
        try {
            if (remove) {await axios.delete('/api/chat/groups/'+channel+'/'+encodeURIComponent(remove),{params:{expected_epoch:epoch}}); setRemoval(null);}
            else {await axios.put('/api/chat/groups',{channel,group_id:id,audience,expected_epoch:epoch});setId('');setAudience('counts');}
            await reload();
        } catch {setError('Could not update this '+name+' group. Reopen Channels, check the connected installation and group ID, then retry.');}
        finally {setBusy(false);}
    }
    return <section aria-label={'Allowed '+name+' groups'} className="space-y-3 rounded-lg border bg-card p-4">
        <h2 className="text-lg font-semibold">Allowed {name} groups</h2>
        <p className="text-sm text-muted-foreground">Group members can see replies sent there. Counts-only groups receive aggregate call and health information.</p>
        <ExternalSetupGuide title={channel==='telegram'?'Allow a Telegram group':'Allow a Slack channel'}/>
        {error && <p role="alert">{error}</p>}
        {groups?.length === 0 && <p>No {name} groups allowed.</p>}
        <ul>{groups?.map(g=><li key={g.group_id} className="flex flex-wrap items-center gap-3">
            <span>{g.group_id} · {g.audience==='counts'?'Counts only':'Call content'}</span>
            <Button variant="ghost" onClick={()=>{setId(g.group_id);setAudience(g.audience);}}>Edit {g.group_id}</Button>
            {removal===g.group_id ? <><Button variant="secondary" disabled={busy} onClick={()=>void change(g.group_id)}>Confirm removal</Button>
                <Button variant="ghost" disabled={busy} onClick={()=>setRemoval(null)}>Cancel</Button></> :
                <Button variant="secondary" onClick={()=>setRemoval(g.group_id)}>Remove {g.group_id}</Button>}
        </li>)}</ul>
        <Field label={name+' group ID'} help={channel==='telegram'?'Paste a private supergroup message link or the numeric chat ID, including its initial minus sign.':'Enter the Slack channel ID.'}>
            <TextInput value={id} onChange={e=>setId(channel==='telegram'?telegramGroupInput(e.target.value.trim()):e.target.value.trim())}/></Field>
        <Field label="Group audience" help="Call content can be shared with everyone in this group, subject to the linked account's permissions.">
            <Select value={audience} onChange={e=>setAudience(e.target.value as Group['audience'])}>
                <option value="counts">Counts only</option><option value="call_content">Call content</option>
            </Select></Field>
        <Button disabled={busy || !(channel==='telegram'?/^-[1-9][0-9]{0,18}$/:/^[CG][A-Z0-9]{2,40}$/).test(id)} onClick={()=>void change()}>Save group</Button>
    </section>;
}
