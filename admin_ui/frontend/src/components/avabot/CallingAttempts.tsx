import axios from 'axios';
import {useEffect,useState} from 'react';
import {Button} from '../ui';

type Attempt={job_id:string;state:string;outcome:string;created:number;result:{kind:'card';card:{fields:[string,string][]}}|null};
function detailsLink(value:string){
    return /^\/history\?id=[a-fA-F0-9-]{36}$/.test(value)||/^https?:\/\/[^\s]+\/history\?id=[a-fA-F0-9-]{36}$/.test(value);
}

export default function CallingAttempts(){
    const [attempts,setAttempts]=useState<Attempt[]|null>(null);
    const [error,setError]=useState('');
    const [revision,setRevision]=useState(0);
    useEffect(()=>{
        const controller=new AbortController();
        axios.get<{attempts:Attempt[]}>('/api/chat/calling/attempts',{signal:controller.signal}).then(({data})=>{
            if(!Array.isArray(data.attempts))throw new Error('Unavailable');
            if(!controller.signal.aborted){setAttempts(data.attempts);setError('');}
        }).catch(()=>{if(!controller.signal.aborted){setAttempts(null);setError('AVA could not read call attempts. Refresh attempts and check Call History before requesting another call.');}});
        return()=>controller.abort();
    },[revision]);
    return <section className="space-y-3 rounded-lg border bg-card p-4" aria-labelledby="calling-attempts-title">
        <h2 id="calling-attempts-title" className="text-lg font-semibold">Recent call attempts</h2>
        <p>Unknown means AVA could not confirm the outcome. Refresh the recorded result and check Call History before taking further action. Refreshing never places a call.</p>
        {error&&<p role="alert">{error}</p>}
        {attempts?.length===0&&<p>No calls requested from chat.</p>}
        {attempts===null&&!error&&<p role="status">Loading call attempts…</p>}
        {attempts?.map(attempt=><article className="space-y-2 rounded border p-3" key={attempt.job_id}>
            <p className="font-medium">{attempt.state.replace(/_/g,' ')} · {attempt.outcome.replace(/_/g,' ')} · {new Date(attempt.created*1000).toLocaleString()}</p>
            {attempt.result?<dl className="space-y-2">{attempt.result.card.fields.map(([label,value],index)=><div key={index}>
                <dt className="text-sm font-medium">{label}</dt><dd className="break-words whitespace-pre-wrap">{label==='Call details'&&detailsLink(value)?<a className="underline" href={value}>Open authorized call details</a>:value}</dd>
            </div>)}</dl>:<p>The recorded result is not available yet.</p>}
        </article>)}
        <Button variant="secondary" onClick={()=>setRevision(value=>value+1)}>Refresh attempts</Button>
    </section>;
}
