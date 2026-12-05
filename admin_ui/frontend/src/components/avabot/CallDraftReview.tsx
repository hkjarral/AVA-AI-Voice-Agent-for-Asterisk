import HelpTooltip from '../ui/HelpTooltip';
import axios from 'axios';
import {useEffect,useRef,useState} from 'react';
import {Button,Toggle} from '../ui';

type Draft={job_id:string;version:number;content_hash:string;number:string;recipient:string;message:string;
    greeting:string;prompt:string;extra_instruction?:string;prompt_source:'agent_saved'|'operator';fixed_boundary:string;agent_slug:string;
    tools:string[];authored_by:{id:string;name:string};created:number;expires:number};
type Result={kind:'card';card:{fields:[string,string][]}};

export default function CallDraftReview({draftId}:{draftId:string}){
    const [draft,setDraft]=useState<Draft|null>(null);
    const [error,setError]=useState('');
    const [reviewed,setReviewed]=useState(false);
    const [busy,setBusy]=useState(false);
    const [result,setResult]=useState<Result|null>(null);
    const [revision,setRevision]=useState(0);
    const [now,setNow]=useState(Date.now()/1000);
    const writing=useRef(false);
    const url='/api/chat/calling/drafts/'+encodeURIComponent(draftId);
    useEffect(()=>{
        const controller=new AbortController();
        setDraft(null);setReviewed(false);setResult(null);setError('');
        axios.get<Draft>(url,{signal:controller.signal}).then(({data})=>{
            if(data.job_id!==draftId||typeof data.prompt!=='string'||typeof data.version!=='number'||
               !/^[a-f0-9]{64}$/.test(data.content_hash)||!Array.isArray(data.tools))throw new Error('Unavailable');
            if(!controller.signal.aborted)setDraft(data);
        }).catch(()=>{if(!controller.signal.aborted)setError('This draft is unavailable. Sign in with its original linked account, or request a fresh review from that account.');});
        return()=>controller.abort();
    },[url,draftId,revision]);
    useEffect(()=>{const timer=window.setInterval(()=>setNow(Date.now()/1000),1000);return()=>window.clearInterval(timer);},[]);
    const expired=draft!==null&&now>=draft.expires;
    async function approve(){
        if(!draft||!reviewed||expired||writing.current||result)return;
        writing.current=true;setBusy(true);setError('');
        try{
            const {data}=await axios.post<Result>(url+'/approve',{version:draft.version,content_hash:draft.content_hash});
            if(data.kind!=='card'||!Array.isArray(data.card?.fields))throw new Error('Unconfirmed result');
            setResult(data);setReviewed(false);
        }catch(problem){
            const status=(problem as {response?:{status?:number}})?.response?.status;
            setDraft(null);setReviewed(false);
            setError(status===409?'This draft changed or expired. Load the current draft and review its entire text again.':
                status===403||status===404?'Calling or this draft is unavailable for your current account. Check Operations and the original linked account.':
                'AVA could not confirm whether approval was received. Check Recent call attempts and Call History before taking further action. This page does not retry approval.');
        }finally{writing.current=false;setBusy(false);}
    }
    return <section className="space-y-4 rounded-lg border bg-card p-4" aria-labelledby="call-draft-review-title">
        <h2 id="call-draft-review-title" className="text-lg font-semibold">Full call draft review</h2>
        <p>This is the full stored draft. Read every field before approving. Approval authorizes one call attempt using this exact version and its configured tools.</p>
        {error&&<p role="alert">{error}</p>}
        {!draft&&!error&&<p role="status">Loading your call draft…</p>}
        {draft&&<>
            <dl className="grid gap-3 md:grid-cols-2">
                <div><dt className="text-sm font-medium">Requested by</dt><dd>{draft.authored_by.name}</dd></div>
                <div><dt className="text-sm font-medium">Stored version</dt><dd>{draft.version}</dd></div>
                <div><dt className="text-sm font-medium">Exact destination number</dt><dd>{draft.number}</dd></div>
                <div><dt className="text-sm font-medium">Recipient</dt><dd>{draft.recipient||'Unnamed recipient'}</dd></div>
                <div><dt className="text-sm font-medium">Outbound agent</dt><dd>{draft.agent_slug}</dd></div>
                <div><dt className="text-sm font-medium">Tools enabled</dt><dd>{draft.tools.join(', ')}</dd></div>
                <div><dt className="text-sm font-medium">Created</dt><dd>{new Date(draft.created*1000).toLocaleString()}</dd></div>
                <div><dt className="text-sm font-medium">Expires</dt><dd>{new Date(draft.expires*1000).toLocaleString()}</dd></div>
            </dl>
            {([['Greeting',draft.greeting],['Approved message',draft.message],...(draft.extra_instruction ? [['Extra instruction',draft.extra_instruction]] : []),['Full instructions',draft.prompt],['Fixed call boundary',draft.fixed_boundary]] as const).map(([label,value])=><div key={label} className="space-y-1">
                <div className="flex items-center gap-1"><h3 className="font-semibold">{label}</h3>{label==='Extra instruction'&&<HelpTooltip ariaLabel="Help for Extra instruction" content="This instruction applies only to this call. It is added to the saved agent instructions and does not replace them."/>}</div>
                {label==='Full instructions'&&<p className="text-sm">{draft.prompt_source==='agent_saved'?'These instructions were copied from the selected agent when this draft was created.':'These instructions were supplied for this call draft.'}</p>}
                <pre className="whitespace-pre-wrap break-words rounded border bg-surface-2 p-3 text-sm">{value}</pre>
            </div>)}
            {expired&&<p role="alert">This draft expired. Request a fresh draft from the original linked chat.</p>}
            {!result&&<><div className="flex items-center gap-1"><label className="flex items-start gap-2"><Toggle role="checkbox" checked={reviewed} disabled={busy||expired} onChange={event=>setReviewed(event.target.checked)}/><span>I reviewed the entire draft shown above, including the full instructions.</span></label><HelpTooltip content="Confirm that you have read the complete displayed draft before approving this exact version for one call."/></div>
                <Button disabled={!reviewed||busy||expired} onClick={()=>void approve()}>Approve this version and call once</Button></>}
        </>}
        {result&&<dl className="space-y-2" aria-label="Recorded approval result">{result.card.fields.map(([label,value],index)=><div key={index}><dt className="font-medium">{label}</dt><dd className="whitespace-pre-wrap break-words">{value}</dd></div>)}</dl>}
        <Button variant="secondary" disabled={busy} onClick={()=>setRevision(value=>value+1)}>Load current draft</Button>
    </section>;
}
