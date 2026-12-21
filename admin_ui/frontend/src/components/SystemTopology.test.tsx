// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {useEffect} from 'react';
import {act, fireEvent, render, screen, within} from '@testing-library/react';
import {beforeEach, expect, it, vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import {SystemTopology} from './SystemTopology';
import {catalog, call as fixtureCall} from '../tests/fixtures/topology';
const call={...fixtureCall,route_roles:{stt:'provider',llm:'provider',tts:'provider'} as const};
import type {RuntimeCall} from '../utils/topologyModel';
import type {LiveStatusSnapshot} from '../hooks/useLiveStatus';
const auth=vi.hoisted(()=>({isAuthenticated:true,capabilities:['calls.read'] as string[]}));
const drawerUnmount=vi.hoisted(()=>vi.fn());
vi.mock('../auth/AuthContext',()=>({useAuth:()=>auth}));
vi.mock('./topology/TranscriptDrawer',()=>({TranscriptDrawer:({reference,agentName,routeLabel,calls,onSelectCall,onClose}:{reference:string;agentName:string;routeLabel:string;calls:readonly import('../utils/topologyModel').RuntimeCall[];onSelectCall:(reference:string)=>void;onClose:()=>void})=>{useEffect(()=>()=>drawerUnmount(),[]);return <div role="dialog" aria-label="Live transcript" onKeyDown={event=>{if(event.key==='Escape')onClose();}}><p>{agentName} · {routeLabel} · {reference}</p><button onClick={onClose}>Close transcript</button>{calls.map(row=><button key={row.reference} onClick={()=>onSelectCall(row.reference)}>Select {row.reference}</button>)}</div>;}}));
vi.mock('axios',()=>({default:{get:vi.fn().mockRejectedValue(new Error('No child requests allowed'))}}));
const snapshot = (calls:RuntimeCall[]=[call]): LiveStatusSnapshot => ({version:1,event_id:1,generated_at:new Date().toISOString(),summary:{state:'ready',component_count:1},components:{sessions:{state:'ready',freshness:'fresh',source:'engine',updated_at:new Date().toISOString(),summary:'Sessions',details:{reachable:true,topology_available:true,topology_sessions:calls,topology_agent_counts:[],topology_sessions_truncated:false},metrics:{},warnings:[],errors:[]}}});
const mount=(props={})=>render(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot()} isStale={false} canReadCalls storageKey="test-topology" {...props}/></MemoryRouter>);
beforeEach(()=>{localStorage.clear();auth.isAuthenticated=true;auth.capabilities=['calls.read'];drawerUnmount.mockClear();});
it('focuses an active agent directly, supports Show all, and fetches nothing itself',async()=>{
 mount();
 fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/i}));
 expect(screen.getByText(/Following: Reception/)).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:'Show all'}));
 expect(screen.queryByText(/Following:/)).toBeNull();
 const axios=await import('axios'); expect(axios.default.get).not.toHaveBeenCalled();
});
it('offers distinct calls for a busy agent without reflowing the map, Escape returns focus',()=>{
 mount({snapshot:snapshot([call,{...call,reference:'fedcba9876543210'}])});
 const tile=screen.getByRole('button',{name:/Reception.*2 active/i}); fireEvent.click(tile);
 const picker=screen.getByRole('dialog',{name:'Calls for Reception'});
 expect(within(picker).getAllByRole('button',{name:/Follow/})).toHaveLength(2);
 expect(within(picker).getByRole('button',{name:'Follow abcdef0123456789'})).toHaveFocus();
 fireEvent.keyDown(picker,{key:'Escape'}); expect(screen.queryByRole('dialog')).toBeNull(); expect(tile).toHaveFocus();
 fireEvent.click(tile); fireEvent.click(screen.getByRole('button',{name:/Follow abcdef/}));
 expect(screen.getByText(/Following: Reception/)).toBeVisible();
});
it('keeps active hidden groups visible outside focus and hides them only after a complete fresh end',()=>{
 mount(); fireEvent.click(screen.getByRole('button',{name:'Customize map'}));
 fireEvent.click(screen.getByRole('checkbox',{name:'Cloud'}));
 expect(screen.getByRole('group',{name:'Cloud'})).toBeVisible();
 expect(screen.getByText(/temporarily shown/)).toBeVisible();
 expect(JSON.parse(localStorage.getItem('test-topology')!)).toContain('provider:cloud');
});
it('never animates stale or paused data; keeps last-known activity visible',()=>{
 const view=mount({isStale:true});
 expect(screen.getByText(/Last-known activity/)).toBeVisible();
 expect(view.container.querySelectorAll('.topology-flow-active')).toHaveLength(0);
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot()} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 fireEvent.click(screen.getByRole('button',{name:'Pause motion'}));
 expect(view.container.querySelector('[data-motion="paused"]')).toBeInTheDocument();
});
it('counts-only users cannot open a picker or see references and idle agents expose useful details',()=>{
 mount({canReadCalls:false,snapshot:snapshot()});
 expect(screen.queryByText(call.reference)).toBeNull();
 expect(screen.queryByRole('button',{name:/Reception.*1 active/})).toBeNull();
 fireEvent.click(screen.getByRole('button',{name:/After-hours/}));
 expect(screen.getByRole('dialog',{name:'After-hours'})).toBeVisible();
});
it('clears focus for an ended call but not a partial or stale sample',()=>{
 const view=mount(); fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));
 const next=snapshot([]);next.components.sessions.details.topology_sessions_truncated=true;
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={next} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByText(/Following: Reception/)).toBeVisible();
 next.components.sessions.details.topology_sessions_truncated=false;
 act(()=>view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={{...next}} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>));
 expect(screen.queryByText(/Following:/)).toBeNull();
});

