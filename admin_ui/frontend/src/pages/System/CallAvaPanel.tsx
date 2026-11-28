import ReactMarkdown from 'react-markdown';
import steps from '../../content/call-ava.md?raw';
import {useCallback, useEffect, useRef, useState} from 'react';
import axios from 'axios';
import {TestExtensionSetup} from '../../components/pbx/SetupPanel';
import {Button, Field, Select, TextInput, Toggle} from '../../components/ui';

type Engine = {kind:'provider'|'pipeline';name:string};
type Settings = {enabled:boolean;version:number;allowlist:string[];pin?:string;pin_set:boolean;
    engine:Engine|null;engine_options?:Engine[];extension:string|null;locked_out:boolean;extension_locks?:{id:string;extension:string;expires_at:number}[];route_reason?:string|null};
type Pairing = {status:string;mounts?:string;topology?:string};
const path='/api/call-ava';
const pairPath='/api/system/phone-pairing';
const key=(route:Engine|null)=>route ? route.kind+':'+route.name : '';

export default function CallAvaPanel({isAdmin}:{isAdmin:boolean}) {
    const [saved,setSaved]=useState<Settings|null>(null);
    const [allowlist,setAllowlist]=useState('');
    const [engine,setEngine]=useState('');
    const [enabled,setEnabled]=useState(false);
    const [showPin,setShowPin]=useState(false);
    const [confirm,setConfirm]=useState<'pin'|'pair'|null>(null);
    const [pair,setPair]=useState<Pairing|null>(null);
    const [busy,setBusy]=useState(false);
    const [stale,setStale]=useState(false);
    const [error,setError]=useState('');
    const [notice,setNotice]=useState('');
    const [refresh,setRefresh]=useState(0);
    const [showExtension,setShowExtension]=useState(false);
    const routeObserved=useCallback((extension:string|null)=>{
        setSaved(data=>data ? {...data,extension} : data);
    },[]);
    const pending=useRef(false);
    const alive=useRef(false);

    function reset(data:Settings) {
        setSaved(data);
        setAllowlist(data.allowlist.join(', '));
        setEngine(key(data.engine));
        setEnabled(data.enabled);
        setShowPin(false);
        setConfirm(null);
        setStale(false);
    }

    useEffect(()=>{
        alive.current=true;
        const controller=new AbortController();
        setError('');setShowPin(false);setConfirm(null);
        axios.get<Settings>(path,{signal:controller.signal}).then(({data})=>{
            if (!Array.isArray(data?.allowlist) || !Number.isSafeInteger(data.version)) throw new Error();
            if (!controller.signal.aborted) reset(data);
        }).catch(()=>{
            if (!controller.signal.aborted) {setSaved(null);setError('Could not load Call AVA settings.');}
        });
        if (isAdmin) {
            axios.get<Pairing>(pairPath,{signal:controller.signal}).then(({data})=>{
                if (!controller.signal.aborted) setPair(data);
            }).catch(()=>{if (!controller.signal.aborted) setPair({status:'unavailable'});});
        }
        return ()=>{alive.current=false;controller.abort();};
    },[refresh,isAdmin]);

    async function clearLock(id:string) {
        if (!isAdmin || pending.current) return;
        pending.current=true;setBusy(true);setError('');
        try {
            await axios.post(path+'/locks/'+encodeURIComponent(id)+'/clear');
            if (alive.current) {
                setSaved(prev=>prev ? {...prev,extension_locks:prev.extension_locks?.filter(lock=>lock.id!==id)} : prev);
                setNotice('Extension lock cleared.');
            }
        } catch {
            if (alive.current) setError('Could not confirm the lock was cleared. Load current settings.');
        } finally {
            pending.current=false;
            if (alive.current) setBusy(false);
        }
    }

    const options=saved?.engine_options ?? [];
    const dirty=Boolean(saved && (enabled!==saved.enabled || allowlist!==saved.allowlist.join(', ') || engine!==key(saved.engine)));
    const extensions=allowlist.trim() ? Array.from(new Set(allowlist.split(/[,\s]+/).filter(Boolean))) : [];
    const invalid=extensions.length>256 || extensions.some(value=>!/^\d{1,32}$/.test(value));

    async function write(action:'save'|'pin'|'pair') {
        if (!isAdmin || !saved || pending.current) return;
        pending.current=true;setBusy(true);setError('');setNotice('');setConfirm(null);setShowPin(false);
        try {
            if (action==='pair') {
                const {data}=await axios.post<Pairing>(pairPath+'/repair');
                if (data.status!=='paired') throw new Error();
                if (alive.current) {setPair(data);setNotice('Phone interface paired.');}
                return;
            }
            if (action==='pin') await axios.post(path+'/regenerate-pin',{expected_version:saved.version});
            else await axios.put(path,{enabled,allowlist:extensions,engine:options.find(o=>key(o)===engine) ?? null,
                expected_version:saved.version});
            const {data}=await axios.get<Settings>(path);
            if (!Array.isArray(data?.allowlist) || !Number.isSafeInteger(data.version)) throw new Error();
            if (alive.current) {reset(data);setNotice(action==='pin'?'PIN regenerated.':'Phone settings saved.');}
        } catch (cause) {
            if (!alive.current) return;
            const conflict=(cause as {response?:{status?:number}})?.response?.status===409;
            setStale(true);
            setError(conflict?'Another operator changed these settings. Load the current settings before saving again.':
                'Could not confirm the change. Load the current settings before trying again.');
        } finally {
            pending.current=false;
            if (alive.current) setBusy(false);
        }
    }

    const canRepair=pair && pair.status!=='paired' && pair.mounts==='verified' && pair.topology==='same_host';
    return <section id="call-ava" aria-labelledby="call-ava-heading" className="space-y-4 rounded-lg border border-border bg-card p-5">
        <h2 id="call-ava-heading" className="text-lg font-semibold">Call AVA</h2>
        {saved && <>
            <p role="status">{saved.locked_out?'Call AVA is locked after repeated access failures.':
                !saved.enabled?'Call AVA is off.':saved.route_reason?'Call AVA is on but not usable.':
                saved.extension?'Call AVA is routed to extension '+saved.extension+'.':'Call AVA is on but unreachable.'}</p>
            {saved.enabled && !saved.extension && !saved.route_reason && <p>AVA can verify a managed local extension here. Verify a manually installed route on your PBX.</p>}
            {saved.route_reason && <p>{saved.route_reason}</p>}
            {pair?.status==='not_paired' && <p>Phone interface not paired.</p>}
            {pair?.status==='unavailable' && <p>Phone pairing status unavailable.</p>}
            {pair?.topology==='loopback_required' && <p>Call AVA requires Admin and the engine on the same host.</p>}
            {pair?.mounts==='unsafe' && <p>Correct the phone trust volume mounts before re-pairing.</p>}
            {canRepair && <Button variant="secondary" disabled={busy} onClick={()=>setConfirm('pair')}>Re-pair phone interface</Button>}
            <details className="rounded-md border p-3 text-sm"><summary className="cursor-pointer font-medium">Set up and call AVA from a handset</summary>
                <div className="mt-3 space-y-3 [&_ol]:list-decimal [&_ol]:space-y-2 [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6 [&_a]:underline"><ReactMarkdown>{steps}</ReactMarkdown></div>
            </details>
            <p className="text-sm">Caller ID can be forged by anyone who can originate calls into the PBX. The PIN protects access.</p>
            {isAdmin ? <>
                <Button variant="secondary" aria-expanded={showExtension} onClick={()=>setShowExtension(!showExtension)}>
                    {showExtension?'Close extension setup':saved.extension?'Manage Call AVA extension':'Add an extension for Call AVA'}
                </Button>
                {showExtension && <TestExtensionSetup targetAgent="ava-system-phone" canManage={isAdmin}
                    systemPhone onExtensionObserved={routeObserved}/>}
                <p>A spoofed caller ID can lock an extension out for 15 minutes.</p>
                {(saved.extension_locks ?? []).map(lock=><div key={lock.id}>
                    <span>{lock.extension} is locked until {new Date(lock.expires_at*1000).toLocaleTimeString()}.</span>{' '}
                    <Button variant="secondary" disabled={busy} aria-label={'Clear lock for '+lock.extension}
                        onClick={()=>void clearLock(lock.id)}>Clear lock</Button>
                </div>)}
                <Field label="Enable Call AVA" help="Enable calls to AVA through this feature."><Toggle checked={enabled} disabled={busy} onChange={e=>setEnabled(e.target.checked)}/></Field>
                <Field label="Voice engine" help="Choose the configured engine used for Call AVA."><Select value={engine} disabled={busy} onChange={e=>setEngine(e.target.value)}>
                    <option value="">Default Agent’s voice engine</option>
                    {saved.engine && !options.some(o=>key(o)===key(saved.engine)) &&
                        <option value={key(saved.engine)} disabled>{saved.engine.name} (unavailable)</option>}
                    {options.map(o=><option key={key(o)} value={key(o)}>{o.name} ({o.kind})</option>)}
                </Select></Field>
                <Field label="Allowed extensions" hint="Separate extensions with commas. Leave empty to ask every caller for the PIN."
                    error={invalid?'Enter up to 256 numeric extensions, each with up to 32 digits.':undefined} help="Extensions allowed to reach AVA through this feature.">
                    <TextInput value={allowlist} disabled={busy} onChange={e=>setAllowlist(e.target.value)}/>
                </Field>
                <div className="flex flex-wrap items-center gap-2">
                    <Button disabled={!dirty || busy || stale || invalid || (engine!=='' && !options.some(o=>key(o)===engine))}
                        onClick={()=>void write('save')}>{saved.locked_out && enabled?'Re-enable Call AVA':'Save phone settings'}</Button>
                    <Button variant="secondary" disabled={dirty || busy || stale || !saved.pin} onClick={()=>setShowPin(!showPin)}>
                        {showPin?'Hide PIN':'Show PIN'}</Button>
                    {showPin && saved.pin && <output className="font-mono">{saved.pin}</output>}
                    <Button variant="secondary" disabled={dirty || busy || stale} onClick={()=>setConfirm('pin')}>Regenerate PIN</Button>
                </div>
                {confirm && <div className="space-y-2" role="group" aria-label="Confirm change">
                    <p>{confirm==='pin'?'The current PIN and active phone grants will stop working.':'Replace the engine’s phone signing key?'}</p>
                    <Button onClick={()=>void write(confirm)}>{confirm==='pin'?'Confirm regeneration':'Replace signing key'}</Button>
                    <Button variant="secondary" onClick={()=>setConfirm(null)}>Cancel</Button>
                </div>}
            </> : <p>{saved.pin_set?'PIN set':'PIN unavailable'}</p>}
        </>}
        {error && <div><p role="alert">{error}</p><Button variant="secondary" disabled={busy}
            onClick={()=>{setNotice('');setRefresh(n=>n+1);}}>Load current settings</Button></div>}
        {notice && <p role="status">{notice}</p>}
    </section>;
}
