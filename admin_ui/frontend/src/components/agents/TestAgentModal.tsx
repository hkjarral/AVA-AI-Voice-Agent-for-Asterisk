import {useEffect, useRef, useState} from 'react';
import axios from 'axios';
import BrowserAudioTest from './test/BrowserAudioTest';
import {Link} from 'react-router-dom';
import {Button, Field, Select, TextInput} from '../ui';
import {Modal} from '../ui/Modal';
import {useTextOwnership} from '../config/SetPerAgentNotice';

export type AgentTestDraft = {
    display_name:string; engine:string; greeting?:string; prompt?:string; voice?:string;
    tools?:string[]; advanced?:Record<string,unknown>;
};
type Route = {selector:'provider'|'pipeline'; value:string};
export type TestSubject = {slug:string;display_name:string} | {draft:AgentTestDraft; routes?:Route[]};
type Message = {role:'assistant'|'user';content:string};
type Turn = {
    reply:string; greeting:string|null; would_call:{tool:string}[];
    trace:{step:string;ms:number;detail:string}[]; total_ms:number;
    engine:{provider:string;model:string;mode:'native_text'|'stand_in'}; notes:string[];
};
type Props = {subject:TestSubject;onClose:()=>void};

export default function TestAgentModal({subject,onClose}:Props) {
    // A different agent or changed draft starts a new conversation, with no prior messages.
    const identity = 'slug' in subject ? subject.slug : JSON.stringify(subject.draft);
    return <TestRoutes key={identity} subject={subject} onClose={onClose}/>;
}

function TestRoutes({subject,onClose}:Props) {
    const saved = 'slug' in subject;
    const report = useTextOwnership(saved);
    const [routeId,setRouteId] = useState('');
    const [mode,setMode] = useState<'type'|'talk'>('type');
    const options = new Map<string,Route>();
    if (saved) {
        const fields = report.data?.agent_text[subject.slug];
        for (const field of [fields?.greeting,fields?.prompt]) {
            if (!field || field.owned || !Array.isArray(field.routes)) continue;
            for (const route of field.routes) {
                if ('provider_disabled' in route && route.provider_disabled) continue;
                if (route.kind==='provider' || route.kind==='pipeline') options.set(route.kind+':'+route.name,{selector:route.kind,value:route.name});
            }
        }
    } else {
        for (const route of subject.routes ?? []) options.set(route.selector+':'+route.value,route);
    }
    const activeRoute=options.get(routeId) ?? null;
    const label=saved ? subject.display_name : subject.draft.display_name;
    return <Modal isOpen title={'Talk to '+label} onClose={onClose} size="xl">
        <div className="mb-3 flex gap-2" role="group" aria-label="Test mode">
            <Button variant="secondary" aria-pressed={mode==='type'} onClick={()=>setMode('type')}>Type</Button>
            <Button variant="secondary" aria-pressed={mode==='talk'} onClick={()=>setMode('talk')}>Talk</Button>
        </div>
        {mode==='type'&&<p className="mb-4 text-sm font-medium text-muted-foreground">Typed test · no phone call · tools are not run</p>}
        {options.size>0 && <Field label="Test route" className="mb-4" help="Route used for this agent test. This does not change the saved routing."><Select value={activeRoute ? routeId : ''} onChange={e=>setRouteId(e.target.value)}>
            <option value="">Default route</option>
            {Array.from(options.entries()).map(([key,route])=><option key={key} value={key}>{route.selector==='pipeline' ? 'Pipeline' : 'Provider'} · {route.value}</option>)}
        </Select></Field>}
        {mode==='talk'?<BrowserAudioTest key={routeId} subject={subject} route={activeRoute} onType={()=>setMode('type')}/>:
            <Conversation key={activeRoute ? routeId : ''} subject={subject} route={activeRoute}/>}
    </Modal>;
}