it('retains last-known active visibility when a newer session probe fails',()=>{
 const view=mount();fireEvent.click(screen.getByRole('button',{name:'Customize map'}));fireEvent.click(screen.getByRole('checkbox',{name:'Cloud'}));
 const failed=snapshot([]);failed.components.sessions={...failed.components.sessions,state:'unreachable',details:{topology_available:false}};
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={failed} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByRole('group',{name:'Cloud'})).toBeVisible();
 expect(screen.getByRole('button',{name:/Reception.*1 last-known/})).toBeVisible();
 expect(view.container.querySelector('[data-motion="paused"]')).toBeInTheDocument();
});
it('requires explicit availability before a legacy empty array means idle',()=>{
 const legacy=snapshot([]);delete legacy.components.sessions.details.topology_available;
 mount({snapshot:legacy});expect(screen.getByText(/Last-known activity/)).toBeVisible();
 expect(screen.getByRole('button',{name:/After-hours/})).toHaveTextContent('Not checked');
});
it('keeps counts-only observations fresh without assigning an effective cloud route',()=>{
 const counts=snapshot([]);delete counts.components.sessions.details.topology_sessions;counts.components.sessions.details.topology_agent_counts=[{agent_slug:'desk',count:3}];
 mount({canReadCalls:false,snapshot:counts});
 expect(screen.queryByText(/Last-known activity/)).toBeNull();
 expect(within(screen.getByRole('group',{name:'Unresolved routes'})).getByRole('button',{name:/Reception.*3 active/})).toBeVisible();
});
it('shows only proven local roles for hybrid calls and no local dependency for remote-only calls',()=>{
 const hybrid={...call,route_roles:{stt:'local',llm:'cloud',tts:'local'} as const,effective_route:{...call.effective_route,kind:'pipeline' as const,pipeline_name:'appointments',mode:'hybrid' as const,local_components:['stt','tts'] as ('stt'|'tts')[],components:{stt:'actual-stt',llm:'remote-llm',tts:'actual-tts'}}};
 const view=mount({snapshot:snapshot([hybrid])});
 expect(screen.getByRole('button',{name:/STT Model name unavailable/})).toHaveClass('topology-on-route');
 expect(screen.getByRole('button',{name:/LLM Model name unavailable/})).not.toHaveClass('topology-on-route');
 expect(screen.getByText('actual-stt')).toBeVisible();
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([{...hybrid,route_roles:{stt:'cloud',llm:'cloud',tts:'cloud'},effective_route:{...hybrid.effective_route,local_components:[]}}])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByRole('button',{name:/Local AI/})).not.toHaveClass('topology-on-route');
});
it('dismisses picker on resize without persisting call selection',()=>{
 mount({snapshot:snapshot([call,{...call,reference:'fedcba9876543210'}])});
 const tile=screen.getByRole('button',{name:/Reception.*2 active/});fireEvent.click(tile);fireEvent(window,new Event('resize'));
 expect(screen.queryByRole('dialog',{name:'Calls for Reception'})).toBeNull();expect(tile).toHaveFocus();
 expect(localStorage.getItem('test-topology')).toBeNull();
});

it('recomputes measured anchors with one observer and never draws remote-only Local AI edges',async()=>{
 let schedule:()=>void=()=>{};const disconnect=vi.fn();const observe=vi.fn();
 const observer=vi.fn(function(this:{observe:typeof observe;disconnect:typeof disconnect},cb:()=>void){schedule=cb;this.observe=observe;this.disconnect=disconnect;});
 vi.stubGlobal('ResizeObserver',observer);
 let providerX=600;
 const rect=vi.spyOn(HTMLElement.prototype,'getBoundingClientRect').mockImplementation(function(this:HTMLElement){
  const id=this.dataset.anchor;const left=id==='asterisk'?0:id==='engine'?200:id==='runtime'?200:id==='providers'||id==='provider:cloud'?providerX:id==='local'?600:0;
  const top=id==='runtime'||id==='local'?300:0;return {left,top,right:left+100,bottom:top+100,width:100,height:100,x:left,y:top,toJSON:()=>({})};
 });
 const view=mount();await act(async()=>{await new Promise(resolve=>setTimeout(resolve,30));});
 expect(observer).toHaveBeenCalledTimes(1);
 expect(view.container.querySelector('[data-edge="runtime"]')).toBeNull();
 expect(view.container.querySelector('[data-edge="execution"]')).toBeNull();
 const before=view.container.querySelector('[data-edge="provider:cloud"]')?.getAttribute('d');
 providerX=700;await act(async()=>{schedule();await new Promise(resolve=>setTimeout(resolve,30));});
 expect(view.container.querySelector('[data-edge="provider:cloud"]')?.getAttribute('d')).not.toBe(before);
 const resized=view.container.querySelector('[data-edge="provider:cloud"]')?.getAttribute('d');
 providerX=800;fireEvent.click(screen.getByRole('button',{name:'Actual size'}));
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,30));});
 expect(view.container.querySelector('[data-edge="provider:cloud"]')?.getAttribute('d')).not.toBe(resized);
 view.unmount();expect(disconnect).toHaveBeenCalled();rect.mockRestore();vi.unstubAllGlobals();
});

