import HelpTooltip from '../../components/ui/HelpTooltip';
import MyChatPanel from '../../components/account/MyChatPanel';
import { Select, TextInput, Toggle } from '@/components/ui';
import axios from 'axios';
import {newRequestId} from '../../utils/newRequestId';
import ApiTokensCard from './ApiTokensCard';
import {useEffect, useRef, useState, type FormEvent} from 'react';
import {Plus, Users} from 'lucide-react';

type Role = 'admin' | 'viewer';
type Account = {
    id: string; edit_version?: string; username: string; role: Role; disabled: boolean; is_recovery: boolean;
    capabilities: string[]; extra_capabilities: string[];
};
type Directory = { users: Account[]; capabilities: string[]; roles: Record<Role,string[]> };
type Editor = {mode:'create'} | {mode:'access' | 'password'; user: Account};
const labels: Record<string,string> = {
    'calls.read':'Read call history', 'calls.content':'See call transcripts and full numbers',
    'config.read':'Read configuration', 'config.approve':'Approve configuration changes',
    'outbound.call':'Place calls from chat',
};
const button = 'inline-flex items-center justify-center gap-2 rounded-md border px-3 py-2 text-sm font-medium hover:bg-accent disabled:opacity-50';
const primary = 'inline-flex items-center gap-2 rounded-md bg-primary px-4 py-2 text-sm font-medium text-primary-foreground hover:opacity-90 disabled:opacity-50';
const field = 'mt-1 block w-full rounded-md border border-input bg-background px-3 py-2';
const cell = 'px-4 py-3 align-top';

function mutationHeaders(user:Account, requestId:string) {
    return {headers:{'Idempotency-Key':requestId,...(user.edit_version?{'If-Match':'"'+user.edit_version+'"'}:{})}};
}

function problem(e: unknown) {
    if (axios.isAxiosError?.(e) && e.response?.status === 409) {
        const detail=e.response.data?.detail;
        if (['Username is reserved','Username is already in use','Keep at least one enabled administrator',
            'The recovery account is managed on the host'].includes(detail)) return detail as string;
    }
    return 'The change could not be saved.';
}

function UserEditor({editor, directory, busy, onSave, onCancel}:{
    editor:Editor; directory:Directory; busy:boolean; onCancel:()=>void;
    onSave:(request:()=>Promise<{data:Account}>)=>void;
}) {
    const user=editor.mode==='create'?null:editor.user;
    const [role,setRole]=useState<Role>(user?.role ?? 'viewer');
    const [name,setName]=useState('');
    const [password,setPassword]=useState('');
    const editRequestId=useRef<string|null>(null);
    const [extras,setExtras]=useState<string[]>(user?.extra_capabilities ?? []);
    const title=editor.mode==='create'?'Add user':editor.mode==='password'?'Reset password':'Edit access';
    function submit(event: FormEvent) {
        event.preventDefault();
        if (busy) return;
        const grants={role, extra_capabilities:extras};
        if (editor.mode==='create') {
            onSave(()=>axios.post('/api/users',{username:name,password,...grants}));
        } else {
            const url='/api/users/'+encodeURIComponent(editor.user.id);
            const config=mutationHeaders(editor.user,editRequestId.current ??= newRequestId());
            if (editor.mode==='password') {
                onSave(()=>axios.post(url+'/password',{password},config));
            } else {
                onSave(()=>axios.patch(url,grants,config));
            }
        }
    }
    return <form aria-label={title} onChange={()=>{editRequestId.current=null;}} onSubmit={submit} className="space-y-4 rounded-lg border bg-card p-5">
        <h2 className="font-semibold">{title}{user && <span className="ml-2 font-normal text-muted-foreground">{user.username}</span>}</h2>
        <fieldset disabled={busy} className="grid max-w-2xl gap-4 sm:grid-cols-2">
            {editor.mode==='create' && <div  className="flex items-center gap-1"><label>Username<TextInput required minLength={3} maxLength={64} pattern="[A-Za-z][A-Za-z0-9._\x2d]{2,63}" autoComplete="off" className={field}
                value={name} onChange={event=>setName(event.target.value)}/></label><HelpTooltip ariaLabel="Help for this setting" content="Operator account name used to sign in."/></div>}
            {editor.mode!=='access' && <div  className="flex items-center gap-1"><label>{editor.mode==='create'?'Password':'New password'}
                <TextInput required type="password" minLength={10} maxLength={1024} autoComplete="new-password" className={field}
                    value={password} onChange={event=>setPassword(event.target.value)}/></label><HelpTooltip ariaLabel="Help for this setting" content="Set a password for this operator account."/></div>}
            {editor.mode!=='password' && <>
                <div  className="flex items-center gap-1"><label>Role<Select className={field} value={role} onChange={event=>setRole(event.target.value as Role)}>
                    <option value="viewer">Viewer</option><option value="admin">Administrator</option>
                </Select></label><HelpTooltip ariaLabel="Help for this setting" content="Choose the account’s base access role."/></div>
                <fieldset className="space-y-2 sm:col-span-2"><legend className="mb-2 font-medium">Capabilities</legend>
                    {directory.capabilities.map(cap=>{
                        const inherited=directory.roles[role].includes(cap);
                        return <div key={cap} className="flex items-center gap-1"><label key={cap} className="flex items-center gap-2">
                            <Toggle role="checkbox" checked={inherited || extras.includes(cap)} disabled={inherited}
                                onChange={event=>setExtras(event.target.checked?[...extras,cap]:extras.filter(item=>item!==cap))}/>
                            {labels[cap] ?? cap}
                            {inherited && <span className="text-xs text-muted-foreground" aria-hidden="true">Included with role</span>}
                        </label><HelpTooltip ariaLabel="Help for this setting" content="Choose the account’s base access role."/></div>;
                    })}
                </fieldset></>}
        </fieldset>
        <div className="flex gap-2"><button type="submit" className={primary} disabled={busy}>
            {editor.mode==='create'?'Create user':editor.mode==='access'?'Save access':'Save password'}</button>
            <button type="button" className={button} disabled={busy} onClick={onCancel}>Cancel</button></div>
    </form>;
}

