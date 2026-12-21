// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,within} from '@testing-library/react';
import {it,expect,vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import {TopologyTechnicalCards} from './DashboardTopology';
import {ageLiveSnapshot, type LiveStatusSnapshot} from '../hooks/useLiveStatus';
import {catalog} from '../tests/fixtures/topology';
vi.mock('../components/dashboard/DashboardHealth',()=>({useDashboardHealth:()=>({snapshot:null,isStale:true})}));
const component=(state:string,details={},metrics={})=>({state,freshness:'fresh',summary:'sample',source:'engine',updated_at:'2026-01-01T00:00:00Z',details,metrics,warnings:[],errors:[]});
const snapshot:LiveStatusSnapshot={version:1,event_id:1,generated_at:'2026-01-01T00:00:00Z',summary:{state:'ready',component_count:4},components:{ai_engine:component('ready',{providers:{cloud:{ready:true}}}),asterisk:component('unreachable'),directories:component('error'),local_ai_server:component('unreachable',{models:{llm:{loaded:false}}})}};
it('reports independent connections and keeps cloud readiness independent of optional Local AI',()=>{
 render(<MemoryRouter><TopologyTechnicalCards catalog={catalog} snapshot={snapshot} isStale={false}/></MemoryRouter>);
 const connectivity=screen.getByRole('heading',{name:'Connectivity'}).closest('section')!;
 expect(within(connectivity).getAllByText('Unavailable')).toHaveLength(2);
 expect(within(connectivity).getByText('Ready')).toBeVisible();
 const cloud=screen.getByRole('heading',{name:'Cloud providers'}).closest('section')!;
 expect(within(cloud).getByText('1 / 1')).toBeVisible();
 expect(within(cloud).queryByText(/all healthy/i)).toBeNull();
});
it('keeps missing models and resource samples unknown, labels stale values',()=>{
 render(<MemoryRouter><TopologyTechnicalCards catalog={catalog} snapshot={snapshot} isStale/></MemoryRouter>);
 expect(screen.getAllByText(/Not checked/).length).toBeGreaterThan(0);
 expect(screen.getByText('Last known: ready')).toBeVisible();
 expect(screen.queryByText('0%')).toBeNull();
});

it('links to existing Asterisk connection checks and restores fault-based admin actions',()=>{
 const reconnect=vi.fn(),fix=vi.fn();
 render(<MemoryRouter><TopologyTechnicalCards catalog={catalog} snapshot={snapshot} isStale={false} isAdmin recovery={{handleReconnectAri:reconnect,handleFixDirectories:fix,reconnectingAri:false,fixingDirectories:false}}/></MemoryRouter>);
 expect(screen.getByRole('link',{name:'Review connection checks'})).toHaveAttribute('href','/asterisk');
 fireEvent.click(screen.getByRole('button',{name:'Reconnect ARI'}));fireEvent.click(screen.getByRole('button',{name:'Fix directories'}));
 expect(reconnect).toHaveBeenCalledOnce();expect(fix).toHaveBeenCalledOnce();
});
it('keeps recovery actions admin-only and shows Docker access guidance for failed live reads',()=>{
 const props={catalog,snapshot,isStale:false,readError:'Docker socket docker.sock permission denied'};
 const view=render(<MemoryRouter><TopologyTechnicalCards {...props}/></MemoryRouter>);
 expect(screen.queryByRole('button',{name:'Reconnect ARI'})).toBeNull();
 view.rerender(<MemoryRouter><TopologyTechnicalCards {...props} isAdmin/></MemoryRouter>);
 expect(screen.getByText(/Some system data could not be loaded/)).toBeVisible();expect(screen.getByText(/DOCKER_GID/)).toBeVisible();
});

it('offers ARI recovery when the engine connection is down although Asterisk answers',()=>{
 const data={...snapshot,components:{...snapshot.components,asterisk:component('ready'),directories:component('ready'),ai_engine:component('degraded',{ari_connected:false})}};
 render(<MemoryRouter><TopologyTechnicalCards catalog={catalog} snapshot={data} isStale={false} isAdmin recovery={{handleReconnectAri:vi.fn(),handleFixDirectories:vi.fn(),reconnectingAri:false,fixingDirectories:false}}/></MemoryRouter>);
 expect(screen.getByRole('button',{name:'Reconnect ARI'})).toBeVisible();expect(screen.queryByRole('button',{name:'Fix directories'})).toBeNull();
});

it('withdraws unused LLM claims when the local usage TTL expires',()=>{
 const remote={...catalog,agents:[catalog.agents[0]],pipelines:[]};
 const data={...snapshot,components:{...snapshot.components,local_ai_server:component('ready',{runtime_mode:'minimal',models:{llm:{loaded:false}},pipeline_llm:{builtin_llm_needed:false,usage_valid_for_ms:1000}})}};
 const view=render(<MemoryRouter><TopologyTechnicalCards catalog={remote} snapshot={data} isStale={false}/></MemoryRouter>);
 expect(screen.getByText('Not used by any agent')).toBeVisible();
 view.rerender(<MemoryRouter><TopologyTechnicalCards catalog={remote} snapshot={ageLiveSnapshot(data,1000)} isStale={false}/></MemoryRouter>);
 expect(screen.queryByText('Not used by any agent')).toBeNull();
 expect(screen.getByText('Language model unavailable')).toBeVisible();
});
