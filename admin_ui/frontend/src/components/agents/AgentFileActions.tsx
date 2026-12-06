import {useEffect,useRef,useState} from 'react';
import {Link} from 'react-router-dom';
import axios from 'axios';
import {Button,Field,TextInput} from '../ui';
import {Modal} from '../ui/Modal';
import {notify} from '../ui/notify';

type ImportSettings = {
    voice:string|null;greeting:string|null;prompt:string|null;
    tools:{name:string;settings:Record<string,unknown>}[];advanced:Record<string,unknown>;
};
type Preview = {
    display_name:string;slug:string;engine:{kind:'provider'|'pipeline';name:string};
    settings:ImportSettings;missing_engine:boolean;missing_tools:string[];is_active:false;
};
type Imported = Preview & {revision:number};

function record(value:unknown):value is Record<string,unknown> {
    return typeof value==='object' && value!==null && !Array.isArray(value);
}

function validSettings(value:unknown):value is ImportSettings {
    return record(value) && ['voice','greeting','prompt'].every(key=>value[key]===null || typeof value[key]==='string') &&
        Array.isArray(value.tools) && value.tools.every(tool=>record(tool) && typeof tool.name==='string' && record(tool.settings)) &&
        record(value.advanced);
}

function validPreview(data:Preview|undefined):data is Preview {
    return !!data && validSettings(data.settings) && data.is_active===false && typeof data.display_name==='string' &&
        typeof data.slug==='string' && /^[a-zA-Z0-9_-]+$/.test(data.slug) &&
        ['provider','pipeline'].includes(data.engine?.kind) && typeof data.engine?.name==='string' &&
        typeof data.missing_engine==='boolean' && Array.isArray(data.missing_tools) &&
        data.missing_tools.every(tool=>typeof tool==='string');
}

export function ExportAgentButton({slug,displayName}:{slug:string;displayName:string}) {
    const pending=useRef<AbortController|null>(null);
    const [busy,setBusy]=useState(false);
    useEffect(()=>()=>{pending.current?.abort();pending.current=null;},[slug]);
    async function download() {
        if (pending.current) return;
        const controller=new AbortController();
        pending.current=controller;
        setBusy(true);
        try {
            const {data}=await axios.get('/api/agents/'+encodeURIComponent(slug)+'/export',{signal:controller.signal});
            if (controller.signal.aborted) return;
            if (data?.format!=='ava-agent' || data.format_version!==1 || !data.agent) throw new Error();
            const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)+'\n'],{type:'application/json'}));
            const link=window.document.createElement('a');
            try {
                link.href=url;
                link.download=(slug.replace(/[^A-Za-z0-9_-]+/g,'-').slice(0,100) || 'agent')+'.json';
                window.document.body.append(link);link.click();
            } finally {
                link.remove();
                window.setTimeout(()=>URL.revokeObjectURL(url),0);
            }
        } catch (err) {
            const response=(err as {response?:{status:number;data?:{detail?:unknown}}}).response;
            const field=['display_name','greeting','prompt'].find(name=>response?.status===422 &&
                response.data?.detail===`Cannot export ${name} because it contains a credential or stored-value marker.`);
            if (!controller.signal.aborted) notify('error',field
                ? `Cannot export ${field} because it contains a credential or stored-value marker.`
                : 'Could not export this agent. Try again.');
        } finally {
            if (pending.current===controller) {pending.current=null;setBusy(false);}
        }
    }
    return <Button variant="secondary" loading={busy} aria-label={'Export '+displayName} onClick={()=>void download()}>Export</Button>;
}

function readFile(file:File):Promise<string> {
    return new Promise((resolve,reject)=>{
        const reader=new FileReader();
        reader.onload=()=>resolve(String(reader.result));
        reader.onerror=()=>reject(new Error('Cannot read file'));
        reader.readAsText(file);
    });
}

function refusal(status?:number) {
    if (status===412) return 'The import preview changed. Choose the file again to review the current settings.';
    if (status===413) return 'Choose a file of 256 KB or smaller.';
    if (status===409) return 'The installed agents changed or a migration is pending. Review Agents before importing.';
    if (status===422 || status===400) return 'This is not a valid agent file. Check its version, settings and credential fields.';
    return 'The file could not be inspected. Check the connection and choose the file again.';
}

function SettingsReview({settings}:{settings:ImportSettings}) {
    return <dl className="min-w-0 space-y-2 text-sm">
        {(['voice','greeting','prompt'] as const).map(key=><div key={key}>
            <dt className="capitalize text-muted-foreground">{key}</dt>
            <dd className="whitespace-pre-wrap break-words">{settings[key]===null?'Inherited':
                settings[key]===''?'Empty (built-in default)':settings[key]}</dd>
        </div>)}
        <div><dt className="text-muted-foreground">Tools and settings</dt><dd>
            {settings.tools.length===0?'None':<ul>{settings.tools.map(tool=><li key={tool.name} className="mb-2">
                <span className="break-all">{tool.name}</span>
                {Object.keys(tool.settings).length>0 && <pre className="whitespace-pre-wrap break-all">{JSON.stringify(tool.settings,null,2)}</pre>}
            </li>)}</ul>}
        </dd></div>
        <div><dt className="text-muted-foreground">Advanced settings</dt><dd>
            {Object.keys(settings.advanced).length===0?'None':<pre className="whitespace-pre-wrap break-all">{JSON.stringify(settings.advanced,null,2)}</pre>}
        </dd></div>
    </dl>;
}

