import type {RuntimeCall,TopologyCatalog} from './topologyModel';
export const MODEL_ROLES=['stt','llm','tts'] as const;
export type ModelRole=typeof MODEL_ROLES[number];
export const MODEL_NAMES:Record<ModelRole,string>={stt:'Speech recognition',llm:'Language model',tts:'Speech output'};
const PROVIDER_NAMES:Record<string,string>={google_live:'Google Live',openai_realtime:'OpenAI Realtime',deepgram:'Deepgram',elevenlabs_agent:'ElevenLabs Agent',grok:'Grok',local:'Local AI'};
export function providerDisplayName(name:string,kind?:string|null) {
    if (PROVIDER_NAMES[name]) return PROVIDER_NAMES[name];
    const words=name.replace(/[_-]+/g,' ').trim();
    return words ? words[0].toUpperCase()+words.slice(1) : PROVIDER_NAMES[kind??'']??'Provider';
}
export function localCallRoles(call:RuntimeCall): ModelRole[] {
    if(!Object.prototype.hasOwnProperty.call(call,'route_roles')) {
        if(call.effective_route.provider_kind==='local')return [...MODEL_ROLES];
        return MODEL_ROLES.filter(role=>call.effective_route.local_components?.includes(role));
    }
    return MODEL_ROLES.filter(role=>call.route_roles?.[role]==='local');
}
export function activityRole(call:RuntimeCall): ModelRole | null {
    if(!call.last_activity || !Number.isFinite(Date.parse(call.last_activity.at)))return null;
    return ({listening:'stt',processing:'llm',speaking:'tts'} as const)[call.last_activity.state as 'listening'|'processing'|'speaking']??null;
}
export function sessionActivity(details?:Record<string,unknown>,legacyCallCount?:number) {
    if(!['pbx_observed_channels','engine_admitted_sessions'].some(field=>Object.prototype.hasOwnProperty.call(details??{},field))) {
        const active=legacyCallCount===undefined?null:legacyCallCount>0;
        return {asterisk:active,engine:active};
    }
    const count=(value:unknown)=>typeof value==='number'&&Number.isInteger(value)&&value>=0?value:null;
    const pbx=count(details?.pbx_observed_channels),admitted=count(details?.engine_admitted_sessions);
    return {asterisk:(pbx!==null&&pbx>0)||(admitted!==null&&admitted>0)?true:pbx!==null&&admitted!==null?false:null,engine:admitted===null?null:admitted>0};
}
export function callStateLabel(call:RuntimeCall) {
    const states:Record<string,string>={greeting:'Greeting caller',listening:'Listening',processing:'Preparing a reply',speaking:'Speaking'};
    return states[call.conversation_state]??(['initializing','external_media_created','websocket_media_connected'].includes(call.status)?'Connecting':'In progress');
}
type LocalComponent={state:string;details:{pipeline_llm?:{builtin_llm_needed?:boolean;usage_valid_for_ms?:number}|null;models?:Partial<Record<ModelRole,{loaded?:boolean}>>;runtime_mode?:string|null}};
export function localRuntimeHealth(catalog:TopologyCatalog,calls:RuntimeCall[],component?:LocalComponent,unidentifiedCalls=0) {
    const needed=new Set<ModelRole>();
    let usageKnown=catalog.state==='ready'&&unidentifiedCalls===0;
    // These lists are server-proven configured dependencies, never inferred from names.
    for (const pipeline of catalog.pipelines) if (pipeline.enabled!==false) {
        if(!Array.isArray(pipeline.local_components)||pipeline.component_kinds&&MODEL_ROLES.some(role=>pipeline.component_kinds?.[role]==null))usageKnown=false;
        for (const role of pipeline.local_components??[]) needed.add(role);
    }
    if(catalog.agents.some(agent=>agent.enabled&&agent.route.kind==='unresolved'))usageKnown=false;
    for (const agent of catalog.agents) if (agent.enabled&&agent.route.kind==='provider'&&catalog.providers.some(provider=>provider.name===agent.route.provider_instance&&provider.kind==='local'&&provider.full_agent)) MODEL_ROLES.forEach(role=>needed.add(role));
    for (const call of calls) {
        if(call.effective_route.kind==='unresolved'||call.effective_route.mode==='unresolved')usageKnown=false;
        if(Object.prototype.hasOwnProperty.call(call,'route_roles')&&MODEL_ROLES.some(role=>!call.route_roles?.[role]))usageKnown=false;
        for (const role of localCallRoles(call)) needed.add(role);
    }
    if(component?.details?.pipeline_llm?.builtin_llm_needed===true&&!needed.has('llm'))usageKnown=false;
    const usage=component?.details?.pipeline_llm;
    if(usage?.builtin_llm_needed===false&&!(typeof usage.usage_valid_for_ms==='number'&&Number.isFinite(usage.usage_valid_for_ms)&&usage.usage_valid_for_ms>0)){usageKnown=false;needed.add('llm');}
    const required=MODEL_ROLES.filter(role=>needed.has(role));
    const models=component?.details?.models;
    const offline=['error','unreachable'].includes(component?.state??'');
    const missing=required.filter(role=>offline||models?.[role]?.loaded===false);
    const unknown=required.filter(role=>!offline&&typeof models?.[role]?.loaded!=='boolean');
    const known=usageKnown||required.length>0;
    const label=!known?'Usage not available':!required.length?'Not used by any agent':missing.length===1?`${MODEL_NAMES[missing[0]]} unavailable`:missing.length?'Needed models unavailable':unknown.length?'Model status unavailable':!usageKnown&&required.length<3?'Some model needs are unknown':'Ready';
    return {required,missing,unknown,label,usageKnown,issue:missing.length>0,runtimeMode:component?.details?.runtime_mode??null};
}
