import {describe,it,expect} from 'vitest';
import {localRuntimeHealth,providerDisplayName,callStateLabel,activityRole,localCallRoles,sessionActivity} from './topologyPresentation';
import {catalog,call} from '../tests/fixtures/topology';
describe('plain topology health',()=>{
 it('does not flag unused Local AI or an unneeded minimal-mode language model',()=>{
  const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};
  expect(localRuntimeHealth(remote,[],{state:'unreachable',details:{runtime_mode:'minimal',models:{llm:{loaded:false}}}}).label).toBe('Not used by any agent');
  const hybrid={...remote,pipelines:[{...catalog.pipelines[0],enabled:true,local_components:['stt','tts'] as ('stt'|'tts')[]}]};
  const health=localRuntimeHealth(hybrid,[],{state:'degraded',details:{runtime_mode:'minimal',models:{stt:{loaded:true},tts:{loaded:true},llm:{loaded:false}}}});
  expect(health.label).toBe('Ready');expect(health.issue).toBe(false);expect(health.required).toEqual(['stt','tts']);
 });
 it('reports only the needed missing model and never guesses locality from component names',()=>{
  const hybrid={...catalog,agents:[catalog.agents[0]],pipelines:[{...catalog.pipelines[0],enabled:true,local_components:['stt','tts'] as ('stt'|'tts')[]}]};
  const health=localRuntimeHealth(hybrid,[],{state:'degraded',details:{models:{stt:{loaded:false},tts:{loaded:true},llm:{loaded:false}}}});
  expect(health.label).toBe('Speech recognition unavailable');expect(health.missing).toEqual(['stt']);
  expect(localRuntimeHealth({...hybrid,pipelines:[]},[{...call,effective_route:{...call.effective_route,kind:'pipeline',local_components:[],mode:'unresolved'}}],{state:'ready',details:{}}).required).toEqual([]);
 });
 it('excludes disabled local pipelines and keeps missing usage/model evidence unknown',()=>{
  const remote={...catalog,agents:[catalog.agents[0]],pipelines:[{...catalog.pipelines[0],enabled:false,local_components:['stt'] as ('stt')[]}]};
  expect(localRuntimeHealth(remote,[],{state:'unreachable',details:{}}).label).toBe('Not used by any agent');
  expect(localRuntimeHealth({...remote,state:'unavailable'},[],undefined).label).toBe('Usage not available');
  const required={...remote,pipelines:[{...remote.pipelines[0],enabled:true}]};
  expect(localRuntimeHealth(required,[],{state:'ready',details:{models:{}}}).label).toBe('Model status unavailable');
 });
 it('requires all local-provider models and retains live local needs after configuration changes',()=>{
  expect(localRuntimeHealth(catalog,[],{state:'ready',details:{models:{}}}).required).toEqual(['stt','llm','tts']);
  const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};
  const active={...call,route_roles:{stt:'local',llm:'cloud',tts:'local'} as const,effective_route:{...call.effective_route,kind:'pipeline' as const,mode:'hybrid' as const,local_components:['stt','tts'] as ('stt'|'tts')[]}};
  expect(localRuntimeHealth(remote,[active],{state:'ready',details:{models:{}}}).required).toEqual(['stt','tts']);
  expect(localRuntimeHealth(remote,[{...call,route_roles:{stt:'local',llm:'local',tts:'local'},effective_route:{...call.effective_route,provider_kind:'local'}}],{state:'ready',details:{models:{}}}).required).toEqual(['stt','llm','tts']);
  expect(localRuntimeHealth({...remote,agents:[{...catalog.agents[1],enabled:false}]},[],{state:'unreachable',details:{}}).label).toBe('Not used by any agent');
 });
 it('cannot prove Local AI unused when routes or counted calls are unidentified',()=>{
  const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};
  expect(localRuntimeHealth(remote,[{...call,effective_route:{...call.effective_route,kind:'unresolved',mode:'unresolved'}}],{state:'ready',details:{}}).label).toBe('Usage not available');
  expect(localRuntimeHealth(remote,[],{state:'ready',details:{}},2).label).toBe('Usage not available');
 });
 it('uses readable provider and call state names',()=>{
  expect(providerDisplayName('google_live','google_live')).toBe('Google Live');
  expect(providerDisplayName('east_desk','google_live')).toBe('East desk');
  expect(callStateLabel({...call,status:'audiosocket_bound',conversation_state:'listening'})).toBe('Listening');
 });
});