export function ImportAgentModal({onClose,onImported}:{onClose:()=>void;onImported:()=>void}) {
    const [inspection,setInspection]=useState<{doc:unknown;preview:Preview;etag:string}|null>(null);
    const [created,setCreated]=useState<Imported|null>(null);
    const [error,setError]=useState('');
    const [inspecting,setInspecting]=useState(false);
    const [saving,setSaving]=useState(false);
    const checking=useRef<AbortController|null>(null);
    const writing=useRef(false);
    const mounted=useRef(true);
    useEffect(()=>{
        mounted.current=true;
        return ()=>{mounted.current=false;checking.current?.abort();};
    },[]);
    async function inspect(file?:File) {
        if (writing.current) return;
        checking.current?.abort();
        const controller=new AbortController();
        checking.current=controller;
        setInspection(null);setError('');setInspecting(false);
        if (!file) return;
        if (file.size>256*1024) {setError(refusal(413));return;}
        setInspecting(true);
        let parsed=false;
        try {
            const doc:unknown=JSON.parse(await readFile(file));
            if (controller.signal.aborted) return;
            parsed=true;
            const {data,headers}=await axios.post<Preview>('/api/agents/import/inspect',doc,{signal:controller.signal});
            const etag=headers?.etag;
            if (!validPreview(data) || typeof etag!=='string' || !/^"[a-f0-9]{64}"$/.test(etag)) throw new Error();
            if (!controller.signal.aborted) setInspection({doc,preview:data,etag});
        } catch (err) {
            if (!controller.signal.aborted) setError(parsed ? refusal((err as {response?:{status:number}}).response?.status) : 'Choose a valid JSON agent file.');
        } finally {if (!controller.signal.aborted) setInspecting(false);}
    }
    async function create() {
        if (!inspection || writing.current) return;
        writing.current=true;setSaving(true);setError('');
        try {
            const {data}=await axios.post<Imported>('/api/agents/import',inspection.doc,{headers:{'If-Match':inspection.etag}});
            if (!validPreview(data) || !Number.isInteger(data.revision)) throw new Error();
            notify('success',`${data.display_name} was created switched off.`,{record:true,
                href:'/agents/'+encodeURIComponent(data.slug)+'/edit',hrefLabel:'Open '+data.display_name});
            if (mounted.current) {setInspection(null);setCreated(data);onImported();}
        } catch (err) {
            if (mounted.current) {
                setInspection(null);
                const status=(err as {response?:{status:number}}).response?.status;
                notify('error',status===412 || status===409 || status===422 || status===413 ? refusal(status) :
                    'Could not confirm the import. Check the Agents list before choosing the file again.');
            }
        } finally {writing.current=false;if (mounted.current) setSaving(false);}
    }
    return <Modal isOpen title="Import an agent" onClose={onClose} size="md" busy={saving}>
        {created ? <div role="status" className="space-y-3">
            <p>{created.display_name} was created switched off.</p>
            <Link className="block break-words text-primary underline" to={'/agents/'+encodeURIComponent(created.slug)+'/edit'}>Open {created.display_name}</Link>
            <Link className="text-sm text-primary underline" to={'/changes?rev='+created.revision}>Recorded in Change History</Link>
        </div> : <div className="space-y-4">
            <Field label="Agent file" hint="Choose an exported AVA agent JSON file, up to 256 KB." help="Choose an exported agent file to review before creating an agent."><TextInput type="file" accept=".json,application/json" disabled={saving}
                onChange={event=>{const file=event.currentTarget.files?.[0];event.currentTarget.value='';void inspect(file);}}/></Field>
            {inspecting && <p role="status">Inspecting agent file…</p>}
            {error && <p role="alert" className="text-sm text-danger">{error}</p>}
            {inspection && <section aria-label="Import preview" className="min-w-0 space-y-3 rounded-lg border border-border p-4">
                <h3 className="break-words font-semibold">{inspection.preview.display_name}</h3>
                <dl className="space-y-2 text-sm">
                    <div><dt className="text-muted-foreground">Agent ID</dt><dd className="break-all">{inspection.preview.slug}</dd></div>
                    <div><dt className="text-muted-foreground">Engine</dt><dd className="break-words">{inspection.preview.engine.kind} · {inspection.preview.engine.name}{inspection.preview.missing_engine?' — not configured':''}</dd></div>
                    {inspection.preview.missing_tools.length>0 && <div><dt className="text-muted-foreground">Unavailable tools omitted</dt><dd className="break-words">{inspection.preview.missing_tools.join(', ')}</dd></div>}
                </dl>
                <SettingsReview settings={inspection.preview.settings}/>
                <p className="text-sm">This agent will be created switched off.</p>
                <Button loading={saving} onClick={()=>void create()}>Import agent</Button>
            </section>}
        </div>}
    </Modal>;
}