it('rejects a failed observation even when its empty DTO shape is otherwise valid',()=>{
 const view=mount();const failed=snapshot([]);failed.components.sessions.state='unreachable';failed.components.sessions.details.reachable=false;
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={failed} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByRole('button',{name:/Reception.*1 last-known/})).toBeVisible();
});

it('keeps speech component rows on named pipelines without inventing full-agent stages',()=>{
 mount();
 expect(within(screen.getByRole('group',{name:'Cloud'})).queryByText('STT')).toBeNull();
 expect(within(screen.getByRole('group',{name:'appointments'})).getByText('STT')).toBeVisible();
});
it('preserves provider issues outside the focused call route',()=>{
 const more={...catalog,providers:[...catalog.providers,{name:'problem',kind:'openai_realtime',enabled:true,full_agent:true}]};
 const data=snapshot();data.components.ai_engine={...data.components.sessions,details:{providers:{problem:{ready:false}}}};
 mount({catalog:more,snapshot:data});fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));
 const problem=screen.getByRole('group',{name:'Problem'});
 expect(problem).toHaveAttribute('data-health','issue');
 expect(problem).not.toHaveClass('topology-not-selected');
 expect(within(problem).getByText('Needs attention')).toBeVisible();
});
it('toggles fitted and actual geometry without changing readable agent sizes',()=>{
 const view=mount();
 expect(view.container.querySelector('.topology-map')).toHaveAttribute('data-fit','true');
 fireEvent.click(screen.getByRole('button',{name:'Actual size'}));
 expect(view.container.querySelector('.topology-map')).toHaveAttribute('data-fit','false');
 fireEvent.click(screen.getByRole('button',{name:'Fit map'}));
 expect(view.container.querySelector('.topology-map')).toHaveAttribute('data-fit','true');
});

it('keeps an observed pipeline with unresolved adapter locality free of inferred cloud or Local AI edges',async()=>{
 const unresolved={...call,effective_route:{kind:'pipeline' as const,provider_instance:null,provider_kind:null,pipeline_name:'appointments',components:{stt:'known-stt-name',llm:'ollama-direct',tts:'known-tts-name'},mode:'unresolved' as const,local_components:[]}};
 const view=mount({snapshot:snapshot([unresolved])});
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,30));});
 expect(screen.getByRole('group',{name:'appointments'})).toHaveClass('topology-on-route');
 expect(screen.getByRole('group',{name:'Cloud'})).not.toHaveClass('topology-on-route');
 expect(screen.getByRole('button',{name:/Local AI/})).not.toHaveClass('topology-on-route');
 expect(view.container.querySelector('[data-edge="engine:pipeline:appointments"]')).toHaveClass('topology-flow-active');
 expect(view.container.querySelector('[data-edge="runtime:pipeline:appointments"]')).toBeNull();
 expect(view.container.querySelector('[data-edge="runtime"]')).toBeNull();
 expect(view.container.querySelector('[data-edge="execution"]')).toBeNull();
 expect(view.container.querySelectorAll('.topology-model.topology-on-route')).toHaveLength(0);
});

it('keeps other active agent counts unobstructed when a different route is focused',()=>{
 const hybrid={...call,reference:'fedcba9876543210',agent_slug:'appointments-agent',agent_name:'Appointments',effective_route:{...call.effective_route,kind:'pipeline' as const,pipeline_name:'appointments',mode:'hybrid' as const,components:{stt:'local-stt',llm:'remote-llm',tts:'local-tts'},local_components:['stt','tts'] as ('stt'|'tts')[]}};
 mount({snapshot:snapshot([call,{...call,reference:'1111111111111111'},hybrid])});
 fireEvent.click(screen.getByRole('button',{name:/Appointments.*1 active/}));
 const reception=screen.getByRole('button',{name:/Reception.*2 active/});
 expect(within(reception).getByText('2 active')).toBeVisible();
 expect(within(reception).queryByText('Outside selection')).toBeNull();
 expect(reception).toHaveAttribute('aria-pressed','false');
});