function Conversation({subject,route}:{subject:TestSubject;route:Route|null}) {
    const [draft,setDraft] = useState('');
    const [history,setHistory] = useState<Message[]>([]);
    const [greeting,setGreeting] = useState<string|null>(null);
    const [result,setResult] = useState<Turn|null>(null);
    const [busy,setBusy] = useState(true);
    const [error,setError] = useState<{reason:string;providers:boolean}|null>(null);
    const pending = useRef<AbortController|null>(null);
    const messageInput = useRef<HTMLInputElement>(null);
    const endpoint = 'slug' in subject ? '/api/agents/'+encodeURIComponent(subject.slug)+'/test/turn' : '/api/agents/test/turn';
    async function request(messages:Message[]) {
        if (pending.current) return;
        const controller=new AbortController();
        pending.current=controller;
        setBusy(true);setError(null);
        try {
            const {data}=await axios.post<Turn>(endpoint,{
                ...('draft' in subject && {agent:{draft:subject.draft}}),route,messages,
            },{signal:controller.signal,timeout:36_000});
            if (controller.signal.aborted) return;
            if (!data || !Array.isArray(data.trace) || !Array.isArray(data.notes) || !Array.isArray(data.would_call) || !data.engine ||
                (messages.length && typeof data.reply!=='string')) throw new Error('Incomplete turn');
            setResult(data);
            if (!messages.length) setGreeting(data.greeting);
            else {
                setHistory([...messages,{role:'assistant',content:data.reply}]);
                setDraft('');
            }
        } catch (err) {
            if (controller.signal.aborted) return;
            const response=(err as {response?:{status:number;data?:{detail?:{error?:string;reason?:string};error?:string;reason?:string}}}).response;
            const problem=response?.data?.detail ?? response?.data;
            const noPath=response?.status===503 && problem?.error==='no_text_path';
            const splitHost=response?.status===503 && problem?.error==='loopback_required';
            const reason = splitHost ? 'Typed Agent tests require Admin and engine on the same host with a loopback engine URL.' :
                noPath && typeof problem.reason==='string' ? problem.reason :
                response?.status===429 ? 'Too many test turns. Wait a moment and try again.' :
                'The test turn could not finish. Try again.';
            setError({reason,providers:noPath});
        } finally {
            if (pending.current===controller) {
                pending.current=null;
                if (!controller.signal.aborted) setBusy(false);
            }
        }
    }
    useEffect(()=>{
        void request([]);
        return ()=>{pending.current?.abort();pending.current=null;};
        // This component remounts for a new agent, draft or route.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    },[]);
    function send() {
        const text=draft.trim();
        if (!text || !result || busy || history.length>=40) return;
        messageInput.current?.focus();
        void request([...history,{role:'user',content:text}]);
    }
    return <div className="grid min-w-0 gap-5 md:grid-cols-[minmax(0,1.5fr)_minmax(0,1fr)]">
        <div className="min-w-0 space-y-3">
            {result?.engine.mode==='stand_in' && <section aria-label="Stand-in model" className="rounded-lg border border-amber-500/50 bg-amber-500/10 p-3 text-sm">
                <strong>Stand-in model · {result.engine.provider} / {result.engine.model}</strong>
                {result.notes.map((note,index)=><p key={index}>{note}</p>)}
            </section>}
            <div role="log" aria-label="Test conversation" aria-live="polite" className="max-h-[42vh] space-y-2 overflow-y-auto">
                {greeting && <p className="whitespace-pre-wrap break-words rounded-lg bg-muted p-3 text-sm">{greeting}</p>}
                {history.map((line,index)=><div key={index} className={'min-w-0 rounded-lg p-3 '+(line.role==='user'?'ml-4 bg-primary/10':'mr-4 bg-muted')}>
                    <p className="text-xs font-semibold text-muted-foreground">{line.role==='user'?'You':'Agent'}</p>
                    <p className="whitespace-pre-wrap break-words">{line.content}</p>
                </div>)}
            </div>
            {busy && <p role="status" className="text-sm text-muted-foreground">{result?'Waiting for reply…':'Loading greeting…'}</p>}
            {error && <div role="alert" className="space-y-2"><p>{error.reason}</p>{error.providers && <Link className="mr-3 text-primary underline" to="/providers">Provider settings</Link>}
                {!result && <Button variant="secondary" onClick={()=>void request([])}>Retry</Button>}</div>}
            <form aria-label="Send a test message" className="flex flex-wrap items-end gap-2" onSubmit={event=>{event.preventDefault();send();}}>
                <Field label="Your message" className="min-w-0 flex-1" help="Type what a caller would say to this agent."><TextInput ref={messageInput} value={draft} maxLength={4096} disabled={!result} readOnly={busy || history.length>=40} onChange={event=>setDraft(event.target.value)}/></Field>
                <Button type="submit" disabled={busy || !result || !draft.trim() || history.length>=40}>Send</Button>
            </form>
            {history.length>=40 && <p className="text-sm">This test reached its message limit. Close and reopen to start a new conversation.</p>}
        </div>
        <section aria-label="Turn trace" className="min-w-0 self-start rounded-lg border border-border p-3">
            <h3 className="font-semibold">Turn trace</h3>
            {result && <><dl className="mt-2 space-y-2 text-sm">
                {result.trace.map((item,index)=><div key={index} className="flex justify-between gap-2 border-b border-border pb-1">
                    <dt className="min-w-0 break-words"><span className="font-medium capitalize">{item.step}</span><span className="block text-muted-foreground">{item.detail}</span></dt>
                    <dd className="shrink-0 tabular-nums">{item.ms} ms</dd></div>)}
                <div className="flex justify-between gap-2"><dt>Total</dt><dd className="tabular-nums">{result.total_ms} ms</dd></div>
            </dl>
            {result.would_call.map((item,index)=><p key={index} className="mt-2 break-words text-sm">Would call: {item.tool}</p>)}</>}
        </section>
    </div>;
}
