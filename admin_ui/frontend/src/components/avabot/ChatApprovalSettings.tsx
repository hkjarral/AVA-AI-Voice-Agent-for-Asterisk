import axios from 'axios';
import {useEffect, useState, type ReactNode} from 'react';
import {Button} from '../ui';

type Policy = {enabled:boolean; version:number};
const url = '/api/chat/approval-settings';

export default function ChatApprovalSettings({renderOverview,onPolicyChange}: {
    renderOverview?: (enabled:boolean|null,controls:ReactNode,explanation:ReactNode)=>ReactNode;
    onPolicyChange?: (enabled:boolean|null)=>void;
} = {}) {
    const [policy,setPolicy]=useState<Policy|null>(null);
    const [busy,setBusy]=useState(false);
    const [error,setError]=useState('');
    const [reload,setReload]=useState(0);
    useEffect(()=>{
        const control=new AbortController();
        axios.get<Policy>(url,{signal:control.signal}).then(({data})=>{
            if (!control.signal.aborted && typeof data.enabled==='boolean' && Number.isInteger(data.version)) {
                setPolicy(data);setError('');
            }
        }).catch(()=>{if (!control.signal.aborted) setError('Unable to read chat approval settings. Select Reload chat approval setting to try again.');});
        return ()=>control.abort();
    },[reload]);
    useEffect(()=>{onPolicyChange?.(policy?.enabled ?? null);},[policy,onPolicyChange]);
    async function change() {
        if (!policy || busy) return;
        setBusy(true);
        try {
            const {data}=await axios.put<Policy>(url,{enabled:!policy.enabled,expected:policy.version});
            setPolicy(data);setError('');
        } catch {
            setPolicy(null);setError('The update could not be confirmed. Reload the current setting.');
        } finally {setBusy(false);}
    }
    const explanation = <section className="space-y-3 border-t pt-5" aria-labelledby="chat-approval-title">
        <h2 id="chat-approval-title" className="text-lg font-semibold">Chat approval</h2>
        <p>Linked administrators can apply any proposed change in a direct chat, including Agent tools, engines and settings. Anyone who takes over the bot service could apply these changes. AVA limits chat approvals to five per installation per UTC day and records each change on Home.</p>
        <p>When you review a proposal in chat, the chat company receives and stores its change text, including Agent prompt and greeting wording. The approver can undo the change from the result card within 10 minutes.</p>
        <p>Turning off proposal approval leaves an issued Undo available. Use the Operations master switch to suspend all chat actions, including Undo.</p>
    </section>;
    const controls = <>
        {policy && <><p>Chat approval is {policy.enabled?'on':'off'}.</p>
            <Button disabled={busy} variant="secondary" onClick={()=>void change()}>{policy.enabled?'Turn off chat approval':'Turn on chat approval'}</Button></>}
        {error && <><p role="alert">{error}</p>
            <Button variant="secondary" onClick={()=>setReload(v=>v+1)}>Reload chat approval setting</Button></>}
    </>;
    return renderOverview ? renderOverview(policy?.enabled ?? null,controls,explanation) : <>{explanation}{controls}</>;
}