describe('observed route activity',()=>{
 it('keeps PBX pre-admission and engine admission independent and unknown data unknown',()=>{
  expect(sessionActivity({pbx_observed_channels:1,engine_admitted_sessions:0})).toEqual({asterisk:true,engine:false});
  expect(sessionActivity({pbx_observed_channels:0,engine_admitted_sessions:2})).toEqual({asterisk:true,engine:true});
  expect(sessionActivity({})).toEqual({asterisk:null,engine:null});
  expect(sessionActivity({pbx_observed_channels:0})).toEqual({asterisk:null,engine:null});
 });
 it('uses explicit per-session roles for cloud, local, mixed and fully local routes',()=>{
  for(const [roles,expected] of [[{stt:'provider',llm:'provider',tts:'provider'},[]],[{stt:'local',llm:'local',tts:'local'},['stt','llm','tts']],[{stt:'local',llm:'cloud',tts:'local'},['stt','tts']],[{stt:'none',llm:'local',tts:'none'},['llm']]] as const){
   expect(localCallRoles({...call,route_roles:roles})).toEqual(expected);
  }
  expect(localCallRoles({...call,route_roles:{},effective_route:{...call.effective_route,provider_kind:'local',local_components:['stt','llm','tts']}})).toEqual([]);
 });
 it('maps only timestamped current activity and never invents a greeting stage',()=>{
  for(const [state,expected] of [['listening','stt'],['processing','llm'],['speaking','tts'],['greeting',null]] as const){
   expect(activityRole({...call,last_activity:{state,at:call.observed_at}})).toBe(expected);
  }
  expect(activityRole(call)).toBeNull();
  expect(activityRole({...call,last_activity:{state:'listening',at:'unknown'}})).toBeNull();
 });
 it('requires runtime role proof for active model health after configured routes change',()=>{
  const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};
  expect(localRuntimeHealth(remote,[{...call,route_roles:{},effective_route:{...call.effective_route,provider_kind:'local',local_components:['stt']}}]).required).toEqual([]);
  expect(localRuntimeHealth(remote,[{...call,route_roles:{stt:'local',llm:'cloud',tts:'local'}}]).required).toEqual(['stt','tts']);
 });
});

describe('legacy activity compatibility',()=>{
 it('uses the observed legacy call count only when both counters are wholly absent',()=>{
  expect(sessionActivity({},2)).toEqual({asterisk:true,engine:true});expect(sessionActivity({},0)).toEqual({asterisk:false,engine:false});expect(sessionActivity()).toEqual({asterisk:null,engine:null});
  for(const details of [{pbx_observed_channels:0},{engine_admitted_sessions:0},{pbx_observed_channels:undefined},{engine_admitted_sessions:'invalid'},{pbx_observed_channels:-1}]){
   const result=sessionActivity(details,2);expect(result.asterisk).not.toBe(true);expect(result.engine).not.toBe(true);
  }
  expect(sessionActivity({pbx_observed_channels:0,engine_admitted_sessions:0},2)).toEqual({asterisk:false,engine:false});
 });
 it('restores local-provider and component-list dependencies only without advertised route roles',()=>{
  expect(localCallRoles({...call,effective_route:{...call.effective_route,provider_kind:'local'}})).toEqual(['stt','llm','tts']);
  const legacy={...call,effective_route:{...call.effective_route,kind:'pipeline' as const,mode:'hybrid' as const,local_components:['stt','tts'] as ('stt'|'tts')[]}};
  expect(localCallRoles(legacy)).toEqual(['stt','tts']);
  for(const route_roles of [{},{stt:'cloud',llm:'cloud',tts:'cloud'}] as const)expect(localCallRoles({...legacy,route_roles})).toEqual([]);
  const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};
  expect(localRuntimeHealth(remote,[legacy],{state:'ready',details:{models:{stt:{loaded:true},tts:{loaded:true}}}})).toMatchObject({required:['stt','tts'],usageKnown:true,label:'Ready'});
  expect(localRuntimeHealth(remote,[{...call,effective_route:{...call.effective_route,provider_kind:'local'}}]).required).toEqual(['stt','llm','tts']);
  expect(localRuntimeHealth(remote,[{...legacy,route_roles:{stt:'cloud',llm:'cloud',tts:'cloud'}}],{state:'unreachable',details:{models:{stt:{loaded:false}}}})).toMatchObject({required:[],issue:false,label:'Not used by any agent'});
 });
});

it('requires built-in LLM conservatively when usage proof expires or is missing',()=>{
 const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};
 for(const ttl of [0,undefined,-1,NaN,Infinity]){
  const health=localRuntimeHealth(remote,[],{state:'ready',details:{models:{llm:{loaded:false}},pipeline_llm:{builtin_llm_needed:false,usage_valid_for_ms:ttl}}});
  expect(health.required).toContain('llm');expect(health.usageKnown).toBe(false);expect(health.missing).toContain('llm');
 }
});
