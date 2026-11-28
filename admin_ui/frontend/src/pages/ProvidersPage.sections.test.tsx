// @vitest-environment jsdom
import {fireEvent,render,screen,within,waitFor} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {MemoryRouter,Routes,Route} from 'react-router-dom';
import axios from 'axios';
import {beforeEach,expect,it,vi} from 'vitest';
import ProvidersPage from './ProvidersPage';
const f=vi.hoisted(()=>({config:{} as Record<string,any>,read:vi.fn()}));
vi.mock('axios');
vi.mock('../hooks/useConfirmDialog',()=>({useConfirmDialog:()=>({confirm:vi.fn().mockResolvedValue(true)})}));
vi.mock('../hooks/useRestartRequired',()=>({useRestartRequired:()=>({restartRequired:false,refetch:vi.fn()})}));
vi.mock('../utils/configCache',()=>({getCachedConfig:()=>({config:f.config}),loadConfigYaml:f.read}));
beforeEach(()=>{vi.resetAllMocks();f.config={providers:{voice:{type:'google_live',enabled:true},scribe_stt:{type:'openai',capabilities:['stt'],enabled:true}},contexts:{sales:{provider:'voice'}},pipelines:{main:{stt:'scribe_stt'}}};f.read.mockResolvedValue({config:f.config});
 vi.mocked(axios.get).mockImplementation(async url=>({data:String(url).includes('cost-estimate')?{rate_table_date:null,total_estimate:null,providers:[{provider:'voice',unit:'minute',status:'no_rate'}]}:String(url).includes('by-provider')?{full_agents:[],modular:[]}:String(url).includes('providers/health')?{providers:{voice:{status:'error',total:3,failures:1,summary:'1 failed call'}}}:{}}));});
function open(path='/providers'){render(<MemoryRouter initialEntries={[path]}><Routes><Route path="/providers" element={<ProvidersPage/>}/><Route path="/providers/:providerKey" element={<ProvidersPage/>}/></Routes></MemoryRouter>);}
it('switches scoped cards and status filtering without inventing cost data',async()=>{open();await screen.findByRole('heading',{name:'Full agents'});expect(screen.getByText('No rate table yet · estimate arrives in 8.1')).toBeVisible();expect(screen.getByText(/not an invoice/)).toBeVisible();fireEvent.click(screen.getByRole('tab',{name:'Modular providers'}));expect(screen.getByRole('heading',{name:'Modular providers'})).toBeVisible();expect(screen.queryByRole('button',{name:'Settings for voice'})).toBeNull();fireEvent.click(screen.getByRole('tab',{name:'Full agents'}));fireEvent.change(screen.getByRole('combobox',{name:'Status'}),{target:{value:'failing'}});expect(screen.getByRole('button',{name:'Settings for voice'})).toBeVisible();expect(screen.queryByText(/API key rejected/)).toBeNull();});
it('opens the saved provider page with four tabs and retained hidden field state',async()=>{open('/providers/voice');await screen.findByRole('heading',{name:/voice/});expect(screen.getByRole('link',{name:'Back to Providers'})).toBeVisible();for(const name of ['Connection','Models & voice','Audio','Advanced'])expect(screen.getByRole('tab',{name})).toBeVisible();fireEvent.click(screen.getByRole('tab',{name:'Models & voice'}));const model=screen.getByRole('combobox',{name:/LLM Model/});const chosen=(model as HTMLSelectElement).options[1].value;fireEvent.change(model,{target:{value:chosen}});fireEvent.click(screen.getByRole('tab',{name:'Audio'}));expect(model).not.toBeVisible();fireEvent.click(screen.getByRole('tab',{name:'Models & voice'}));expect(model).toBeVisible();expect(model).toHaveValue(chosen);});
it('handles unknown provider routes without creating or testing anything',async()=>{open('/providers/deleted');expect(await screen.findByRole('alert')).toHaveTextContent('Provider not found');expect(axios.post).not.toHaveBeenCalled();});
it('keeps existing header dialogs available',async()=>{open();fireEvent.click(await screen.findByRole('button',{name:'Ask AVA settings'}));expect(await screen.findByRole('dialog',{name:'Ask AVA settings'})).toBeVisible();fireEvent.click(within(screen.getByRole('dialog')).getByRole('button',{name:'Close'}));await waitFor(()=>expect(screen.queryByRole('dialog')).toBeNull());fireEvent.click(screen.getByRole('button',{name:'Manage API keys'}));expect(await screen.findByRole('dialog',{name:'Provider API keys'})).toBeVisible();});
it('offers the ordered shared periods and sends each directly to the provider summary',async()=>{
 open();
 const period=await screen.findByRole('combobox',{name:'Period'});
 expect(within(period).getAllByRole('option').map(option=>option.textContent)).toEqual(['7d','15d','30d','All']);
 expect(period).toHaveValue('all');
 for(const selected of ['7d','15d','30d','all']){
  fireEvent.change(period,{target:{value:selected}});
  await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/calls/summary/by-provider',{params:{period:selected}}));
  expect(axios.get).toHaveBeenCalledWith('/api/providers/cost-estimate',{params:{period:selected,tab:'full'}});
 }
 const summaryCalls=vi.mocked(axios.get).mock.calls.filter(([url])=>url==='/api/calls/summary/by-provider');
 for(const [,options] of summaryCalls)expect(Object.keys(options?.params||{})).toEqual(['period']);
 expect(screen.queryByRole('option',{name:'Today'})).toBeNull();
});
