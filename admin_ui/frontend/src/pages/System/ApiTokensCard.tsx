import HelpTooltip from '../../components/ui/HelpTooltip';
import { TextInput, Toggle } from '@/components/ui';
import axios from 'axios';
import McpAccessControl from './McpAccessControl';
import {newRequestId} from '../../utils/newRequestId';
import {useEffect, useState, type FormEvent} from 'react';

type Token = {id:string; name:string; scopes:string[]; expires_at:string|null;
    suspended_reason?:string|null; revoked_at:string|null; last_used_at:string|null};
type TokenList = {tokens:Token[];scopes:string[]};
const scopeLabels:Record<string,string>={'calls.read':'Read call history','calls.content':'See call transcripts and full numbers',
    'config.read':'Read configuration','mcp':'Connect through MCP'};
const action='inline-flex items-center rounded-md border px-3 py-2 text-sm font-medium hover:bg-accent disabled:opacity-50';
const input='mt-1 block w-full rounded-md border border-input bg-background px-3 py-2';

/** Token status as shown in the list; Active excludes revoked, expired and suspended tokens. */
export function tokenStatus(t:Token):'revoked'|'expired'|'suspended'|'active'{
    return t.revoked_at?'revoked':t.expires_at&&Date.parse(t.expires_at)<=Date.now()?'expired':t.suspended_reason?'suspended':'active';
}

/** Loads the caller's API tokens once; pass the result to `ApiTokensCard` to share it with page summaries. */
export function useApiTokens(enabled=true){
    const [data,setData]=useState<TokenList|null>(null);
    const [error,setError]=useState('');
    const [attempt,setAttempt]=useState(0);
    useEffect(()=>{
        if(!enabled) return;
        const controller=new AbortController();
        axios.get<TokenList>('/api/users/tokens',{signal:controller.signal}).then(response=>{
            if(!controller.signal.aborted) setData(response.data);
        }).catch(()=>{if(!controller.signal.aborted) setError('The token list could not be loaded.');});
        return ()=>controller.abort();
    },[attempt,enabled]);
    return {data,setData,error,setError,reload:()=>setAttempt(n=>n+1)};
}
export type ApiTokenStore=ReturnType<typeof useApiTokens>;

