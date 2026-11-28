import {ConfirmDialogProvider} from '../../hooks/useConfirmDialog';
// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render as renderBase,screen,waitFor,within} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import Home from './Home';
import {QueryContext,QueryStore} from '../../lib/query';

const render=(ui:Parameters<typeof renderBase>[0],options?:Parameters<typeof renderBase>[1])=>renderBase(<ConfirmDialogProvider>{ui}</ConfirmDialogProvider>,options);
vi.mock('axios');
const auth=vi.hoisted(()=>({isAdmin:true,capabilities:['config.read','calls.read','calls.content'],user:{is_recovery:false}}));
vi.mock('../../auth/AuthContext',()=>({useAuth:()=>auth}));
vi.mock('../../components/dashboard/DashboardHealth',()=>({useDashboardHealth:()=>({snapshot:null,loading:false,isStale:true})}));
const call={record_id:'synthetic-failed',start_time:'2026-01-02T00:00:00Z',duration_seconds:3,outcome:'failed',caller_label:'Caller ending 0149',agent_name:'Desk',agent_slug:'desk',agent_join_state:'matched'};
const info={id:'restart',kind:'service_restarted',state:'open',subject:'admin',summary:'Service restarted',detail:'Info only',severity:'info',href:'/docker',last_seen:call.start_time};
const warning={...info,id:'warning',kind:'service_warning',severity:'warning',summary:'Service needs attention'};
let data:any;
const page=()=>render(<QueryContext.Provider value={new QueryStore()}><MemoryRouter><Home/></MemoryRouter></QueryContext.Provider>);
beforeEach(()=>{
 vi.resetAllMocks();auth.isAdmin=true;
 data={window:{since:'2026-01-01T00:00:00Z',until:'2026-01-02T00:00:00Z',hours:24,timezone:'UTC'},observed_at:'2026-01-02T00:00:00Z',history:{state:'ready',total:40,outcomes:{completed:27,transferred:0,abandoned:0,no_response:0,failed:13,unknown:0},duration:{average_seconds:3,median_seconds:3,sample_calls:40},latency:{median_ms:null,sample_calls:0,sample_turns:0},recent_calls:[],attention_calls:[call],attention_total:13},arrivals:{state:'ready',minutes:5,bucket_seconds:60,buckets:[]},agents:{state:'ready',enabled:1,issues:0,disabled:1,total:2,rows:[{slug:'disabled',name:'Disabled desk',enabled:false,issues:[{code:'bad',detail:'Disabled issue',href:'/agents'}]}]}};
 vi.mocked(axios.get).mockImplementation(async url=>{
  if(String(url).startsWith('/api/home/overview'))return {data};
  if(url==='/api/alerts?limit=6')return {data:{alerts:[info,warning],attention:info}};
  if(url==='/api/home/checklist')return {data:{items:[],dismissed:true,show_chat_card:true,whats_new:{available:true,dismissed:false,pending:{agents:true}}}};
  if(url==='/api/chat/bot')return {data:{installation_epoch:null,enabled:false,channel_state:'offline',license_state:'idle'}};
  if(url==='/api/home/engine-recovery')return {data:{item:null}};
  if(url==='/api/wizard/status')return {data:{stage:'complete'}};
  if(url==='/api/v1/health')return {data:{state:'ready',components:[]}};
  throw Error('Unexpected synthetic request');
 });
});
it('places release checklist above cards; folds bot setup and removes only specified loose sections',async()=>{
 page();await screen.findByText("What's new in 8.0");
 expect(screen.getByText("What's new in 8.0").compareDocumentPosition(screen.getByRole('region',{name:'Calls'}))&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
 expect(screen.queryByRole('heading',{name:'Alerts'})).toBeNull();expect(screen.queryByRole('textbox',{name:'Ask AVA'})).toBeNull();expect(screen.queryByRole('link',{name:'Phone lines'})).toBeNull();
 expect(await screen.findByText('Put AVA in your chat app')).toBeVisible();expect(screen.getByRole('link',{name:'Set up AVA Bot'})).toHaveAttribute('href','/ava-bot');
 expect(screen.getAllByText('Put AVA in your chat app')).toHaveLength(1);expect(screen.queryByText('Agents need attention')).toBeNull();
 expect(screen.getByRole('link',{name:'0 issues'})).toHaveAttribute('href','/agents?status=attention');
});
it('uses whole-window failed calls before service warnings and never promotes restart info',async()=>{
 page();const banner=await screen.findByRole('region',{name:'Needs attention'});
 const review=within(banner).getByRole('link',{name:'Review call →'});expect(review).toHaveAttribute('href','/history?id=synthetic-failed&tab=details');
 expect(review.compareDocumentPosition(within(banner).getByText('Service needs attention'))&Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
 expect(within(banner).queryByText('Service restarted')).toBeNull();
 expect(within(banner).getByRole('link',{name:'View details'})).toHaveAttribute('href','/?view=topology');
 const more=within(banner).getByRole('link',{name:'and 12 more → Call history (filtered)'});
 const params=new URLSearchParams(more.getAttribute('href')!.split('?')[1]);expect(params.get('outcome')).toBe('failed,error,abandoned');expect(params.get('start_date')).toBe(data.window.since);expect(params.get('end_date')).toBe(data.window.until);
});
it('shows no attention banner for info-only alerts and no failed calls',async()=>{
 data.history.attention_calls=[];data.history.attention_total=0;
 const get=vi.mocked(axios.get).getMockImplementation()!;vi.mocked(axios.get).mockImplementation((url,options)=>url==='/api/alerts?limit=6'?Promise.resolve({data:{alerts:[info],attention:info}}):get(url,options));
 page();await screen.findByText("What's new in 8.0");await waitFor(()=>expect(screen.queryByRole('region',{name:'Needs attention'})).toBeNull());
});
it('preserves Describe an agent for authorized administrators when the loose Ask form is removed',async()=>{
 auth.capabilities.push('config.approve');page();expect(await screen.findByRole('link',{name:'Describe an agent'})).toHaveAttribute('href','/agents/new/describe');expect(screen.queryByRole('textbox',{name:'Ask AVA'})).toBeNull();
});