it('shows a visible ended-call notice and returns Show all focus to the map',()=>{
 const view=mount();fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));
 fireEvent.click(screen.getByRole('button',{name:'Show all'}));expect(screen.getByRole('region',{name:'Topology diagram'})).toHaveFocus();
 fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByText(/followed call ended/)).toBeVisible();expect(screen.getByText(/followed call ended/)).not.toHaveClass('sr-only');
});
it('dismisses a call picker on outside scroll and labels unresolved/runtime-only groups truthfully',()=>{
 const runtime={...call,effective_route:{...call.effective_route,provider_instance:'retired_provider'}};
 mount({snapshot:snapshot([runtime,{...runtime,reference:'fedcba9876543210'}])});
 const group=screen.getByRole('group',{name:/Retired provider/i});expect(within(group).getByText('Not in current configuration')).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:/Reception.*2 active/}));expect(screen.getByRole('dialog',{name:'Calls for Reception'})).toBeVisible();
 fireEvent.scroll(window);expect(screen.queryByRole('dialog',{name:'Calls for Reception'})).toBeNull();
});
it('does not recreate its observer for clock-aged snapshots with identical layout',async()=>{
 const observe=vi.fn(),disconnect=vi.fn();const observer=vi.fn(function(this:{observe:typeof observe;disconnect:typeof disconnect}){this.observe=observe;this.disconnect=disconnect;});vi.stubGlobal('ResizeObserver',observer);
 const first=snapshot();const view=mount({snapshot:first});
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,20));});
 const count=observer.mock.calls.length;
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={{...first,components:{...first.components,sessions:{...first.components.sessions,age_seconds:1}}}} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(observer).toHaveBeenCalledTimes(count);view.unmount();vi.unstubAllGlobals();
});

it('keeps unused Local AI neutral and marks only needed model failures',()=>{
 const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};const data=snapshot();
 data.components.local_ai_server={...data.components.sessions,state:'unreachable',details:{runtime_mode:'minimal',models:{llm:{loaded:false}}}};
 const view=mount({catalog:remote,snapshot:data});const runtime=screen.getByRole('button',{name:/Local AI/});
 expect(runtime).toHaveTextContent('Not used by any agent');expect(runtime).not.toHaveClass('topology-issue');
 const hybrid={...remote,pipelines:[{...catalog.pipelines[0],enabled:true,local_components:['stt','tts'] as ('stt'|'tts')[]}]};
 data.components.local_ai_server={...data.components.local_ai_server,state:'degraded',details:{runtime_mode:'minimal',models:{stt:{loaded:false},tts:{loaded:true},llm:{loaded:false}}}};
 view.rerender(<MemoryRouter><SystemTopology catalog={hybrid} snapshot={{...data}} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByRole('button',{name:/Local AI/})).toHaveTextContent('Speech recognition unavailable');
 expect(screen.getByRole('button',{name:/STT Model name unavailable/})).toHaveClass('topology-issue');
 expect(screen.getByRole('button',{name:/LLM Model name unavailable/})).not.toHaveClass('topology-issue');
});
it('marks the built-in LLM as not used when a minimal-mode pipeline uses its own LLM, like the Models page',()=>{
 const hybrid={...catalog,agents:[catalog.agents[0]],pipelines:[{...catalog.pipelines[0],enabled:true,local_components:['stt','tts'] as ('stt'|'tts')[]}]};const data=snapshot();
 data.components.local_ai_server={...data.components.sessions,state:'ready',details:{runtime_mode:'minimal',models:{stt:{loaded:true},tts:{loaded:true},llm:{loaded:false}},pipeline_llm:{pipeline:'local_hybrid',provider:'native_llm',local:false,model:'big-model',max_tokens:200,context:null,builtin_llm_needed:false,usage_valid_for_ms:30000}}};
 mount({catalog:hybrid,snapshot:data});
 const llm=screen.getByRole('button',{name:/LLM Model name unavailable/});
 expect(llm).toHaveTextContent('Not used');expect(llm).not.toHaveClass('topology-issue');
 fireEvent.click(llm);
 expect(screen.getByText(/Saved configuration: native_llm from pipeline local_hybrid: big-model · max 200 tokens · context is set on the LLM server/)).toBeVisible();
});
it('does not call the built-in LLM unused while another enabled pipeline needs it',()=>{
 const both={...catalog,agents:[catalog.agents[0]],pipelines:[{...catalog.pipelines[0],enabled:true,local_components:['stt','tts'] as ('stt'|'llm'|'tts')[]},{...catalog.pipelines[0],name:'local_only',enabled:true,local_components:['stt','llm','tts'] as ('stt'|'llm'|'tts')[]}]};const data=snapshot();
 data.components.local_ai_server={...data.components.sessions,state:'ready',details:{runtime_mode:'minimal',models:{stt:{loaded:true},tts:{loaded:true},llm:{loaded:false}},pipeline_llm:{pipeline:'local_hybrid',provider:'native_llm',local:false,model:'big-model',max_tokens:200,context:null,builtin_llm_needed:false,usage_valid_for_ms:30000}}};
 mount({catalog:both,snapshot:data});
 const llm=screen.getByRole('button',{name:/LLM Model name unavailable/});
 expect(llm).not.toHaveTextContent('Not used');expect(llm).toHaveTextContent('Unavailable');expect(llm).toHaveClass('topology-issue');
});
it('uses readable provider headings, call states and named detail destinations',()=>{
 const named={...catalog,providers:[{name:'google_live',kind:'google_live',enabled:true,full_agent:true}],agents:[catalog.agents[0]]};
 const rows=[{...call,effective_route:{...call.effective_route,provider_instance:'google_live'}},{...call,reference:'fedcba9876543210',effective_route:{...call.effective_route,provider_instance:'google_live'}}];
 mount({catalog:named,snapshot:snapshot(rows)});
 expect(screen.getByRole('group',{name:'Google Live'})).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:/Reception|Unmatched.*2 active/}));
 expect(screen.getAllByText(/Listening/)).toHaveLength(2);expect(screen.queryByText('connected')).toBeNull();
 fireEvent.keyDown(screen.getByRole('dialog'),{key:'Escape'});
 fireEvent.click(screen.getByRole('button',{name:/Google Live.*Not checked/}));
 expect(screen.getByRole('link',{name:'Open providers'})).toHaveAttribute('href','/providers');
});

