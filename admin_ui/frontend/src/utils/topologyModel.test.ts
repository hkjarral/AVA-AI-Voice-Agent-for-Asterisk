import {describe, expect, it} from 'vitest';
import {buildTopology, visibleGroups, selectedStillPresent, callDuration} from './topologyModel';
import {catalog, call} from '../tests/fixtures/topology';
describe('runtime topology mapping',()=>{
 it('includes full-agent provider instances while modular components stay in named pipelines',()=>{
  const expanded={...catalog,providers:[...catalog.providers,{name:'speech-custom',kind:'deepgram',enabled:true,full_agent:false},{name:'remote_llm',kind:'openai',enabled:true,full_agent:false},{name:'voice-custom',kind:'local',enabled:true,full_agent:false}]};
  expect(buildTopology(expanded,[]).filter(g=>g.kind==='provider').map(g=>g.name)).toEqual(['cloud']);
 });
 it('maps actual fallback independently of configured agent route and distinguishes local full providers',()=>{
  const calls=[{...call,effective_route:{...call.effective_route,provider_instance:'desk_local',provider_kind:'local'}}];
  const groups=buildTopology(catalog,calls);
  expect(groups.find(g=>g.id==='local')?.agents.map(a=>a.name)).toContain('Reception');
  expect(groups.find(g=>g.id==='provider:cloud')?.count).toBe(0);
 });
 it('does not infer a runtime route from catalog when provenance is absent',()=>{
  expect(buildTopology(catalog,[{...call,effective_route:{...call.effective_route,provider_kind:null}}]).find(g=>g.id==='unresolved')?.count).toBe(1);
 });
 it('keeps globally active groups visible regardless focus and preserves hidden preference',()=>{
  const groups=buildTopology(catalog,[call]); const hidden=['provider:cloud','local'];
  expect(visibleGroups(groups,hidden,true).map(g=>g.id)).toContain('provider:cloud');
  expect(visibleGroups(groups,hidden,true).map(g=>g.id)).toContain('local');
  expect(visibleGroups(buildTopology(catalog,[]),hidden,false).map(g=>g.id)).not.toContain('provider:cloud');
  expect(hidden).toEqual(['provider:cloud','local']);
 });
 it('clears focus only after a complete fresh sample proves end',()=>{
  expect(selectedStillPresent(call.reference,[],false,false)).toBe(call.reference);
  expect(selectedStillPresent(call.reference,[],true,true)).toBe(call.reference);
  expect(selectedStillPresent(call.reference,[],true,false)).toBeNull();
 });
 it('keeps counts-only activity without fabricating call references or routes',()=>{
  const groups=buildTopology(catalog,[],[{agent_slug:'desk',count:2}]);
  expect(groups.find(g=>g.id==='unresolved')?.count).toBe(2);
  expect(groups.find(g=>g.id==='provider:cloud')?.count).toBe(0);
  expect(groups.every(g=>!g.calls.length)).toBe(true);
 });
 it('keeps exact counts beyond a bounded call sample without inventing sampled routes',()=>{
  const groups=buildTopology(catalog,[call],[{agent_slug:'desk',count:9}]);
  expect(groups.find(g=>g.id==='provider:cloud')?.count).toBe(1);
  expect(groups.find(g=>g.id==='unresolved')?.count).toBe(8);
  expect(groups.reduce((n,g)=>n+g.count,0)).toBe(9);
 });
 it('clamps clock drift and distinguishes missing timing',()=>{
  expect(callDuration(call.started_at,0)).toBe('0:00'); expect(callDuration(null)).toBe('Duration unavailable');
 });
});

it('never combines calls whose agent identity cannot be resolved',()=>{
 const rows=[{...call,agent_slug:null},{...call,agent_slug:null,reference:'fedcba9876543210'}];
 const tiles=buildTopology(catalog,rows).flatMap(group=>group.agents).filter(agent=>agent.calls.length);
 expect(tiles).toHaveLength(2);expect(tiles.every(agent=>agent.calls.length===1)).toBe(true);
});