export default function UsersPage({named}:{named?:boolean} = {}) {
    const [directory,setDirectory]=useState<Directory|null>(null);
    const [editor,setEditor]=useState<Editor|null>(null);
    const [error,setError]=useState('');
    const [busy,setBusy]=useState(false);
    const [reload,setReload]=useState(0);
    const pendingDisabled=useRef(new Map<string,{value:boolean;version?:string;id:string}>());
    useEffect(()=>{
        const controller=new AbortController();
        setError('');
        axios.get<Directory>('/api/users',{signal:controller.signal}).then(({data})=>{
            if (!controller.signal.aborted) setDirectory(data);
        }).catch(()=>{if (!controller.signal.aborted) setError('The user list could not be loaded.');});
        return ()=>controller.abort();
    },[reload]);
    async function save(request:()=>Promise<{data:Account}>) {
        if (busy) return;
        setBusy(true); setError('');
        try {
            const {data:user}=await request();
            setDirectory(current=>!current?current:{...current,users:current.users.some(row=>row.id===user.id)?
                current.users.map(row=>row.id===user.id?user:row):[...current.users,user]});
            setEditor(null);
        } catch(e) {
            const current=axios.isAxiosError?.(e) && e.response?.status===412 && e.response.data?.detail?.current;
            if (current?.id) {
                setDirectory(previous=>previous && {...previous,users:previous.users.map(u=>u.id===current.id?current:u)});
                pendingDisabled.current.delete(current.id);
                setEditor(null);
                setError('This user has changed. Review current access and retry.');
            } else setError(problem(e));
        } finally {setBusy(false);}
    }
    function toggleDisabled(user:Account) {
        const value=!user.disabled;
        let intent=pendingDisabled.current.get(user.id);
        if (!intent || intent.version!==user.edit_version || intent.value!==value) {
            intent={value,version:user.edit_version,id:newRequestId()};
            pendingDisabled.current.set(user.id,intent);
        }
        const config=mutationHeaders(user,intent.id);
        void save(async()=>{
            const response=await axios.post('/api/users/'+encodeURIComponent(user.id)+'/disabled',{disabled:value},config);
            pendingDisabled.current.delete(user.id);
            return response;
        });
    }
    function edit(next:Editor){setError('');setEditor(next);}
    return <main className="space-y-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
            <h1 className="flex items-center gap-2 text-2xl font-semibold"><Users aria-hidden="true" className="size-6"/>Users &amp; Roles</h1>
            {directory && <button className={primary} disabled={busy} onClick={()=>edit({mode:'create'})}><Plus aria-hidden="true" className="size-4"/>Add user</button>}
        </div>
        {error && <div role="alert" className="rounded-md border border-destructive/50 p-3 text-sm">{error}
            {!directory && <button className={button} onClick={()=>setReload(n=>n+1)}>Retry</button>}</div>}
        {!directory && !error && <p role="status">Loading users…</p>}
        {editor && directory && <UserEditor key={editor.mode+(editor.mode==='create'?'':editor.user.id)}
            editor={editor} directory={directory} busy={busy} onSave={save} onCancel={()=>setEditor(null)}/>}
        {directory && <div className="overflow-x-auto rounded-lg border bg-card"><table className="w-full text-left text-sm" aria-label="Users and roles">
            <thead className="border-b bg-muted/50 text-muted-foreground"><tr>{['User','Role','Capabilities','Status','Actions'].map(label=>
                <th scope="col" key={label} className={cell}>{label}</th>)}</tr></thead>
            <tbody>{directory.users.map(user=><tr key={user.id} className="border-b last:border-0">
                <th scope="row" className={cell}>{user.username}{user.is_recovery && <p className="mt-1 max-w-64 font-normal text-muted-foreground">
                    Host-managed recovery account. It cannot link to chat or place calls.</p>}</th>
                <td className={cell}>{user.role==='admin'?'Administrator':'Viewer'}</td>
                <td className={cell}><ul>{user.capabilities.map(cap=><li key={cap}>{labels[cap] ?? cap}</li>)}</ul></td>
                <td className={cell}>{user.disabled?'Disabled':'Enabled'}</td>
                <td className={cell}>{!user.is_recovery && <div className="flex flex-wrap gap-2">
                    <button className={button} disabled={busy} onClick={()=>edit({mode:'access',user})}>Edit access</button>
                    <button className={button} disabled={busy} onClick={()=>edit({mode:'password',user})}>Reset password</button>
                    <button className={button} disabled={busy} onClick={()=>toggleDisabled(user)}>{user.disabled?'Enable':'Disable'}</button>
                </div>}</td>
            </tr>)}</tbody>
        </table></div>}
        {named !== undefined && <MyChatPanel named={named}/>}
        <ApiTokensCard/>
    </main>;
}