it('updates route and focus strokes without rebuilding the observer or waiting for reflow',async()=>{
 const observe=vi.fn(),disconnect=vi.fn();const observer=vi.fn(function(this:{observe:typeof observe;disconnect:typeof disconnect}){this.observe=observe;this.disconnect=disconnect;});vi.stubGlobal('ResizeObserver',observer);
 const pipelineCall={...call,reference:'fedcba9876543210',agent_slug:'appointments',agent_name:'Appointments',effective_route:{kind:'pipeline' as const,provider_instance:null,provider_kind:null,pipeline_name:'appointments',components:{stt:'recognition',llm:'thinking',tts:'speech'},mode:'pipeline' as const,local_components:[]}};
 const wait=()=>act(async()=>{await new Promise(resolve=>setTimeout(resolve,25));});
 const view=mount();await wait();const count=observer.mock.calls.length;
 expect(view.container.querySelector('[data-edge="provider:cloud"]')).toHaveClass('topology-flow-active');
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([pipelineCall])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(view.container.querySelector('[data-edge="engine:pipeline:appointments"]')).toHaveClass('topology-flow-active');
 await wait();
 expect(view.container.querySelector('[data-edge="provider:cloud"]')).not.toHaveClass('topology-flow-active');
 expect(view.container.querySelector('[data-edge="engine:pipeline:appointments"]')).toHaveClass('topology-flow-active');
 const both=snapshot([call,pipelineCall]);view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={both} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);await wait();
 fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));await wait();expect(view.container.querySelector('[data-edge="engine:pipeline:appointments"]')).not.toHaveClass('topology-flow-active');
 fireEvent.click(screen.getByRole('button',{name:'Show all'}));await wait();expect(view.container.querySelector('[data-edge="engine:pipeline:appointments"]')).toHaveClass('topology-flow-active');
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={both} isStale canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(view.container.querySelectorAll('.topology-flow-active')).toHaveLength(0);
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={both} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(view.container.querySelector('[data-edge="provider:cloud"]')).toHaveClass('topology-flow-active');
 fireEvent.click(screen.getByRole('button',{name:'Pause motion'}));expect(view.container.querySelectorAll('.topology-flow-active')).toHaveLength(0);
 fireEvent.click(screen.getByRole('button',{name:'Resume motion'}));expect(view.container.querySelector('[data-edge="provider:cloud"]')).toHaveClass('topology-flow-active');
 expect(observer).toHaveBeenCalledTimes(count);view.unmount();vi.unstubAllGlobals();
});

