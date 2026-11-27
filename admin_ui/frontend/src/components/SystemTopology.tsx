import {useEffect, useMemo, useRef, useState, type ReactNode} from 'react';
import {Link} from 'react-router-dom';
import {createPortal} from 'react-dom';
import {Phone, Cpu, Server, Zap, Layers, Mic, MessageSquare, Volume2, X} from 'lucide-react';
import {FullscreenPanel} from './ui/FullscreenPanel';
import {Toggle} from './ui/Toggle';
import type {LiveStatusSnapshot} from '../hooks/useLiveStatus';
import {buildTopology, visibleGroups, selectedStillPresent, callDuration, type TopologyCatalog, type RuntimeCall, type TopologyGroup, type AgentTile} from '../utils/topologyModel';
import './SystemTopology.css';

type Props = {catalog: TopologyCatalog; snapshot: LiveStatusSnapshot | null; isStale: boolean; canReadCalls: boolean; storageKey: string};
type Detail = {name: string; text: string; href: string};
type Edge = {id: string; path: string; active: boolean};
export function SystemTopology({catalog, snapshot, isStale, canReadCalls, storageKey}: Props) {
    const sessions = snapshot?.components.sessions;
    const received = sessions?.details;
    const retained = useRef<{key:string;data:typeof received}>({key:storageKey,data:undefined});
    if (retained.current.key !== storageKey) retained.current={key:storageKey,data:undefined};
    const available = received?.topology_available === true && (canReadCalls ? Array.isArray(received?.topology_sessions) : Array.isArray(received?.topology_agent_counts));
    const observed = available && sessions?.state === 'ready' && received?.reachable !== false;
    if (observed) retained.current.data = received;
    const details = observed ? received : retained.current.data;
    const calls: RuntimeCall[] = canReadCalls && Array.isArray(details?.topology_sessions) ? details.topology_sessions : [];
    const counts = Array.isArray(details?.topology_agent_counts) ? details.topology_agent_counts : [];
    const fresh = !isStale && sessions?.freshness === 'fresh' && observed;
    const [selected, setSelected] = useState<string | null>(null);
    const [announcement, setAnnouncement] = useState('');
    const [focusLabel, setFocusLabel] = useState('');
    const [paused, setPaused] = useState(false);
    const [fitted, setFitted] = useState(true);
    const [customizing, setCustomizing] = useState(false);
    const [hidden, setHidden] = useState<string[]>([]);
    const [picker, setPicker] = useState<{agent: AgentTile; anchor: HTMLButtonElement; x: number; y: number} | null>(null);
    const [detail, setDetail] = useState<Detail | null>(null);
    const [canvas, setCanvas] = useState<HTMLDivElement | null>(null);
    const [edges, setEdges] = useState<Edge[]>([]);
    const pickerRef = useRef<HTMLDivElement>(null);
    const detailRef = useRef<HTMLDivElement>(null);
    const detailOrigin = useRef<HTMLElement | null>(null);
    useEffect(() => {
        setSelected(null); setPicker(null); setDetail(null); setCustomizing(false);
        try {const stored = JSON.parse(localStorage.getItem(storageKey) ?? '[]'); setHidden(Array.isArray(stored) ? stored.filter((id): id is string => typeof id === 'string') : []);}
        catch {setHidden([]);}
    }, [storageKey]);
    const selectedKnown = useRef<RuntimeCall | null>(null);
    const currentSelected = selected ? calls.find(c=>c.reference===selected) : undefined;
    if (currentSelected) selectedKnown.current=currentSelected;
    const lastSelected = selectedKnown.current?.reference===selected ? selectedKnown.current : null;
    const modelCalls = selected && !currentSelected && lastSelected ? [...calls,lastSelected] : calls;
    const groups = useMemo(() => buildTopology(catalog, modelCalls, counts), [catalog, modelCalls, counts]);
    const chosen = selected ? currentSelected ? [currentSelected] : lastSelected ? [lastSelected] : [] : calls;
    const motionFresh = fresh && (!selected || !!currentSelected);
    const routeCalls = chosen.filter(c => c.effective_route.kind !== 'unresolved');
    const localRoles = new Set(routeCalls.flatMap(c => c.effective_route.local_components ?? []));
    const sharedLocal = modelCalls.some(c => (c.effective_route.local_components?.length ?? 0) > 0 || c.effective_route.provider_kind === 'local');
    const visible = visibleGroups(groups, hidden, sharedLocal);
    const providers = visible.filter(g => g.kind === 'provider' || g.kind === 'unresolved');
    const pipelines = visible.filter(g => g.kind === 'pipeline');
    const local = visible.find(g => g.id === 'local');
    const forced = groups.filter(g => hidden.includes(g.id) && (g.count > 0 || (g.id === 'local' && sharedLocal)));
    const hiddenCount = groups.filter(g => hidden.includes(g.id) && !visible.includes(g)).length;
    const runtimeActive = routeCalls.some(c => (c.effective_route.local_components?.length ?? 0) > 0 || c.effective_route.provider_kind === 'local');
    const onRoute = (group: TopologyGroup) => group.calls.some(c => chosen.some(row => row.reference === c.reference));
    useEffect(() => {
        const next = selectedStillPresent(selected, calls, fresh, details?.topology_sessions_truncated === true);
        if (selected && !next) {setSelected(null);setAnnouncement('The followed call ended. Showing all observed calls.');}
    }, [selected, calls, fresh, details?.topology_sessions_truncated]);
    function changeHidden(id: string) {
        const next = hidden.includes(id) ? hidden.filter(item => item !== id) : [...hidden, id];
        setHidden(next);
        try {localStorage.setItem(storageKey, JSON.stringify(next.filter(item => groups.some(g => g.configured && g.id === item))));} catch { /* Optional preferences may be unavailable. */ }
    }
    function closePicker() {const origin = picker?.anchor; setPicker(null); origin?.focus();}
    function showDetail(name: string, text: string, href: string) {detailOrigin.current = document.activeElement as HTMLElement;setDetail({name,text,href});}
    function closeDetail() {setDetail(null); detailOrigin.current?.focus();}
    useEffect(() => {if (picker) pickerRef.current?.querySelector<HTMLButtonElement>('button')?.focus();}, [picker]);
    useEffect(() => {if (detail) detailRef.current?.querySelector<HTMLButtonElement>('button')?.focus();}, [detail]);
    function follow(call: RuntimeCall, agent: AgentTile) {setAnnouncement('');setSelected(call.reference); setFocusLabel(agent.name); closePicker();}
    function agentClick(agent: AgentTile, target: HTMLButtonElement) {
        if (!canReadCalls || !agent.calls.length) {showDetail(agent.name, `${agent.enabled ? 'Enabled' : 'Disabled'} agent. ${agent.count ? (fresh ? 'Observed' : 'Last-known') + ` activity: ${agent.count}.` : (fresh ? 'No calls in this session sample.' : 'Current call activity is unverified.')} Routing details are observations, not a call control.`, agent.slug ? '/agents' : '/history'); return;}
        if (agent.calls.length === 1) {follow(agent.calls[0],agent); return;}
        const rect = target.getBoundingClientRect();
        setPicker({agent,anchor:target,x:Math.max(10,Math.min(rect.left,window.innerWidth-280)),y:Math.max(10,Math.min(rect.bottom+6,window.innerHeight-230))});
    }
    useEffect(() => {
        if (!picker) return;
        const dismiss = (event: PointerEvent) => {if (!pickerRef.current?.contains(event.target as Node) && !picker.anchor.contains(event.target as Node)) setPicker(null);};
        const resize = () => {setPicker(null);picker.anchor.focus();};
        document.addEventListener('pointerdown',dismiss);window.addEventListener('resize',resize);document.addEventListener('fullscreenchange',resize);
        return () => {document.removeEventListener('pointerdown',dismiss);window.removeEventListener('resize',resize);document.removeEventListener('fullscreenchange',resize);};
    },[picker]);
    useEffect(() => {if (picker && (!picker.anchor.isConnected || !groups.some(g=>g.agents.some(a=>a.id===picker.agent.id&&a.calls.length>1)))) setPicker(null);},[groups,picker]);
    function componentState(name: string) {
        const row = snapshot?.components[name];
        if (!row) return 'Unverified';
        const label = row.state === 'ready' ? 'Ready' : ['error','unreachable'].includes(row.state) ? 'Needs attention' : row.state === 'degraded' ? 'Degraded' : 'Unverified';
        return isStale || row.freshness !== 'fresh' ? `Last known: ${label.toLowerCase()}` : label;
    }
    function groupState(group: TopologyGroup) {
        if (group.kind !== 'provider') return catalog.state === 'ready' ? 'Configured' : 'Unverified';
        const provider = snapshot?.components.ai_engine?.details?.providers?.[group.name];
        if (!provider || typeof provider.ready !== 'boolean') return 'Unverified';
        return `${isStale || snapshot?.components.ai_engine?.freshness !== 'fresh' ? 'Last known: ' : ''}${provider.ready ? 'Ready' : 'Needs attention'}`;
    }
    useEffect(() => {
        if (!canvas) return;
        let frame = 0;
        const draw = () => {
            const bounds = canvas.getBoundingClientRect();
            const anchor = (id: string) => Array.from(canvas.querySelectorAll<HTMLElement>('[data-anchor]')).find(node => node.dataset.anchor === id)?.getBoundingClientRect();
            const box = (id: string) => {const rect = anchor(id);return rect ? {left:rect.left-bounds.left,top:rect.top-bounds.top,right:rect.right-bounds.left,bottom:rect.bottom-bounds.top,x:(rect.left+rect.right)/2-bounds.left,y:(rect.top+rect.bottom)/2-bounds.top} : null;};
            const result: Edge[] = [];
            const a=box('asterisk'), engine=box('engine'), runtime=box('runtime'), execution=box('local');
            const line=(id:string,path:string,active:boolean)=>result.push({id,path,active});
            if (a && engine) line('ingress',`M${a.right},${a.y} H${(a.right+engine.left)/2} V${engine.y} H${engine.left}`,chosen.length>0);
            if (engine) {
                const zone=box('providers'); const spine=zone ? zone.left-14 : engine.right+14;
                for (const group of providers) {
                    const end=box(group.id);if(!end)continue;
                    const path=providers.length===1 && Math.abs(engine.y-end.y)<2 ? `M${engine.right},${engine.y} H${end.left}` : `M${engine.right},${engine.y} H${spine} V${end.top-8} H${end.x} V${end.top}`;
                    line(group.id,path,onRoute(group));
                }
                for (const group of pipelines) {
                    const end=box(group.id);if(!end)continue;
                    const outer=end.left-12;
                    line('engine:'+group.id,`M${engine.x},${engine.bottom} V${end.top-10} H${outer} V${end.y} H${end.left}`,onRoute(group));
                    const usesLocal=group.calls.some(c=>chosen.some(row=>row.reference===c.reference)&&(c.effective_route.local_components?.length??0)>0);
                    if(runtime && usesLocal) line('runtime:'+group.id,`M${end.right},${end.y} H${(end.right+runtime.left)/2} V${runtime.y} H${runtime.left}`,usesLocal);
                }
                if(runtime && modelCalls.some(c=>c.effective_route.provider_kind==='local')) line('runtime',`M${engine.x},${engine.bottom} V${runtime.top}`,routeCalls.some(c=>c.effective_route.provider_kind==='local'));
                if(runtime && execution && sharedLocal) line('execution',`M${runtime.right},${runtime.y} H${(runtime.right+execution.left)/2} V${execution.y} H${execution.left}`,runtimeActive);
            }
            setEdges(result);
        };
        const schedule=()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(draw);};
        schedule(); const observer=typeof ResizeObserver!=='undefined'?new ResizeObserver(schedule):null;
        observer?.observe(canvas); canvas.querySelectorAll('[data-anchor]').forEach(node=>observer?.observe(node));
        window.addEventListener('resize',schedule);
        return()=>{cancelAnimationFrame(frame);observer?.disconnect();window.removeEventListener('resize',schedule);};
    // Geometry follows content and focus; opacity animation never changes a box.
    },[canvas, catalog, snapshot, selected, hidden, isStale, fitted]);
    const nodeClass=(active:boolean,issue=false)=>`topology-node ${active?'topology-on-route':''} ${issue?'topology-issue':''} ${selected&&!active&&!issue?'topology-not-selected':''}`;
    function agents(group: TopologyGroup) {return <div className="topology-agents">{group.agents.map(agent=>{
        const active=agent.calls.some(c=>chosen.some(row=>row.reference===c.reference));
        return <button key={agent.id} className={`topology-agent ${active?'topology-on-route':''}`} aria-pressed={!!selected&&active} onClick={event=>agentClick(agent,event.currentTarget)} aria-label={`${agent.name} · ${agent.count} ${motionFresh?'active':'last-known'} calls${!agent.calls.length&&agent.count?' · route unavailable':''}`}>
            <span className="topology-agent-name">{agent.name}</span><span className="topology-agent-count">{agent.count ? `${agent.count} ${motionFresh?'active':'last known'}` : agent.enabled?(fresh?'Idle':'Unverified'):'Disabled'}</span>
        </button>;
    })}{!group.agents.length&&<p className="topology-empty">No agents assigned</p>}</div>;}
    function groupCard(group: TopologyGroup) {
        const observed = group.calls.filter(c => chosen.some(row=>row.reference===c.reference));
        const components = group.kind !== 'pipeline' ? undefined : observed.length ? Object.fromEntries((['stt','llm','tts'] as const).map(role=>{const names=[...new Set(observed.map(c=>c.effective_route.components[role]).filter(Boolean))];return [role,names.length===1?names[0]:names.length?'Multiple observed':'Unresolved'];})) : group.components;
        const issue=group.kind==='provider'&&snapshot?.components.ai_engine?.details?.providers?.[group.name]?.ready===false;
        return <section key={group.id} role="group" aria-label={group.name} data-anchor={group.id} data-health={issue?'issue':undefined} className={nodeClass(onRoute(group),issue)}>
        <button className="topology-group-heading" onClick={()=>showDetail(group.name,`${groupState(group)}. ${group.count} ${motionFresh?'observed':'last-known'} calls. Configured groups and observed runtime paths are distinct.`,group.kind==='pipeline'?'/pipelines':'/providers')}><span>{group.kind==='pipeline'?<Layers size={16}/>:<Zap size={16}/>} {group.name}</span><small>{groupState(group)}</small></button>
        {agents(group)}
        {components&&<div className="topology-pipeline-components">{(['stt','llm','tts'] as const).map(role=><div key={role}><small>{role.toUpperCase()}</small><span>{components[role]??'Unresolved'}</span></div>)}</div>}
    </section>;}
    const modelRows=snapshot?.components.local_ai_server?.details?.models;
    const localStale=isStale||snapshot?.components.local_ai_server?.freshness!=='fresh';
    function mainNode(id:string,title:string,icon:ReactNode,component:string,active:boolean) {return <button data-anchor={id} className={`${nodeClass(active,['error','unreachable','degraded'].includes(snapshot?.components[component]?.state??''))} topology-main-node`} onClick={()=>showDetail(title,`${componentState(component)}. ${snapshot?.components[component]?.summary??'No verified observation.'}`,id==='asterisk'?'/asterisk':id==='runtime'?'/models':'/docker')}>
        {icon}<strong>{title}</strong><span>{componentState(component)}</span><small>{snapshot?.components[component]?.age_seconds!=null?`${Math.floor(snapshot.components[component].age_seconds!)}s since sample`:'Observation age unavailable'}</small>
    </button>;}
    const controls=<><button className="topology-control" aria-pressed={paused} onClick={()=>setPaused(value=>!value)}>{paused?'Resume motion':'Pause motion'}</button><button className="topology-control" aria-pressed={fitted} aria-describedby="topology-fit-note" onClick={()=>{setFitted(value=>!value);closePicker();if(canvas?.parentElement)canvas.parentElement.scrollLeft=0;}}>{fitted?'Actual size':'Fit map'}</button></>;
    const toolbar=<div className="topology-toolbar">
        <strong className="topology-map-title">System topology</strong>
        <button className="topology-control" aria-expanded={customizing} onClick={()=>setCustomizing(value=>!value)}>Customize map</button>
        <div className="topology-legend" aria-label="Map legend"><span title="Fresh observation reports ready; health and call routes are separate observations">● Ready</span><span title="An observed call uses this route; activity does not mean every speech stage is speaking simultaneously">● On route</span><span title="An observed component needs attention">● Issue</span><span title="Last-known data; current health and routes are unverified and motion is stopped">● Stale</span></div>
        {!selected&&<span className="topology-follow-hint">Select an agent to follow an observed call route.</span>}
    </div>;
    return <FullscreenPanel titleNode={toolbar} headerRight={controls} headerClassName="topology-compact-header">
        {customizing&&<fieldset className="topology-customize"><legend>Visible groups</legend>{groups.filter(g=>g.configured).map(g=><label key={g.id}><Toggle role="checkbox" checked={!hidden.includes(g.id)} onChange={()=>changeHidden(g.id)}/>{g.name}</label>)}</fieldset>}
        {(hiddenCount>0||forced.length>0)&&<p className="topology-notice">{hiddenCount>0?`${hiddenCount} groups hidden. `:''}{forced.length>0?`${forced.length} temporarily shown for active calls or required local components. `:''}<button className="underline" onClick={()=>{setHidden([]);try{localStorage.removeItem(storageKey);}catch{ /* optional */ }}}>Restore all</button></p>}
        {!fresh&&<p className="topology-notice">Last-known activity · current calls and routes are unverified; motion stopped.</p>}
        {selected&&!currentSelected&&<p className="topology-notice">Selected call is outside the current partial sample. Showing its last-known route.</p>}
        {details?.topology_sessions_truncated&&<p className="topology-notice">Call picker shows a partial sample. Agent counts include all observed calls.</p>}
        <p className="sr-only" role="status">{announcement}</p>
        {selected&&<div className="topology-focus" role="status">Following: {focusLabel} · {selected} · {callDuration(chosen[0]?.started_at ?? null)}<button onClick={()=>setSelected(null)}>Show all</button></div>}
        <div role="region" aria-label="Topology diagram" tabIndex={0} className="topology-scroll overflow-x-auto">
            <p id="topology-fit-note" className="topology-readable-fit-note">The map keeps readable text and square cards. Scroll horizontally on narrow screens.</p>
            <div ref={setCanvas} className="topology-map" data-fit={fitted} data-motion={motionFresh&&!paused?'running':'paused'}>
                <svg className="topology-wires" aria-hidden="true">{edges.map(edge=><path key={edge.id} data-edge={edge.id} d={edge.path} className={edge.active&&motionFresh&&!paused?'topology-flow-active':edge.active?'topology-flow-selected':''}/>)}</svg>
                {mainNode('asterisk','Asterisk',<Phone size={28}/>,'asterisk',chosen.length>0)}
                {mainNode('engine','AI Engine',<Cpu size={28}/>,'ai_engine',chosen.length>0)}
                <div className="topology-provider-zone"><h3>Cloud providers</h3><div className="topology-provider-grid" data-anchor="providers">{providers.map(groupCard)}{!providers.length&&<p className="topology-empty">No visible cloud provider groups</p>}</div></div>
                <div className="topology-pipeline-zone"><h3>Pipelines</h3><div className="topology-pipeline-grid">{pipelines.map(groupCard)}{!pipelines.length&&<p className="topology-empty">No visible modular pipelines</p>}</div></div>
                {mainNode('runtime','Local AI',<Server size={28}/>,'local_ai_server',runtimeActive)}
                <div className="topology-local-zone">{local?<section role="group" aria-label="Fully local agents" data-anchor="local" className={nodeClass(onRoute(local))}>
                    <button className="topology-group-heading" onClick={()=>showDetail('Fully local agents','Agents using the local provider or fully local modular pipeline. Model cards are shared runtime observations; they do not prove an uncaptured per-call component.','/agents')}><span><Server size={16}/> Fully local agents</span><small>{hidden.includes('local')&&sharedLocal?'Required by active pipeline':componentState('local_ai_server')}</small></button>
                    {agents(local)}<div className="topology-local-models">{(['stt','llm','tts'] as const).map((role,index)=>{const model=modelRows?.[role]; const loaded=typeof model?.loaded==='boolean'?model.loaded:null;const Icon=[Mic,MessageSquare,Volume2][index];return <button key={role} className={`topology-model ${localRoles.has(role)?'topology-on-route':''}`} onClick={()=>showDetail(`${role.toUpperCase()} model`,`${localStale?'Last known: ':''}${loaded===true?'Loaded':loaded===false?'Not loaded':'Unverified'}. ${localRoles.has(role)?'Observed call uses this local component.':'No captured dependency for this role.'}`,'/models')}><Icon size={18}/><strong>{role.toUpperCase()}</strong><span>{model?.name??model?.model??'Model name unavailable'}</span><small>{localStale?'Last known: ':''}{loaded===true?'Loaded':loaded===false?'Not loaded':'Unverified'}</small></button>;})}</div>
                </section>:<p className="topology-empty">Local agent group hidden</p>}</div>
                {picker&&createPortal(<div ref={pickerRef} role="dialog" aria-label={`Calls for ${picker.agent.name}`} className="topology-picker" style={{left:picker.x,top:picker.y}} onKeyDown={event=>{if(event.key==='Escape'){event.stopPropagation();closePicker();}}}><div className="flex justify-between gap-2"><strong>{picker.agent.name}</strong><button onClick={closePicker} aria-label="Close call picker"><X size={16}/></button></div>{picker.agent.calls.map(call=><button key={call.reference} onClick={()=>follow(call,picker.agent)} aria-label={`Follow ${call.reference}`}><span>{call.reference}</span><span>{callDuration(call.started_at)} · {fresh?call.status:'Last known'}</span></button>)}</div>,document.body)}
            </div>
        </div>
        {detail&&<div className="topology-detail-backdrop" onClick={closeDetail}><div ref={detailRef} role="dialog" aria-modal="true" aria-label={detail.name} className="topology-detail" onClick={event=>event.stopPropagation()} onKeyDown={event=>{if(event.key==='Escape'){event.stopPropagation();closeDetail();}if(event.key==='Tab'){const focusable=Array.from(event.currentTarget.querySelectorAll<HTMLElement>('button,a[href]'));const first=focusable[0],last=focusable[focusable.length-1];if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}}}}><div className="flex justify-between gap-3"><h3>{detail.name}</h3><button onClick={closeDetail} aria-label="Close details"><X size={18}/></button></div><p>{detail.text}</p><Link to={detail.href}>View settings</Link></div></div>}
    </FullscreenPanel>;
}
export default SystemTopology;
