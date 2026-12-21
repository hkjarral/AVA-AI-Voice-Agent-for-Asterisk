import {useAuth} from '../auth/AuthContext';
import {TranscriptDrawer} from './topology/TranscriptDrawer';
import HelpTooltip from './ui/HelpTooltip';
import {useEffect, useMemo, useRef, useState, type ReactNode} from 'react';
import {Link} from 'react-router-dom';
import {createPortal} from 'react-dom';
import {Phone, Cpu, Server, Zap, Layers, Mic, MessageSquare, Volume2, X} from 'lucide-react';
import {FullscreenPanel} from './ui/FullscreenPanel';
import {Toggle} from './ui/Toggle';
import type {LiveStatusSnapshot} from '../hooks/useLiveStatus';
import {buildTopology, visibleGroups, selectedStillPresent, callDuration, type TopologyCatalog, type RuntimeCall, type TopologyGroup, type AgentTile} from '../utils/topologyModel';
import {providerDisplayName,callStateLabel,localRuntimeHealth,MODEL_NAMES,localCallRoles,activityRole,sessionActivity} from '../utils/topologyPresentation';
import {savedPipelineLLM,pipelineLLMLimits} from '../utils/liveStatus';
import './SystemTopology.css';

type Props = {catalog: TopologyCatalog; snapshot: LiveStatusSnapshot | null; isStale: boolean; canReadCalls: boolean; storageKey: string};
type Detail = {name: string; text: string; href: string; linkLabel:string};
type Edge = {id: string; path: string};
export function SystemTopology({catalog, snapshot, isStale, canReadCalls, storageKey}: Props) {
    const {isAuthenticated,capabilities}=useAuth();
    const canReadTranscript=isAuthenticated&&canReadCalls&&capabilities.includes('calls.content');
    const [transcript,setTranscript]=useState<{call:RuntimeCall;agentName:string;agentSlug:string|null;origin:HTMLButtonElement;key:string}|null>(null);
    const sessions = snapshot?.components.sessions;
    const received = sessions?.details;
    const counterRetained=useRef<{key:string;data:typeof received}>({key:storageKey,data:undefined});
    if(counterRetained.current.key!==storageKey)counterRetained.current={key:storageKey,data:undefined};
    const countersObserved=sessions?.state==='ready'&&received?.reachable!==false;
    if(countersObserved)counterRetained.current.data=received;
    const counterDetails=countersObserved?received:counterRetained.current.data;
    const countersFresh=!isStale&&sessions?.freshness==='fresh'&&countersObserved;
    const retained = useRef<{key:string;data:typeof received}>({key:storageKey,data:undefined});
    if (retained.current.key !== storageKey) retained.current={key:storageKey,data:undefined};
    const available = received?.topology_available === true && (canReadCalls ? Array.isArray(received?.topology_sessions) : Array.isArray(received?.topology_agent_counts));
    const observed = available && sessions?.state === 'ready' && received?.reachable !== false;
    if (observed) retained.current.data = received;
    const details = observed ? received : retained.current.data;
    const calls=useMemo<RuntimeCall[]>(()=>canReadCalls&&Array.isArray(details?.topology_sessions)?details.topology_sessions:[],[canReadCalls,details?.topology_sessions]);
    const counts=useMemo(()=>Array.isArray(details?.topology_agent_counts)?details.topology_agent_counts:[],[details?.topology_agent_counts]);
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
    const mapRegionRef=useRef<HTMLDivElement>(null);
    const pickerRef = useRef<HTMLDivElement>(null);
    const detailRef = useRef<HTMLDivElement>(null);
    const detailOrigin = useRef<HTMLElement | null>(null);
    useEffect(() => {
        setTranscript(null);setSelected(null); setPicker(null); setDetail(null); setCustomizing(false);
        try {const stored = JSON.parse(localStorage.getItem(storageKey) ?? '[]'); setHidden(Array.isArray(stored) ? stored.filter((id): id is string => typeof id === 'string') : []);}
        catch {setHidden([]);}
    }, [storageKey]);
    const selectedKnown = useRef<RuntimeCall | null>(null);
    const currentSelected = selected ? calls.find(c=>c.reference===selected) : undefined;
    if (currentSelected) selectedKnown.current=currentSelected;
    const lastSelected = selectedKnown.current?.reference===selected ? selectedKnown.current : null;
    const modelCalls=useMemo(()=>selected&&!currentSelected&&lastSelected?[...calls,lastSelected]:calls,[selected,currentSelected,lastSelected,calls]);
    const groups = useMemo(() => buildTopology(catalog, modelCalls, counts), [catalog, modelCalls, counts]);
    const chosen = selected ? currentSelected ? [currentSelected] : lastSelected ? [lastSelected] : [] : calls;
    const motionFresh = fresh && (!selected || !!currentSelected);
    const routeCalls = chosen.filter(c => c.effective_route.kind !== 'unresolved');
    const localRoles = new Set(routeCalls.flatMap(localCallRoles));
    const currentLocalRoles=new Set(routeCalls.flatMap(call=>{const role=activityRole(call);return role&&call.route_roles?.[role]==='local'?[role]:[];}));
    const serviceActivity=sessionActivity(counterDetails,canReadCalls&&Array.isArray(details?.topology_sessions)?calls.length:undefined);
    const serviceUsesCounters=['pbx_observed_channels','engine_admitted_sessions'].some(field=>Object.prototype.hasOwnProperty.call(counterDetails??{},field));
    const serviceFresh=serviceUsesCounters?countersFresh:fresh;
    const sharedLocal = modelCalls.some(c => localCallRoles(c).length>0);
    const visible = visibleGroups(groups, hidden, sharedLocal);
    const providers = visible.filter(g => g.kind === 'provider' || g.kind === 'unresolved');
    const pipelines = visible.filter(g => g.kind === 'pipeline');
    const local = visible.find(g => g.id === 'local');
    const forced = groups.filter(g => hidden.includes(g.id) && (g.count > 0 || (g.id === 'local' && sharedLocal)));
    const hiddenCount = groups.filter(g => hidden.includes(g.id) && !visible.includes(g)).length;
    const runtimeActive = routeCalls.some(c => localCallRoles(c).length>0)?true:chosen.some(call=>Object.prototype.hasOwnProperty.call(call,'route_roles')&&(['stt','llm','tts'] as const).some(role=>!call.route_roles?.[role]))||counts.reduce((total:number,row:{count:number})=>total+row.count,0)>calls.length?null:false;
    const onRoute = (group: TopologyGroup) => group.calls.some(c => chosen.some(row => row.reference === c.reference));
    // Activity is rendered immediately; measurements only determine line geometry.
    const activeEdges=new Set<string>();
    const allowedEdges=new Set(['ingress',...providers.map(group=>group.id),...pipelines.map(group=>'engine:'+group.id)]);
    if(chosen.length)activeEdges.add('ingress');
    providers.filter(onRoute).forEach(group=>activeEdges.add(group.id));
    for(const group of pipelines){
        if(onRoute(group))activeEdges.add('engine:'+group.id);
        if(group.calls.some(call=>localCallRoles(call).length>0))allowedEdges.add('runtime:'+group.id);
        if(group.calls.some(call=>chosen.some(row=>row.reference===call.reference)&&localCallRoles(call).length>0))activeEdges.add('runtime:'+group.id);
    }
    if(modelCalls.some(call=>localCallRoles(call).length>0))allowedEdges.add('runtime');
    if(routeCalls.some(call=>localCallRoles(call).length>0))activeEdges.add('runtime');
    if(sharedLocal)allowedEdges.add('execution');
    if(runtimeActive)activeEdges.add('execution');
    useEffect(() => {
        const next = selectedStillPresent(selected, calls, fresh, details?.topology_sessions_truncated === true);
        if (selected && !next) {setSelected(null);setAnnouncement('The followed call ended. Showing all calls.');}
    }, [selected, calls, fresh, details?.topology_sessions_truncated]);
    useEffect(()=>{if(!announcement)return;const timer=setTimeout(()=>setAnnouncement(''),6000);return()=>clearTimeout(timer);},[announcement]);
    function changeHidden(id: string) {
        const next = hidden.includes(id) ? hidden.filter(item => item !== id) : [...hidden, id];
        setHidden(next);
        try {localStorage.setItem(storageKey, JSON.stringify(next.filter(item => groups.some(g => g.configured && g.id === item))));} catch { /* Optional preferences may be unavailable. */ }
    }
    function closePicker() {const origin = picker?.anchor; setPicker(null); origin?.focus();}
    function showDetail(name: string, text: string, href: string) {const targets:Record<string,string>={'/providers':'Open providers','/pipelines':'Open pipelines','/agents':'Open agents','/history':'Open call history','/asterisk':'Open connection checks','/models':'Open models','/docker':'Open containers'};detailOrigin.current = document.activeElement as HTMLElement;setDetail({name,text,href,linkLabel:targets[href]??'Open agent'});}
    function closeDetail() {setDetail(null); detailOrigin.current?.focus();}
    useEffect(() => {if (picker) pickerRef.current?.querySelector<HTMLButtonElement>('button[data-call-choice]')?.focus();}, [picker]);
    useEffect(() => {if (detail) detailRef.current?.querySelector<HTMLButtonElement>('button')?.focus();}, [detail]);
    function callsForAgent(agent:AgentTile) {
        return agent.slug&&catalog.agents.some(row=>row.slug===agent.slug)?calls.filter(row=>row.agent_slug===agent.slug):agent.calls;
    }
    function closeTranscript() {const origin=transcript?.origin;setTranscript(null);origin?.focus({preventScroll:true});}
    function follow(call: RuntimeCall, agent: AgentTile, origin:HTMLButtonElement) {
        setAnnouncement('');setSelected(call.reference);setFocusLabel(agent.name);closePicker();
        if(canReadTranscript)setTranscript({call,agentName:agent.name,agentSlug:agent.slug,origin,key:storageKey});
    }
    function agentClick(agent: AgentTile, target: HTMLButtonElement) {
        if (!canReadCalls || !agent.calls.length) {showDetail(agent.name, `${agent.enabled ? 'Enabled' : 'Disabled'} agent. ${agent.count ? `${agent.count} ${fresh?'active':'last-known'} call${agent.count===1?'':'s'}.` : fresh ? 'No active calls.' : 'Current call activity is not available.'}`, agent.slug ? `/agents/${encodeURIComponent(agent.slug)}/edit` : '/history'); return;}
        const agentCalls=callsForAgent(agent);
        if (agentCalls.length === 1) {follow(agentCalls[0],agent,target); return;}
        const rect = target.getBoundingClientRect();
        setPicker({agent:{...agent,calls:agentCalls},anchor:target,x:Math.max(10,Math.min(rect.left,window.innerWidth-280)),y:Math.max(10,Math.min(rect.bottom+6,window.innerHeight-230))});
    }
    useEffect(()=>{if(!canReadTranscript)setTranscript(null);},[canReadTranscript]);
    useEffect(()=>{if(!isAuthenticated||!canReadCalls){setSelected(null);setPicker(null);selectedKnown.current=null;}},[isAuthenticated,canReadCalls]);
    useEffect(() => {
        if (!picker) return;
        const dismiss = (event: PointerEvent) => {if (!pickerRef.current?.contains(event.target as Node) && !picker.anchor.contains(event.target as Node)) setPicker(null);};
        const resize = () => {setPicker(null);picker.anchor.focus();};
        const scroll=(event:Event)=>{if(!(event.target instanceof Node)||!pickerRef.current?.contains(event.target))resize();};
        document.addEventListener('pointerdown',dismiss);window.addEventListener('resize',resize);document.addEventListener('fullscreenchange',resize);window.addEventListener('scroll',scroll,true);
        return () => {document.removeEventListener('pointerdown',dismiss);window.removeEventListener('resize',resize);document.removeEventListener('fullscreenchange',resize);window.removeEventListener('scroll',scroll,true);};
    },[picker]);
    useEffect(() => {if (picker && (!picker.anchor.isConnected || !groups.some(g=>g.agents.some(a=>a.id===picker.agent.id&&(a.slug&&catalog.agents.some(row=>row.slug===a.slug)?calls.filter(row=>row.agent_slug===a.slug):a.calls).length>1)))) setPicker(null);},[groups,picker,catalog.agents,calls]);
    const unidentifiedCalls=Math.max(0,counts.reduce((sum:number,row:{count:number})=>sum+row.count,0)-modelCalls.length);
    const localHealth=localRuntimeHealth(catalog,modelCalls,snapshot?.components.local_ai_server,unidentifiedCalls);
    function groupLabel(group:TopologyGroup){return group.kind==='provider'?providerDisplayName(group.name,group.providerKind??catalog.providers.find(p=>p.name===group.name)?.kind):group.name;}
    function componentState(name: string) {
        if(name==='local_ai_server')return `${localHealth.required.length&&(isStale||snapshot?.components[name]?.freshness!=='fresh')?'Last known: ':''}${localHealth.label}`;
        const row = snapshot?.components[name];
        if (!row) return 'Not checked';
        const label = row.state === 'ready' ? 'Ready' : ['error','unreachable'].includes(row.state) ? 'Needs attention' : row.state === 'degraded' ? 'Degraded' : 'Not checked';
        return isStale || row.freshness !== 'fresh' ? `Last known: ${label.toLowerCase()}` : label;
    }
    function groupState(group: TopologyGroup) {
        if(group.kind==='unresolved')return 'Route not identified';
        if(!group.configured)return catalog.state==='ready'?'Not in current configuration':'Settings not available';
        if (group.kind !== 'provider') return catalog.state === 'ready' ? 'Configured' : 'Not checked';
        const provider = snapshot?.components.ai_engine?.details?.providers?.[group.name];
        if (!provider || typeof provider.ready !== 'boolean') return 'Not checked';
        return `${isStale || snapshot?.components.ai_engine?.freshness !== 'fresh' ? 'Last known: ' : ''}${provider.ready ? 'Ready' : 'Needs attention'}`;
    }
    const anchorKey=visible.map(group=>group.id).join('|');
    const routeKey=JSON.stringify({chosen:chosen.map(call=>[call.reference,call.effective_route,call.route_roles]),groups:visible.map(group=>[group.id,group.calls.map(call=>[call.reference,call.route_roles])])});
    const geometryData=useRef({providers,pipelines,modelCalls,sharedLocal});
    geometryData.current={providers,pipelines,modelCalls,sharedLocal};
    const scheduleGeometry=useRef<()=>void>(()=>{});
    useEffect(() => {
        if (!canvas) return;
        let frame = 0;
        const draw = () => {
            const {providers,pipelines,modelCalls,sharedLocal}=geometryData.current;
            const bounds = canvas.getBoundingClientRect();
            const anchor = (id: string) => Array.from(canvas.querySelectorAll<HTMLElement>('[data-anchor]')).find(node => node.dataset.anchor === id)?.getBoundingClientRect();
            const box = (id: string) => {const rect = anchor(id);return rect ? {left:rect.left-bounds.left,top:rect.top-bounds.top,right:rect.right-bounds.left,bottom:rect.bottom-bounds.top,x:(rect.left+rect.right)/2-bounds.left,y:(rect.top+rect.bottom)/2-bounds.top} : null;};
            const result: Edge[] = [];
            const a=box('asterisk'), engine=box('engine'), runtime=box('runtime'), execution=box('local');
            const line=(id:string,path:string)=>result.push({id,path});
            if (a && engine) line('ingress',`M${a.right},${a.y} H${(a.right+engine.left)/2} V${engine.y} H${engine.left}`);
            if (engine) {
                const zone=box('providers'); const spine=zone ? zone.left-14 : engine.right+14;
                for (const group of providers) {
                    const end=box(group.id);if(!end)continue;
                    const path=providers.length===1 && Math.abs(engine.y-end.y)<2 ? `M${engine.right},${engine.y} H${end.left}` : `M${engine.right},${engine.y} H${spine} V${end.top-8} H${end.x} V${end.top}`;
                    line(group.id,path);
                }
                for (const group of pipelines) {
                    const end=box(group.id);if(!end)continue;
                    const outer=end.left-12;
                    line('engine:'+group.id,`M${engine.x},${engine.bottom} V${end.top-10} H${outer} V${end.y} H${end.left}`);
                    const usesLocal=group.calls.some(c=>localCallRoles(c).length>0);
                    if(runtime && usesLocal) line('runtime:'+group.id,`M${end.right},${end.y} H${(end.right+runtime.left)/2} V${runtime.y} H${runtime.left}`);
                }
                if(runtime && modelCalls.some(c=>localCallRoles(c).length>0)) line('runtime',`M${engine.x},${engine.bottom} V${runtime.top}`);
                if(runtime && execution && sharedLocal) line('execution',`M${runtime.right},${runtime.y} H${(runtime.right+execution.left)/2} V${execution.y} H${execution.left}`);
            }
            setEdges(result);
        };
        const schedule=()=>{cancelAnimationFrame(frame);frame=requestAnimationFrame(draw);};
        scheduleGeometry.current=schedule;
        schedule(); const observer=typeof ResizeObserver!=='undefined'?new ResizeObserver(schedule):null;
        observer?.observe(canvas); canvas.querySelectorAll('[data-anchor]').forEach(node=>observer?.observe(node));
        window.addEventListener('resize',schedule);
        return()=>{scheduleGeometry.current=()=>{};cancelAnimationFrame(frame);observer?.disconnect();window.removeEventListener('resize',schedule);};
    // ResizeObserver follows wrapping and element sizes. Clock ages never rebuild it.
    },[canvas,anchorKey]);
    useEffect(()=>scheduleGeometry.current(),[routeKey,fitted,selected]);

    const nodeClass=(active:boolean|null,issue=false)=>`topology-node ${active?'topology-on-route':''} ${issue?'topology-issue':''} ${selected&&!active&&!issue?'topology-not-selected':''}`;
    function agents(group: TopologyGroup) {return <div className="topology-agents">{group.agents.map(agent=>{
        const active=agent.calls.some(c=>chosen.some(row=>row.reference===c.reference));
        return <button key={agent.id} className={`topology-agent ${active?'topology-on-route':''}`} aria-pressed={!!selected&&active} onClick={event=>agentClick(agent,event.currentTarget)} aria-label={`${agent.name} · ${details?`${agent.count} ${motionFresh?'active':'last-known'} call${agent.count===1?'':'s'}`:'Call activity unavailable'}${!agent.calls.length&&agent.count?' · route unavailable':''}`}>
            <span className="topology-agent-name">{agent.name}</span><span className="topology-agent-count">{agent.count ? `${agent.count} ${motionFresh?'active':'last known'}` : agent.enabled?(fresh?'Idle':'Not checked'):'Disabled'}</span>
        </button>;
    })}{!group.agents.length&&<p className="topology-empty">No agents assigned</p>}</div>;}
    function groupCard(group: TopologyGroup) {
        const observed = group.calls.filter(c => chosen.some(row=>row.reference===c.reference));
        const components = group.kind !== 'pipeline' ? undefined : observed.length ? Object.fromEntries((['stt','llm','tts'] as const).map(role=>{const names=[...new Set(observed.map(c=>c.effective_route.components[role]).filter(Boolean))];return [role,names.length===1?names[0]:names.length?'More than one':'Not identified'];})) : group.components;
        const issue=group.kind==='provider'&&snapshot?.components.ai_engine?.details?.providers?.[group.name]?.ready===false;
        return <section key={group.id} role="group" aria-label={groupLabel(group)} data-anchor={group.id} data-health={issue?'issue':undefined} className={nodeClass(onRoute(group),issue)}>
        <button className="topology-group-heading" onClick={()=>showDetail(groupLabel(group),`${groupState(group)}. ${details?`${group.count} ${motionFresh?'active':'last-known'} call${group.count===1?'':'s'}.`:'Call activity unavailable.'}`,group.kind==='unresolved'?'/history':group.kind==='pipeline'?'/pipelines':'/providers')}><span>{group.kind==='pipeline'?<Layers size={16}/>:<Zap size={16}/>} {groupLabel(group)}</span><small>{groupState(group)}</small></button>
        {agents(group)}
        {components&&<div className="topology-pipeline-components">{(['stt','llm','tts'] as const).map(role=><div key={role} className={`${observed.some(call=>call.route_roles?.[role]&&call.route_roles[role]!=='none'&&call.effective_route.components[role])?'topology-on-route':''} ${observed.some(call=>activityRole(call)===role&&call.route_roles?.[role]&&call.route_roles[role]!=='none'&&call.effective_route.components[role])?'topology-current':''}`}><small>{role.toUpperCase()}</small><span>{components[role]??'Not identified'}</span></div>)}</div>}
    </section>;}
    const modelRows=snapshot?.components.local_ai_server?.details?.models;
    const pipelineLLM=savedPipelineLLM(snapshot?.components.local_ai_server?.details);
    const localStale=isStale||snapshot?.components.local_ai_server?.freshness!=='fresh';
    function mainNode(id:string,title:string,icon:ReactNode,component:string,active:boolean|null,current=active===true) {return <button data-anchor={id} data-service-stale={id==='runtime'?undefined:!serviceFresh} data-service-motion={id==='runtime'?undefined:serviceFresh&&!paused?'running':'paused'} data-activity={active===null?'unknown':active?'in-use':'idle'} className={`${nodeClass(active,component==='local_ai_server'?localHealth.issue:['error','unreachable','degraded'].includes(snapshot?.components[component]?.state??''))} ${current?'topology-current':''} topology-main-node`} onClick={()=>showDetail(title,`${componentState(component)}. ${component==='local_ai_server'?'Only models needed by your agents are checked.':snapshot?.components[component]?.summary??'No current status is available.'}`,id==='asterisk'?'/asterisk':id==='runtime'?'/models':'/docker')}>
        {icon}<strong>{title}</strong><span>{componentState(component)}</span><small>{snapshot?.components[component]?.age_seconds!=null?`${Math.floor(snapshot.components[component].age_seconds!)}s since last check`:'Last check time unavailable'}</small>
    </button>;}
    const pickerCalls=picker?callsForAgent(picker.agent):[];
    const transcriptCalls=transcript?(transcript.agentSlug&&catalog.agents.some(agent=>agent.slug===transcript.agentSlug)?[...calls.filter(call=>call.agent_slug===transcript.agentSlug&&call.reference!==transcript.call.reference),calls.find(call=>call.reference===transcript.call.reference)??transcript.call]:[transcript.call]):[];
    const transcriptGroup=transcript?buildTopology(catalog,[transcript.call]).find(group=>group.calls.some(call=>call.reference===transcript.call.reference)):undefined;
    const controls=<><button className="topology-control" aria-pressed={paused} onClick={()=>setPaused(value=>!value)}>{paused?'Resume motion':'Pause motion'}</button><button className="topology-control" aria-pressed={fitted} aria-describedby="topology-fit-note" onClick={()=>{setFitted(value=>!value);closePicker();if(canvas?.parentElement)canvas.parentElement.scrollLeft=0;}}>{fitted?'Actual size':'Fit map'}</button></>;
    const toolbar=<div className="topology-toolbar">
        <strong className="topology-map-title">System topology</strong>
        <button className="topology-control" aria-expanded={customizing} onClick={()=>setCustomizing(value=>!value)}>Customize map</button>
        <div role="group" className="topology-legend" aria-label="Map legend"><span title="The last check reports ready. A ready service may be idle.">● Ready</span><span title="A call uses this route. The whole route stays highlighted while the call continues.">● On route</span><span title="This service needs attention">● Issue</span><span title="The last update is old. Animation is paused until a new update arrives.">● Stale</span></div>
        {!selected&&<span className="topology-follow-hint">Select an agent to follow a call{canReadTranscript?' and open its transcript':''}.</span>}
    </div>;
    return <FullscreenPanel titleNode={toolbar} headerRight={controls} headerClassName="topology-compact-header">
        {customizing&&<fieldset className="topology-customize"><legend>Visible groups</legend>{groups.filter(g=>g.configured).map(g=><div key={g.id} className="flex items-center gap-1"><label key={g.id}><Toggle role="checkbox" checked={!hidden.includes(g.id)} onChange={()=>changeHidden(g.id)}/>{groupLabel(g)}</label><HelpTooltip ariaLabel="Help for this setting" content="Show or hide this group on the topology map. Active calls may temporarily reveal a hidden group."/></div>)}</fieldset>}
        {(hiddenCount>0||forced.length>0)&&<p className="topology-notice">{hiddenCount>0?`${hiddenCount} group${hiddenCount===1?'':'s'} hidden. `:''}{forced.length>0?`${forced.length} group${forced.length===1?'':'s'} temporarily shown because calls need them. `:''}<button className="underline" onClick={()=>{setHidden([]);try{localStorage.removeItem(storageKey);}catch{ /* optional */ }}}>Restore all</button></p>}
        {!fresh&&<p className="topology-notice">Last-known activity · waiting for a current call update; animation is paused.</p>}
        {selected&&!currentSelected&&<p className="topology-notice">This call was not included in the latest update. Its earlier route is shown.</p>}
        {details?.topology_sessions_truncated&&<p className="topology-notice">Not all calls are listed. Agent totals still include every call.</p>}
        {announcement&&<p className="topology-notice" role="status">{announcement}</p>}
        {(selected||transcript&&canReadTranscript)&&<div className="topology-focus" role="status">{selected?<>Following: {focusLabel} · {selected} · {callDuration(chosen[0]?.started_at ?? null)}</>:'Showing all calls'}<button onClick={()=>{setTranscript(null);setSelected(null);mapRegionRef.current?.focus();}}>Show all</button></div>}
        <div ref={mapRegionRef} role="region" aria-label="Topology diagram" tabIndex={0} className="topology-scroll overflow-x-auto">
            <p id="topology-fit-note" className="topology-readable-fit-note">The map keeps readable text and square cards. Scroll horizontally on narrow screens.</p>
            <div ref={setCanvas} className="topology-map" data-fit={fitted} data-motion={motionFresh&&!paused?'running':'paused'} data-stale={!motionFresh}>
                <svg className="topology-wires" aria-hidden="true">{edges.filter(edge=>allowedEdges.has(edge.id)).map(edge=><path key={edge.id} data-edge={edge.id} d={edge.path} className={activeEdges.has(edge.id)&&motionFresh&&!paused?'topology-flow-active':activeEdges.has(edge.id)?'topology-flow-selected':''}/>)}</svg>
                {mainNode('asterisk','Asterisk',<Phone size={28}/>,'asterisk',serviceActivity.asterisk)}
                {mainNode('engine','AI Engine',<Cpu size={28}/>,'ai_engine',serviceActivity.engine)}
                <div className="topology-provider-zone"><h3>Cloud providers</h3><div className="topology-provider-grid" data-anchor="providers">{providers.map(groupCard)}{!providers.length&&<p className="topology-empty">No visible cloud provider groups</p>}</div></div>
                <div className="topology-pipeline-zone"><h3>Pipelines</h3><div className="topology-pipeline-grid">{pipelines.map(groupCard)}{!pipelines.length&&<p className="topology-empty">No visible modular pipelines</p>}</div></div>
                {mainNode('runtime','Local AI',<Server size={28}/>,'local_ai_server',runtimeActive,currentLocalRoles.size>0)}
                <div className="topology-local-zone">{local?<section role="group" aria-label="Fully local agents" data-anchor="local" className={nodeClass(onRoute(local))}>
                    <button className="topology-group-heading" onClick={()=>showDetail('Fully local agents','Agents that run locally. These models are shared by the agents and pipelines that need them.','/agents')}><span><Server size={16}/> Fully local agents</span><small>{hidden.includes('local')&&sharedLocal?'Required by active pipeline':componentState('local_ai_server')}</small></button>
                    {agents(local)}<div className="topology-local-models">{(['stt','llm','tts'] as const).map((role,index)=>{const model=modelRows?.[role]; const loaded=typeof model?.loaded==='boolean'?model.loaded:null;const Icon=[Mic,MessageSquare,Volume2][index];const viaPipeline=role==='llm'&&pipelineLLM&&localHealth.usageKnown&&!localHealth.required.includes('llm')?pipelineLLM:null;return <button key={role} title={MODEL_NAMES[role]} className={`topology-model ${localRoles.has(role)?'topology-on-route':''} ${currentLocalRoles.has(role)?'topology-current':''} ${localHealth.missing.includes(role)?'topology-issue':''}`} onClick={()=>showDetail(`${MODEL_NAMES[role]} model`,viaPipeline?`Not used: Local AI runs in minimal mode. Saved configuration: ${viaPipeline.provider} from pipeline ${viaPipeline.pipeline}: ${pipelineLLMLimits(viaPipeline)}.`:`${localStale?'Last known: ':''}${loaded===true?'Loaded':loaded===false?'Not loaded':'Not checked'}. ${localRoles.has(role)?'This call uses this model.':localHealth.required.includes(role)?localHealth.usageKnown?'An agent or pipeline needs this model.':'Model usage is not available.':localHealth.usageKnown?'Your agents do not need this model.':'Model usage is not available.'}`,'/models')}><Icon size={18}/><strong>{role.toUpperCase()}</strong><span>{model?.name??model?.model??'Model name unavailable'}</span><small>{viaPipeline?'Not used':<>{localHealth.required.includes(role)&&localStale?'Last known: ':''}{!localHealth.required.includes(role)?localHealth.usageKnown?'Not needed':'Not checked':localHealth.missing.includes(role)?'Unavailable':loaded===true?'Loaded':'Status unavailable'}</>}</small></button>;})}</div>
                </section>:<p className="topology-empty">Local agent group hidden</p>}</div>
                {picker&&createPortal(<div ref={pickerRef} role="dialog" aria-label={`Calls for ${picker.agent.name}`} className="topology-picker" style={{left:picker.x,top:picker.y}} onKeyDown={event=>{if(event.key==='Escape'){event.stopPropagation();closePicker();}}}><div className="flex justify-between gap-2"><strong>{picker.agent.name}</strong><button onClick={closePicker} aria-label="Close call picker"><X size={16}/></button></div>{pickerCalls.map(call=><button data-call-choice key={call.reference} onClick={()=>follow(call,picker.agent,picker.anchor)} aria-label={`Follow ${call.reference}`}><span>{call.reference}</span><span>{callDuration(call.started_at)} · {fresh?callStateLabel(call):'Last known'}</span></button>)}</div>,document.body)}
            </div>
        </div>
        {transcript&&canReadTranscript&&transcript.key===storageKey&&<TranscriptDrawer reference={transcript.call.reference} agentName={transcript.agentName} routeLabel={transcriptGroup?groupLabel(transcriptGroup):'Unresolved route'} calls={transcriptCalls} onSelectCall={reference=>{const call=transcriptCalls.find(row=>row.reference===reference);if(!call)return;setTranscript({...transcript,call});setSelected(call.reference);setFocusLabel(transcript.agentName);}} onClose={closeTranscript}/>}
        {detail&&<div className="topology-detail-backdrop" onClick={closeDetail}><div ref={detailRef} role="dialog" aria-modal="true" aria-label={detail.name} className="topology-detail" onClick={event=>event.stopPropagation()} onKeyDown={event=>{if(event.key==='Escape'){event.stopPropagation();closeDetail();}if(event.key==='Tab'){const focusable=Array.from(event.currentTarget.querySelectorAll<HTMLElement>('button,a[href]'));const first=focusable[0],last=focusable[focusable.length-1];if(event.shiftKey&&document.activeElement===first){event.preventDefault();last?.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first?.focus();}}}}><div className="flex justify-between gap-3"><h3>{detail.name}</h3><button onClick={closeDetail} aria-label="Close details"><X size={18}/></button></div><p>{detail.text}</p><Link to={detail.href}>{detail.linkLabel}</Link></div></div>}
    </FullscreenPanel>;
}
export default SystemTopology;
