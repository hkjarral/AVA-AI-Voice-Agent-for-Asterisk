// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render,screen,within} from '@testing-library/react';
import {it,expect,vi} from 'vitest';
import {MemoryRouter} from 'react-router-dom';
import {TopologyTechnicalCards} from './DashboardTopology';
import type {LiveStatusSnapshot} from '../hooks/useLiveStatus';
import {catalog} from '../utils/topologyFixtures';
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
 expect(screen.getAllByText(/Unverified/).length).toBeGreaterThan(0);
 expect(screen.getByText('Last known: ready')).toBeVisible();
 expect(screen.queryByText('0%')).toBeNull();
});
