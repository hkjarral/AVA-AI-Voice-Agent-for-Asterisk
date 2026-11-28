import {ConfirmDialogProvider} from '../../hooks/useConfirmDialog';
// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, fireEvent, render as renderBase, screen, waitFor, within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach, expect, it, vi} from 'vitest';
import axios from 'axios';
import Home from './Home';
import {QueryContext, QueryStore} from '../../lib/query';


const render=(ui:Parameters<typeof renderBase>[0],options?:Parameters<typeof renderBase>[1])=>renderBase(<ConfirmDialogProvider>{ui}</ConfirmDialogProvider>,options);
vi.mock('axios');
vi.mock('../../auth/AuthContext',()=>({useAuth:()=>({isAdmin:false,capabilities:['config.read','calls.read'],user:null})}));
vi.mock('../../components/dashboard/DashboardHealth',()=>({useDashboardHealth:()=>({snapshot:null,loading:false,isStale:true})}));
vi.mock('../../components/assistant/AskAvaDrawer',()=>({openAskAva:vi.fn()}));
const historyUrl='/api/home/overview?window=24h&calls_window=24h&section=history';
const agentsUrl='/api/home/overview?section=agents';
const history={window:{since:'2026-01-01T00:00:00Z',until:'2026-01-02T00:00:00Z',hours:24,timezone:'UTC'},observed_at:'2026-01-02T00:00:00Z',history:{state:'ready',total:21,outcomes:{completed:21,transferred:0,abandoned:0,no_response:0,failed:0,unknown:0},duration:{average_seconds:30,median_seconds:30,sample_calls:21,denominator:'Recorded durations'},latency:{median_ms:500,sample_calls:2,sample_turns:4,coverage:'pipeline_calls_only',definition:'Processing start to first audio'},recent_calls:[{record_id:null,start_time:'2026-01-01T12:00:00Z',duration_seconds:30,outcome:'completed',caller_label:'Synthetic masked caller',agent_name:'Reception',agent_slug:'reception',agent_join_state:'matched'}]},arrivals:{state:'ready',minutes:1440,bucket_seconds:1440,buckets:[{since:'2026-01-01T23:59:00Z',calls:2}]}};
const agents={observed_at:history.observed_at,agents:{state:'ready',enabled:4,disabled:1,total:5,issues:0,rows:[]}};
let agentRead:()=>Promise<{data:unknown}>;
let historyRead:()=>Promise<{data:unknown}>;
const page=(store=new QueryStore())=>render(<QueryContext.Provider value={store}><MemoryRouter><Home/></MemoryRouter></QueryContext.Provider>);
beforeEach(()=>{
 vi.resetAllMocks();agentRead=async()=>({data:agents});historyRead=async()=>({data:history});
 vi.mocked(axios.get).mockImplementation(async url=>{
  if(url===historyUrl)return historyRead();if(url===agentsUrl)return agentRead();
  if(url==='/api/alerts?limit=6')return {data:{alerts:[],attention:null}};
  if(url==='/api/home/checklist')return {data:{items:[],dismissed:true}};
  if(url==='/api/v1/health')return {data:{state:'ready',components:[]}};
  if(url==='/api/wizard/status')return {data:{stage:'complete'}};
  throw Error('Unexpected synthetic URL');
 });
});
const historyVisible=async()=>{expect(await screen.findByText('Synthetic masked caller')).toBeVisible();expect(within(screen.getByRole('region',{name:'Call outcomes'})).getAllByText('21').length).toBeGreaterThan(0);expect(screen.getByText('0.50 s')).toBeVisible();};
it('renders validated history while agent settings remain in flight',async()=>{
 agentRead=()=>new Promise(()=>{});page();await historyVisible();
 expect(within(screen.getByRole('region',{name:'Agents'})).getAllByText('Loading…').length).toBeGreaterThan(0);
 expect(screen.queryByText('Recent calls unavailable.')).toBeNull();
});
it.each(['rejected','malformed','unavailable'])('keeps history when agent section is %s',async mode=>{
 agentRead=mode==='rejected'?async()=>{throw Error('Synthetic agent read failed');}:async()=>({data:mode==='malformed'?{agents:{state:'ready'}}:{agents:{state:'unavailable',enabled:null,disabled:null,total:null,issues:null,rows:[]},observed_at:history.observed_at}});
 page();await historyVisible();expect(within(screen.getByRole('region',{name:'Agents'})).getAllByText('Unavailable').length).toBeGreaterThan(0);
 expect(screen.queryByText('Recent calls unavailable.')).toBeNull();
});
it('does not discard valid history because an unrelated agents key or arrivals shape is malformed',async()=>{
 historyRead=async()=>({data:{...history,agents:{state:'ready'},arrivals:{state:'ready'}}});page();await historyVisible();
 expect(screen.getByRole('img',{name:'Call starts unavailable'})).toBeVisible();
 expect(within(screen.getByRole('region',{name:'Agents'})).getByText('4')).toBeVisible();
});
it('keeps agent settings when history shape is malformed',async()=>{
 historyRead=async()=>({data:{...history,history:{state:'ready'}}});page();
 expect(await screen.findByText('Recent calls unavailable.')).toBeVisible();expect(within(screen.getByRole('region',{name:'Agents'})).getByText('4')).toBeVisible();
});
it('isolates a failed agent revalidation and retries only that section',async()=>{
 const store=new QueryStore();page(store);await historyVisible();await screen.findByText('4');
 let finish!:(value:{data:unknown})=>void;agentRead=()=>new Promise(resolve=>{finish=resolve;});
 await act(async()=>store.invalidate(['home/overview/agents']));await historyVisible();
 await act(async()=>finish({data:{agents:{state:'ready'}}}));
 expect(within(screen.getByRole('region',{name:'Agents'})).getAllByText('Unavailable').length).toBeGreaterThan(0);await historyVisible();
 agentRead=async()=>({data:{...agents,agents:{...agents.agents,enabled:6,total:7}}});
 fireEvent.click(screen.getByRole('button',{name:'Retry'}));await waitFor(()=>expect(within(screen.getByRole('region',{name:'Agents'})).getByText('6')).toBeVisible());
 expect(vi.mocked(axios.get).mock.calls.filter(([url])=>url===historyUrl)).toHaveLength(1);
 expect(vi.mocked(axios.get).mock.calls.filter(([url])=>url===agentsUrl)).toHaveLength(3);await historyVisible();
});
