// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {fireEvent,render,screen,within,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import AgentsPage from './AgentsPage';
import {ConfirmDialogProvider} from '../hooks/useConfirmDialog';
// Unmodified responses captured from existing call-summary API and roster synthetic SQLite fixtures.
import responses from './__payloads__/AgentsPage.by-agent.json';
vi.mock('axios');
const agents=['sales','support','idle'].map(slug=>({slug,display_name:slug[0].toUpperCase()+slug.slice(1),provider:slug==='support'?'missing':'local',prompt:'',is_active:1,is_default:slug==='sales'?1:0,is_operator_managed:1}));
beforeEach(()=>{vi.resetAllMocks();localStorage.clear();vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/agents'?agents:String(url).includes('summary/by-agent')?responses[new URL(String(url),'http://fixture').searchParams.get('period') as keyof typeof responses]:String(url).includes('section=agents')?{agents:{state:'ready',enabled:3,disabled:0,total:3,issues:1,rows:agents.map(agent=>({slug:agent.slug,enabled:true,issues:agent.slug==='support'?[{code:'provider_missing',detail:'The selected provider is missing.',href:'/providers'}]:[]}))}}:{tools:[]}}));});
it('renders actual call-summary row keys, rolling periods, medians, nulls and zero-call agents',async()=>{
 render(<ConfirmDialogProvider><MemoryRouter><AgentsPage/></MemoryRouter></ConfirmDialogProvider>);
 const sales=await screen.findByRole('article',{name:'Sales'});
 await within(sales).findByText(/1m 1s median duration/);
 expect(within(sales).getByText(/150ms median latency/)).toBeVisible();
 const support=screen.getByRole('article',{name:'Support'});
 expect(within(support).getByText(/— median latency/)).toBeVisible();
 const idle=screen.getByRole('article',{name:'Idle'});
 expect(within(idle).getByText('0')).toBeVisible();
 expect(within(idle).getByText(/— median duration/)).toBeVisible();
 expect(screen.getByLabelText('Calls by agent period')).toHaveDisplayValue('Last 24 hours · UTC');
 for(const [period,calls,median,share] of [['7d','4','1m 4s','57%'],['30d','22','1m 23s','52%'],['all','31','1m 30s','52%']] as const){
  fireEvent.change(screen.getByLabelText('Calls by agent period'),{target:{value:period}});
  await within(support).findByText(calls);
  expect(within(support).getByText(new RegExp(median+' median duration'))).toBeVisible();
  expect(within(support).getByText(/200ms median latency/)).toBeVisible();
  expect(within(screen.getByRole('region',{name:'Calls by agent'})).getByText(share)).toBeVisible();
 }
 fireEvent.click(screen.getByRole('button',{name:'List view'}));
 await waitFor(()=>expect(screen.getByRole('row',{name:'Support'})).toHaveTextContent('31 calls'));
 expect(screen.queryByText(/average duration/)).toBeNull();
 expect(screen.queryByText(/statistics are unavailable/i)).toBeNull();
});
