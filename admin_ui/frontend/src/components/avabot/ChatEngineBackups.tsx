import axios from 'axios';
import {useEffect,useState} from 'react';
import {Button} from '../ui';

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
        <p>AVA requires a current check that the configured destination can serve calls. Configuration and credential checks alone are insufficient. Unsupported checks leave routing unchanged.</p>
        {error&&<p role="alert">{error}</p>}
        {status&&<p role="status">{status}</p>}
        {data&&<>
            <label className="block">Default backup engine
                <select className="ml-2 rounded border bg-background p-2" aria-label="Default backup engine" disabled={busy}
                    value={data.default??''} onChange={event=>setData({...data,default:event.target.value||null})}>
                    <option value="">No default backup</option>
                    {data.engines.map(engine=><option key={engine} value={engine}>{engine}</option>)}
                </select>
            </label>
            {data.agents.map(agent=><label className="block" key={agent}>Backup engine for {agent}
                <select className="ml-2 rounded border bg-background p-2" aria-label={'Backup engine for '+agent} disabled={busy}
                    value={data.overrides[agent]??''} onChange={event=>{
                        const overrides={...data.overrides};
                        if(event.target.value)overrides[agent]=event.target.value;else delete overrides[agent];
                        setData({...data,overrides});
                    }}>
                    <option value="">Use default backup</option>
                    {data.engines.map(engine=><option key={engine} value={engine}>{engine}</option>)}
                </select>
            </label>)}
            <Button variant="secondary" disabled={busy} onClick={()=>void save()}>Save backup engines</Button>
            <p>To restore an engine change, ask AVA in your linked direct chat using its revision. Any administrator with configuration approval can review the switch back. Later edits require a fresh review.</p>
            {data.switch_revisions.map(rev=><p key={rev}>Switch back engine change revision {rev}</p>)}
            <p>Run a session check for each destination before switching or switching back. Checks use the configured model without sending caller data or generating a response. A successful receipt lasts five minutes. Supported checks: local models and OpenAI Realtime; other engines currently refuse safely.</p>
            {data.engines.map(engine=><Button key={engine} variant="secondary" disabled={busy} onClick={()=>void check(engine)}>Check engine {engine}</Button>)}
            <a className="underline" href="/changes">Open Change History</a>
        </>}
        <Button variant="secondary" disabled={busy} onClick={()=>{setData(null);setStatus('');setRevision(value=>value+1);}}>Refresh backup engines</Button>
    </section>;
}