it('opens an authorized single-call transcript and closes it without clearing route focus',()=>{
 auth.capabilities.push('calls.content');mount();const origin=screen.getByRole('button',{name:/Reception.*1 active/});fireEvent.click(origin);
 const drawer=screen.getByRole('dialog',{name:'Live transcript'});expect(drawer).toHaveTextContent(call.reference);
 fireEvent.keyDown(drawer,{key:'Escape'});expect(screen.queryByRole('dialog',{name:'Live transcript'})).toBeNull();expect(origin).toHaveFocus();expect(screen.getByText(/Following: Reception/)).toBeVisible();expect(drawerUnmount).toHaveBeenCalledTimes(1);
});
it('preserves read-only route following and picker without transcript access',()=>{
 mount({snapshot:snapshot([call,{...call,reference:'fedcba9876543210'}])});fireEvent.click(screen.getByRole('button',{name:/Reception.*2 active/}));fireEvent.click(screen.getByRole('button',{name:/Follow abcdef/}));
 expect(screen.getByText(/Following: Reception/)).toBeVisible();expect(screen.queryByRole('dialog',{name:'Live transcript'})).toBeNull();
});
it('uses every known-agent call across groups and updates focus when selecting another call',()=>{
 auth.capabilities.push('calls.content');const other={...call,reference:'fedcba9876543210',effective_route:{...call.effective_route,provider_instance:'retired'}};
 mount({snapshot:snapshot([call,other])});fireEvent.click(within(screen.getByRole('group',{name:'Cloud'})).getByRole('button',{name:/Reception/}));
 expect(screen.getByRole('dialog',{name:'Calls for Reception'})).toBeVisible();fireEvent.click(screen.getByRole('button',{name:/Follow abcdef/}));
 fireEvent.click(screen.getByRole('button',{name:'Select fedcba9876543210'}));expect(screen.getByText(/Following: Reception/)).toHaveTextContent('fedcba9876543210');expect(screen.getByRole('dialog',{name:'Live transcript'})).toHaveTextContent('Retired');
});
it('keeps transcript mounted after a complete end sample and Show all closes it',()=>{
 auth.capabilities.push('calls.content');const view=mount();fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByRole('dialog',{name:'Live transcript'})).toHaveTextContent(call.reference);expect(drawerUnmount).not.toHaveBeenCalled();
 fireEvent.click(screen.getByRole('button',{name:'Show all'}));expect(screen.queryByRole('dialog',{name:'Live transcript'})).toBeNull();expect(drawerUnmount).toHaveBeenCalledTimes(1);
});
it('unmounts transcripts immediately on grant revocation, logout, and Overview unmount',()=>{
 auth.capabilities.push('calls.content');const view=mount();fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));
 auth.capabilities=['calls.read'];view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot()} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(screen.queryByRole('dialog',{name:'Live transcript'})).toBeNull();
 auth.capabilities.push('calls.content');view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot()} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));auth.isAuthenticated=false;view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot()} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(screen.queryByRole('dialog',{name:'Live transcript'})).toBeNull();
 auth.isAuthenticated=true;view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot()} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));view.unmount();expect(drawerUnmount).toHaveBeenCalledTimes(3);
});
it('lights PBX before engine admission independently of route focus and restores legacy calls when counters are absent',()=>{
 const data=snapshot([]);data.components.sessions.details.pbx_observed_channels=1;data.components.sessions.details.engine_admitted_sessions=0;const view=mount({snapshot:data});
 expect(screen.getByRole('button',{name:/Asterisk/})).toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/AI Engine/})).not.toHaveClass('topology-on-route');
 data.components.sessions.details.engine_admitted_sessions=1;view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={{...data}} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(screen.getByRole('button',{name:/AI Engine/})).toHaveClass('topology-on-route');
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot()} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(screen.getByRole('button',{name:/AI Engine/})).toHaveAttribute('data-activity','in-use');
});
it('pulses only the observed current local role and keeps in-use rings static for greeting and stale data',()=>{
 const local={...call,route_roles:{stt:'local',llm:'local',tts:'local'} as const,last_activity:{state:'listening',at:call.observed_at} as const,effective_route:{...call.effective_route,provider_kind:'local'}};const view=mount({snapshot:snapshot([local])});
 expect(screen.getByRole('button',{name:/STT Model name/})).toHaveClass('topology-current');expect(screen.getByRole('button',{name:/LLM Model name/})).toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/LLM Model name/})).not.toHaveClass('topology-current');expect(screen.getByRole('button',{name:/Local AI/})).toHaveClass('topology-current');
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([{...local,last_activity:{state:'greeting',at:call.observed_at}}])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(view.container.querySelectorAll('.topology-model.topology-current,[data-anchor=runtime].topology-current,.topology-pipeline-components .topology-current')).toHaveLength(0);expect(screen.getByRole('button',{name:/STT Model name/})).toHaveClass('topology-on-route');
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([local])} isStale canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(view.container.querySelector('.topology-map')).toHaveAttribute('data-motion','paused');expect(view.container.querySelector('.topology-map')).toHaveAttribute('data-stale','true');
});

it('keeps fresh ingress counts independent when call samples are unavailable',()=>{
 const data=snapshot([]);data.components.sessions.details={reachable:true,topology_available:false,pbx_observed_channels:1,engine_admitted_sessions:0};
 const view=mount({snapshot:data});expect(screen.getByRole('button',{name:/Asterisk/})).toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/Asterisk/})).toHaveAttribute('data-service-motion','running');expect(screen.getByRole('button',{name:/AI Engine/})).toHaveAttribute('data-activity','idle');
 fireEvent.click(screen.getByRole('button',{name:'Pause motion'}));expect(screen.getByRole('button',{name:/Asterisk/})).toHaveAttribute('data-service-motion','paused');expect(view.container.querySelectorAll('.topology-flow-active')).toHaveLength(0);
});
it('draws the engine runtime wire for a fully local pipeline and does not pulse an unobserved stage',async()=>{
 const local={...call,route_roles:{stt:'local',llm:'local',tts:'local'} as const,last_activity:{state:'processing',at:call.observed_at} as const,effective_route:{...call.effective_route,kind:'pipeline' as const,provider_kind:null,provider_instance:null,pipeline_name:'all-local',mode:'fully_local' as const,components:{stt:'recognition',llm:'thinking',tts:'speech'}}};
 const view=mount({snapshot:snapshot([local])});await act(async()=>{await new Promise(resolve=>setTimeout(resolve,25));});expect(view.container.querySelector('[data-edge="runtime"]')).toHaveClass('topology-flow-active');expect(screen.getByRole('button',{name:/LLM Model name/})).toHaveClass('topology-current');expect(screen.getByRole('button',{name:/STT Model name/})).not.toHaveClass('topology-current');
});