export default function ApiTokensCard({store}:{store?:ApiTokenStore}={}){
    const own=useApiTokens(!store);
    const {data,setData,reload}=store??own;
    const [requestId,setRequestId]=useState<string|null>(null);
    const [name,setName]=useState('');
    const [scopes,setScopes]=useState<string[]>([]);
    const [expiry,setExpiry]=useState('');
    const [revealed,setRevealed]=useState('');
    const [copied,setCopied]=useState(false);
    const [busy,setBusy]=useState(false);
    const [actionError,setError]=useState('');
    const error=actionError||(store??own).error;
    function open(){
        setName('');setScopes([]);setExpiry('');setError('');setRevealed('');setCopied(false);setRequestId(newRequestId());
    }
    async function issue(event:FormEvent){
        event.preventDefault();
        if(busy||!requestId) return;
        setBusy(true);setError('');
        try{
            const {data:result}=await axios.post<Token & {token:string}>('/api/users/tokens',
                {name,scopes,expires_at:expiry?new Date(expiry).toISOString():null},{headers:{'Idempotency-Key':requestId}});
            const {token,...metadata}=result;
            setData(current=>current&&{...current,tokens:[metadata,...current.tokens]});
            setRevealed(token);setRequestId(null);
        }catch(e){
            if(axios.isAxiosError?.(e)&&e.response?.status===409){
                setRequestId(null);reload();
                setError('This token was already issued. Revoke it and create another if you did not receive it.');
            }else setError('The token could not be issued. Check its scopes and expiry, then retry.');
        }finally{setBusy(false);}
    }
    async function revoke(id:string){
        if(busy) return;
        setBusy(true);setError('');
        try{
            await axios.delete('/api/users/tokens/'+encodeURIComponent(id));
            setData(current=>current&&{...current,tokens:current.tokens.map(t=>t.id===id?{...t,revoked_at:new Date().toISOString()}:t)});
            setRevealed('');
        }catch{setError('The token could not be revoked.');}finally{setBusy(false);}
    }
    async function copy(){
        try{await navigator.clipboard.writeText(revealed);setCopied(true);}
        catch{setError('Select the new API token and copy it manually.');}
    }
    return <section aria-label="API tokens" className="space-y-4 rounded-lg border bg-card p-5">
        <div className="flex flex-wrap items-center justify-between gap-3"><h2 className="text-lg font-semibold">API tokens</h2>
            {data && !requestId && <button className={action} disabled={busy} onClick={open}>Create token</button>}</div>
        <McpAccessControl/>
        {error && <p role="alert" className="text-destructive">{error} {!data&&<button className={action} onClick={()=>{setError('');(store??own).setError('');reload();}}>Retry</button>}</p>}
        {!data&&!error && <p role="status">Loading tokens…</p>}
        {requestId&&data&&<form aria-label="Create API token" className="max-w-xl space-y-3" onSubmit={issue}>
            <fieldset disabled={busy} className="space-y-3"><div  className="flex items-center gap-1"><label className="block">Token name
                <TextInput required maxLength={128} className={input} value={name} onChange={e=>setName(e.target.value)}/></label></div>
                <fieldset><legend className="font-medium">Read scopes</legend>{data.scopes.map(scope=><div key={scope} className="flex items-center gap-1"><label key={scope} className="mt-2 flex items-center gap-2">
                    <Toggle role="checkbox" checked={scopes.includes(scope)} onChange={e=>setScopes(e.target.checked?[...scopes,scope]:scopes.filter(s=>s!==scope))}/>
                    {scopeLabels[scope]??scope}</label><HelpTooltip ariaLabel="Help for this setting" content="Choose only the permissions this token needs."/></div>)}</fieldset>
                <div  className="flex items-center gap-1"><label className="block">Expiry (optional, local time)<TextInput type="datetime-local" className={input}
                    value={expiry} onChange={e=>setExpiry(e.target.value)}/></label><HelpTooltip ariaLabel="Help for this setting" content="Optional local date and time when this token expires."/></div></fieldset>
            <div className="flex gap-2"><button className={action} disabled={busy||!scopes.length}>Issue token</button>
                <button type="button" className={action} disabled={busy} onClick={()=>setRequestId(null)}>Cancel</button></div>
        </form>}
        {revealed && <div className="space-y-2 rounded-md border p-4">
            <div  className="flex items-center gap-1"><label className="block font-medium">New API token<TextInput readOnly value={revealed} className={input+' font-mono text-sm'}/></label><HelpTooltip ariaLabel="Help for this setting" content="Copy the newly created token and store it privately."/></div>
            <p className="text-sm text-muted-foreground">Copy this token now. Closing this view hides it permanently.</p>
            <div className="flex gap-2"><button className={action} onClick={copy}>{copied?'Copied':'Copy token'}</button>
                <button className={action} onClick={()=>setRevealed('')}>Dismiss token</button></div>
        </div>}
        {data && (!data.tokens.length?<p className="text-sm text-muted-foreground">No API tokens have been issued.</p>:
            <div className="overflow-x-auto"><table aria-label="Issued API tokens" className="w-full text-left text-sm">
                <thead><tr>{['Name','Scopes','Expiry','Last used','Status','Actions'].map(text=><th key={text} className="p-2">{text}</th>)}</tr></thead>
                <tbody>{data.tokens.map(t=><tr key={t.id} className="border-t">
                    <th scope="row" className="p-2">{t.name}</th><td className="p-2">{t.scopes.map(s=>scopeLabels[s]??s).join(', ')}</td>
                    <td className="p-2">{t.expires_at?<time dateTime={t.expires_at}>{new Date(t.expires_at).toLocaleString()}</time>:'No expiry'}</td>
                    <td className="p-2">{t.last_used_at?<time dateTime={t.last_used_at}>{new Date(t.last_used_at).toLocaleString()}</time>:'Never'}</td>
                    <td className="p-2">{{revoked:'Revoked',expired:'Expired',suspended:'Suspended: '+t.suspended_reason,active:'Active'}[tokenStatus(t)]}</td>
                    <td className="p-2">{!t.revoked_at&&<button className={action} disabled={busy} onClick={()=>revoke(t.id)}>Revoke</button>}</td>
                </tr>)}</tbody>
            </table></div>)}
    </section>;
}
