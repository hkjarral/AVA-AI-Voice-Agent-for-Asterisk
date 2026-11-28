import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import {useEffect,useState} from 'react';
import {Button,Select} from '../ui';

type Backups={default:string|null;overrides:Record<string,string>;version:number;engines:string[];agents:string[];switch_revisions:number[]};
const url='/api/chat/actions/backups';

export default function ChatEngineBackups(){
    const [data,setData]=useState<Backups|null>(null);
    const [error,setError]=useState('');
    const [status,setStatus]=useState('');
    const [busy,setBusy]=useState(false);
    const [revision,setRevision]=useState(0);
    useEffect(()=>{
        const controller=new AbortController();
        axios.get<Backups>(url,{signal:controller.signal}).then(({data})=>{
            if(!controller.signal.aborted){
                if(!Array.isArray(data.engines)||!Array.isArray(data.agents)) throw new Error('Unavailable');
                setData(data);setError('');
            }
        }).catch(()=>{if(!controller.signal.aborted)setError('Unable to read backup engines. Refresh backup engines to try again.');});
        return ()=>controller.abort();
    },[revision]);
    async function save(){
        if(!data||busy)return;
        setBusy(true);setStatus('');
        try{
            const reply=await axios.put<Backups>(url,{default:data.default,overrides:data.overrides,expected:data.version});
            setData(reply.data);setStatus('Backup engines saved.');setError('');
        }catch{setData(null);setError('The backup change could not be confirmed. Refresh backup engines before editing again.');}
        finally{setBusy(false);}
    }
    async function check(engine:string){
        if(busy)return;
        setBusy(true);setStatus('');
        try{
            const reply=await axios.post<{serviceable:boolean;message:string}>('/api/chat/actions/engine-check/'+encodeURIComponent(engine));
            setStatus(reply.data.message);setError('');
        }catch{setError('The engine check could not be confirmed. Check Providers and retry.');}
        finally{setBusy(false);}
    }
    return <section className="space-y-3 rounded-lg border bg-card p-4" aria-labelledby="chat-engine-backups">
        <h3 className="font-semibold" id="chat-engine-backups">Backup engines</h3>
        <p>Choose a backup before asking AVA to switch engines. An agent override takes priority over the default. The confirmation card names every affected agent and destination.</p>
        <p>When you ask to switch, AVA checks each configured backup before showing the review. You do not need to run a check here first. The card explains what passed; a key or account check does not prove that a call or the selected model will work.</p>
        {error&&<p role="alert">{error}</p>}
        {status&&<p role="status">{status}</p>}
        {data&&<>
            <div className="flex items-center gap-1"><label className="block">Default backup engine
                <Select className="ml-2" aria-label="Default backup engine" disabled={busy}
                    value={data.default??''} onChange={event=>setData({...data,default:event.target.value||null})}>
                    <option value="">No default backup</option>
                    {data.engines.map(engine=><option key={engine} value={engine}>{engine}</option>)}
                </Select>
            </label><HelpTooltip content="Fallback engine used when an agent has no specific backup."/></div>
            {data.agents.map(agent=><div key={agent} className="flex items-center gap-1"><label className="block" key={agent}>Backup engine for {agent}
                <Select className="ml-2" aria-label={'Backup engine for '+agent} disabled={busy}
                    value={data.overrides[agent]??''} onChange={event=>{
                        const overrides={...data.overrides};
                        if(event.target.value)overrides[agent]=event.target.value;else delete overrides[agent];
                        setData({...data,overrides});
                    }}>
                    <option value="">Use default backup</option>
                    {data.engines.map(engine=><option key={engine} value={engine}>{engine}</option>)}
                </Select>
            </label><HelpTooltip content="Backup for this agent; overrides the default backup engine."/></div>)}
            <Button variant="secondary" disabled={busy} onClick={()=>void save()}>Save backup engines</Button>
            <p>To restore an engine change, ask AVA in your linked direct chat using its revision. Any administrator with configuration approval can review the switch back. Later edits require a fresh review.</p>
            {data.switch_revisions.map(rev=><p key={rev}>Switch back engine change revision {rev}</p>)}
            <p>These optional checks use no caller content and generate no answer. Local AI checks its model status; OpenAI Realtime normally opens the configured model’s session. Deepgram, Google, ElevenLabs and xAI use their normal account or key checks. Complete pipelines and unrecognised provider kinds cannot yet be checked. AVA repeats the check when preparing a switch or switch back.</p>
            {data.engines.map(engine=><Button key={engine} variant="secondary" disabled={busy} onClick={()=>void check(engine)}>Check engine {engine}</Button>)}
            <a className="underline" href="/changes">Open Change History</a>
        </>}
        <Button variant="secondary" disabled={busy} onClick={()=>{setData(null);setStatus('');setRevision(value=>value+1);}}>Refresh backup engines</Button>
    </section>;
}
