import {describe,it,expect} from 'vitest';
import {localRuntimeHealth,providerDisplayName,callStateLabel} from './topologyPresentation';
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
  const active={...call,effective_route:{...call.effective_route,kind:'pipeline' as const,mode:'hybrid' as const,local_components:['stt','tts'] as ('stt'|'tts')[]}};
  expect(localRuntimeHealth(remote,[active],{state:'ready',details:{models:{}}}).required).toEqual(['stt','tts']);
  expect(localRuntimeHealth(remote,[{...call,effective_route:{...call.effective_route,provider_kind:'local'}}],{state:'ready',details:{models:{}}}).required).toEqual(['stt','llm','tts']);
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