it('uses explicit cloud activity on a mixed pipeline without pulsing in-use local models',()=>{
 const mixed={...call,route_roles:{stt:'local',llm:'cloud',tts:'local'} as const,last_activity:{state:'processing',at:call.observed_at} as const,effective_route:{...call.effective_route,kind:'pipeline' as const,provider_kind:null,provider_instance:null,pipeline_name:'appointments',mode:'hybrid' as const,components:{stt:'recognition',llm:'thinking',tts:'speech'}}};
 mount({snapshot:snapshot([mixed])});const pipeline=screen.getByRole('group',{name:'appointments'});
 expect(within(pipeline).getByText('LLM').parentElement).toHaveClass('topology-current');expect(within(pipeline).getByText('STT').parentElement).toHaveClass('topology-on-route');expect(within(pipeline).getByText('STT').parentElement).not.toHaveClass('topology-current');
 expect(screen.getByRole('button',{name:/Local AI/})).toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/Local AI/})).not.toHaveClass('topology-current');
});
it('aggregates simultaneous observed local roles and preserves forced visibility outside route focus',()=>{
 const first={...call,route_roles:{stt:'local',llm:'local',tts:'local'} as const,last_activity:{state:'listening',at:call.observed_at} as const,effective_route:{...call.effective_route,provider_kind:'local'}};
 const second={...first,reference:'fedcba9876543210',agent_slug:'local',last_activity:{state:'speaking',at:call.observed_at} as const};
 mount({snapshot:snapshot([first,second])});fireEvent.click(screen.getByRole('button',{name:'Customize map'}));fireEvent.click(screen.getByRole('checkbox',{name:'Fully local agents'}));
 expect(screen.getByRole('button',{name:/STT Model name/})).toHaveClass('topology-current');expect(screen.getByRole('button',{name:/TTS Model name/})).toHaveClass('topology-current');expect(screen.getByText(/temporarily shown/)).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:/Reception.*1 active/}));expect(screen.getByRole('button',{name:/STT Model name/})).toHaveClass('topology-current');expect(screen.getByRole('button',{name:/TTS Model name/})).not.toHaveClass('topology-current');expect(screen.getByRole('button',{name:/After-hours.*1 active/})).toBeVisible();
});
it('keeps present route roles authoritative over legacy locality',()=>{
 const legacy={...fixtureCall,route_roles:{},effective_route:{...fixtureCall.effective_route,provider_kind:'local',local_components:['stt','llm','tts'] as const}};
 mount({snapshot:snapshot([{...legacy,effective_route:{...legacy.effective_route,local_components:['stt','llm','tts']}}])});expect(screen.getByRole('button',{name:/Local AI/})).toHaveAttribute('data-activity','unknown');expect(screen.getByRole('button',{name:/Local AI/})).not.toHaveClass('topology-on-route');
});

it('adds role-proven runtime geometry when locality arrives without a route-name change',async()=>{
 const pipeline={...call,route_roles:{stt:'cloud',llm:'cloud',tts:'cloud'} as const,effective_route:{...call.effective_route,kind:'pipeline' as const,provider_kind:null,provider_instance:null,pipeline_name:'appointments',mode:'hybrid' as const,components:{stt:'recognition',llm:'thinking',tts:'speech'}}};
 const view=mount({snapshot:snapshot([pipeline])});await act(async()=>{await new Promise(resolve=>setTimeout(resolve,25));});expect(view.container.querySelector('[data-edge="runtime"]')).toBeNull();
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([{...pipeline,route_roles:{stt:'local',llm:'cloud',tts:'local'}}])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);await act(async()=>{await new Promise(resolve=>setTimeout(resolve,25));});expect(view.container.querySelector('[data-edge="runtime"]')).toHaveClass('topology-flow-active');
});

it('refreshes an open agent picker when its current call sample changes',()=>{
 const second={...call,reference:'fedcba9876543210'};const view=mount({snapshot:snapshot([call,second])});fireEvent.click(screen.getByRole('button',{name:/Reception.*2 active/}));
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([call,{...second,reference:'1111111111111111'}])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(screen.queryByRole('button',{name:'Follow fedcba9876543210'})).toBeNull();expect(screen.getByRole('button',{name:'Follow 1111111111111111'})).toBeVisible();
});

