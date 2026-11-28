import {useEffect,useRef,useState} from 'react';
import ReactMarkdown from 'react-markdown';
import pairingGuide from '../../content/engine-pairing.md?raw';
import axios from 'axios';
import {Button} from '../../components/ui';
import {useConfirmDialog} from '../../hooks/useConfirmDialog';

type Pairing = {status:'paired'|'not_paired'|'unavailable'; mounts:'verified'|'unsafe'|'unverified'};
const path = '/api/system/engine-pairing';
const labels = {paired:'Engine paired.',not_paired:'Engine not paired.',unavailable:'Pairing storage unavailable.'};
function valid(data:Pairing|undefined):data is Pairing {
    return !!data && Object.prototype.hasOwnProperty.call(labels,data.status) && ['verified','unsafe','unverified'].includes(data.mounts);
}

export function useEnginePairing() {
    const [state,setState]=useState<Pairing|null>(null);
    const [error,setError]=useState('');
    const [busy,setBusy]=useState(false);
    const [attempt,setAttempt]=useState(0);
    const [checkedAt,setCheckedAt]=useState<number|null>(null);
    const pending=useRef(false);
    const {confirm}=useConfirmDialog();
    useEffect(()=>{
        const controller=new AbortController();
        setError('');
        axios.get<Pairing>(path,{signal:controller.signal}).then(({data})=>{
            if (!valid(data)) throw new Error();
            if (!controller.signal.aborted) {setState(data);setCheckedAt(Date.now());}
        }).catch(()=>{
            if (!controller.signal.aborted) {setState(null);setError('Could not check engine pairing.');}
        });
        return ()=>controller.abort();
    },[attempt]);

    async function repair() {
        if (pending.current) return;
        pending.current=true;
        try {
            if (!await confirm({title:'Re-pair engine?',description:'Replace the signing key used for privileged requests from Admin to the engine. Requests signed with the previous key will be rejected.',
                confirmText:'Replace key',variant:'destructive'})) return;
            setBusy(true);
            const {data}=await axios.post<Pairing>(path+'/repair');
            if (!valid(data) || data.status!=='paired') throw new Error();
            setState(data);setError('');setCheckedAt(Date.now());
        } catch {
            setState(null);setError('Could not confirm pairing. Check the current status before trying again.');
        } finally {pending.current=false;setBusy(false);}
    }
    const recheck=()=>setAttempt(n=>n+1);
    return {state,error,busy,checkedAt,repair,recheck,label:state?labels[state.status]:null};
}

export function PairingGuide() {
    return <details className="text-sm">
        <summary className="cursor-pointer font-medium">Check or restore engine pairing</summary>
        <div className="mt-3 space-y-3 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6">
            <ReactMarkdown>{pairingGuide}</ReactMarkdown>
        </div>
    </details>;
}

export function PairingNotes({state,error}:{state:Pairing|null;error:string}) {
    return <>
        {state?.mounts==='unsafe' && <p>Correct the trust volume mounts and recreate the Admin and engine containers.</p>}
        {state?.mounts==='unverified' && <p>Container mount permissions could not be verified.</p>}
        {state?.status==='unavailable' && state.mounts!=='unsafe' && <p>Check ownership and permissions on the Admin state and engine trust directories.</p>}
        {error && <p role="alert">{error}</p>}
    </>;
}

export default function EnginePairingCard() {
    const {state,error,busy,repair,recheck}=useEnginePairing();
    return <section aria-label="Engine pairing" className="space-y-3 rounded-lg border border-border p-4">
        <h2 className="font-semibold">Engine pairing</h2>
        <PairingGuide/>
        {state && <p role="status">{labels[state.status]}</p>}
        <PairingNotes state={state} error={error}/>
        {state && state.mounts!=='unsafe' && <Button variant="secondary" loading={busy} onClick={()=>void repair()}>Re-pair engine</Button>}
        {(error || state?.mounts==='unsafe') && <Button variant="secondary" onClick={recheck}>Check pairing again</Button>}
    </section>;
}