it('restores legacy ingress rings from observed calls but keeps unobserved call data unknown',()=>{
 const view=mount();expect(screen.getByRole('button',{name:/Asterisk/})).toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/AI Engine/})).toHaveClass('topology-on-route');
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(screen.getByRole('button',{name:/AI Engine/})).toHaveAttribute('data-activity','idle');
 view.unmount();mount({snapshot:null});expect(screen.getByRole('button',{name:/AI Engine/})).toHaveAttribute('data-activity','unknown');
});
it('does not override present zero, partial, or invalid counters with legacy call activity',()=>{
 const view=mount();
 for(const counters of [{pbx_observed_channels:0,engine_admitted_sessions:0},{pbx_observed_channels:0},{engine_admitted_sessions:'invalid'}]){
  const data=snapshot();Object.assign(data.components.sessions.details,counters);view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={data} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);expect(screen.getByRole('button',{name:/Asterisk/})).not.toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/AI Engine/})).not.toHaveClass('topology-on-route');
 }
});
it('restores legacy local-provider and hybrid usage, wires and hidden-group reveal without guessing a current stage',async()=>{
 const legacy={...fixtureCall,effective_route:{...fixtureCall.effective_route,provider_kind:'local'}};const view=mount({snapshot:snapshot([legacy])});
 fireEvent.click(screen.getByRole('button',{name:'Customize map'}));fireEvent.click(screen.getByRole('checkbox',{name:'Fully local agents'}));
 expect(screen.getByRole('group',{name:'Fully local agents'})).toBeVisible();expect(screen.getByRole('button',{name:/Local AI/})).toHaveClass('topology-on-route');expect(screen.getAllByRole('button',{name:/STT Model name|LLM Model name|TTS Model name/}).every(node=>node.classList.contains('topology-on-route'))).toBe(true);expect(screen.getByRole('button',{name:/Local AI/})).not.toHaveClass('topology-current');
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,25));});expect(view.container.querySelector('[data-edge="runtime"]')).toHaveClass('topology-flow-active');
 const hybrid={...fixtureCall,effective_route:{...fixtureCall.effective_route,kind:'pipeline' as const,provider_kind:null,pipeline_name:'appointments',mode:'hybrid' as const,local_components:['stt','tts'] as ('stt'|'tts')[],components:{stt:'recognition',llm:'thinking',tts:'speech'}}};view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={snapshot([hybrid])} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);
 expect(screen.getByRole('group',{name:'Fully local agents'})).toBeVisible();expect(screen.getByRole('button',{name:/STT Model name/})).toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/LLM Model name/})).not.toHaveClass('topology-on-route');
 await act(async()=>{await new Promise(resolve=>setTimeout(resolve,25));});expect(view.container.querySelector('[data-edge="runtime:pipeline:appointments"]')).toHaveClass('topology-flow-active');
});
it('lets advertised cloud roles override a legacy local route and pulses the actual cloud speech tile',()=>{
 const remote={...fixtureCall,route_roles:{stt:'cloud',llm:'cloud',tts:'cloud'} as const,last_activity:{state:'listening',at:fixtureCall.observed_at} as const,effective_route:{...fixtureCall.effective_route,kind:'pipeline' as const,provider_kind:'local',pipeline_name:'appointments',mode:'hybrid' as const,local_components:['stt','llm','tts'] as ('stt'|'llm'|'tts')[],components:{stt:'recognition',llm:'thinking',tts:'speech'}}};mount({snapshot:snapshot([remote])});
 expect(screen.getByRole('button',{name:/Local AI/})).not.toHaveClass('topology-on-route');expect(screen.getByRole('button',{name:/STT Model name/})).not.toHaveClass('topology-on-route');const group=screen.getByRole('group',{name:'appointments'});expect(within(group).getByText('STT').parentElement).toHaveClass('topology-current');expect(within(group).getByText('TTS').parentElement).not.toHaveClass('topology-current');
});
it('keeps the persisted reduced-motion stylesheet static for every map node and wire while retaining in-use styling',async()=>{
 const [fs,nodeProcess]=await Promise.all([vi.importActual<{readFileSync:(path:string,encoding:string)=>string}>('node:fs'),vi.importActual<{cwd:()=>string}>('node:process')]);const css=fs.readFileSync(nodeProcess.cwd()+'/src/components/SystemTopology.css','utf8');
 const reduced=css.match(/@media\s*\(prefers-reduced-motion:\s*reduce\)\s*\{([^}]+})\s*}/)?.[1];expect(reduced).toContain('.topology-map *');expect(reduced).toContain('animation:none!important');expect(reduced).toContain('transition:none!important');expect(css).toContain('.topology-on-route{border-color:hsl(var(--success))');expect(css).toContain('topology-activity 1.2s');
});

it('keeps retained legacy ingress static and muted when the current call sample is unavailable',()=>{
 const view=mount();const unavailable=snapshot([]);unavailable.components.sessions.details={reachable:true,topology_available:false};
 view.rerender(<MemoryRouter><SystemTopology catalog={catalog} snapshot={unavailable} isStale={false} canReadCalls storageKey="test-topology"/></MemoryRouter>);const engine=screen.getByRole('button',{name:/AI Engine/});expect(engine).toHaveClass('topology-on-route');expect(engine).toHaveAttribute('data-service-motion','paused');expect(engine).toHaveAttribute('data-service-stale','true');
});
it('does not fabricate idle legacy ingress for counts-only callers without a call list',()=>{
 const counts=snapshot([]);delete counts.components.sessions.details.topology_sessions;counts.components.sessions.details.topology_agent_counts=[{agent_slug:'desk',count:3}];mount({snapshot:counts,canReadCalls:false});expect(screen.getByRole('button',{name:/Asterisk/})).toHaveAttribute('data-activity','unknown');expect(screen.getByRole('button',{name:/AI Engine/})).toHaveAttribute('data-activity','unknown');
});

it.each(['unavailable', 'unresolved', 'pending apply'])('does not mark saved pipeline LLM unused when usage is %s', kind=>{
 const uncertain={...catalog,state:kind==='unavailable'?'unavailable':'ready',agents:kind==='unresolved'?[{...catalog.agents[0],route:{kind:'unresolved'}}]:[catalog.agents[0]],pipelines:[{...catalog.pipelines[0],enabled:true,local_components:['stt','tts']}]};
 const data=snapshot([]);
 data.components.local_ai_server={...data.components.sessions,state:'ready',details:{runtime_mode:'minimal',models:{stt:{loaded:true},tts:{loaded:true},llm:{loaded:false}},pipeline_llm:{pipeline:'local_hybrid',provider:'native_llm',local:false,builtin_llm_needed:kind==='pending apply'}}};
 mount({catalog:uncertain,snapshot:data});
 const llm=screen.getByRole('button',{name:/LLM Model name unavailable/});
 expect(llm).not.toHaveTextContent('Not used');
 fireEvent.click(llm);
 expect(screen.getByText(/Model usage is not available/)).toBeVisible();
});
