// @vitest-environment jsdom
import {fireEvent,render,screen,within} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {expect,it,vi} from 'vitest';
import {ProviderOverview} from './ProviderOverview';
vi.mock('../../../lib/uiPreferences',()=>({useUiPreferences:()=>({preferences:{},loading:false,error:'',saving:false,save:async()=>true,retry:()=>{}})}));
const base={entries:[['cloud_llm',{enabled:true,capabilities:['llm']}]] as [string,any][],config:{},health:{},healthUnavailable:false,summary:{period:'all',full_agents:[],modular:[]},summaryUnavailable:false,costUnavailable:false,onAttention:vi.fn()};
it('shows the agreed cost placeholder without provider price rows or glyphs',()=>{
 render(<ProviderOverview {...base} tab="modular" cost={{rate_table_date:null,total_estimate:null,providers:[{provider:'cloud_llm',unit:'token',status:'no_rate'}]}}/>);
 const card=screen.getByLabelText('Cost');
 expect(within(card).getByText('—')).toBeVisible();
 expect(within(card).getByText('No rate table yet · estimate arrives in 8.1')).toBeVisible();
 expect(within(card).getByRole('button',{name:'Set my rates'})).toBeDisabled();
 expect(within(card).queryByText(/cloud_llm/)).toBeNull();
 expect(within(card).getByText(/not an invoice/)).toBeVisible();
 expect(within(card).getByText('Estimate · All time')).toBeVisible();
 expect(within(card).getAllByRole('button')).toHaveLength(1);
});
it('ranks the top four by call count in aligned seconds and count columns',()=>{
 const providers=[['alpha',20,850,20],['bravo',1025,1234,1010],['charlie',100,100,100],['delta',50,null,0],['echo',2,750,2]] as const;
 render(<ProviderOverview {...base} entries={providers.map(([key])=>[key,{}])} tab="full" cost={null} summary={{period:'all',modular:[],full_agents:providers.map(([provider,calls,median_first_reply_ms,measured_calls])=>({provider,calls,median_first_reply_ms,measured_calls}))}}/>);
 const card=screen.getByLabelText('Latency by provider');
 expect(within(card).getByText('Median first reply')).toBeVisible();
 expect(within(card).getByText('Calls')).toBeVisible();
 expect(within(card).getAllByRole('row').slice(1).map(row=>row.textContent)).toEqual(['bravo1.2 s1,025','charlie0.1 s100','deltaNo measured calls50','alpha0.8 s20']);
 // Shared cards carry no title glyph (R3); the measured-calls definition belongs in the card footnote.
 expect(within(card).queryAllByRole('button')).toHaveLength(0);
 expect(within(card).getByText(/caller stops speaking to first reply audio · 1,132 of 1,197 calls measured/)).toBeVisible();
 expect(within(card).getByRole('link',{name:'All providers →'})).toHaveAttribute('href','#provider-list');
});
it('shows the full-agent inventory, tinted health figures and attention chips from existing data',()=>{
 const entries=[['voice',{enabled:true}],['local',{type:'local',enabled:true}],['spare',{enabled:false}]] as [string,any][];
 render(<ProviderOverview {...base} tab="full" entries={entries} period="7d" cost={null} config={{default_provider:'voice',contexts:{sales:{provider:'voice'}}}}
  health={{voice:{status:'healthy',total:4,failures:0},spare:{status:'error',total:3,failures:3,summary:'401 on last 3 calls'}}}
  summary={{period:'7d',modular:[],full_agents:[{provider:'voice',calls:12,measured_calls:10,median_first_reply_ms:800}]}}/>);
 const inventory=screen.getByLabelText('Full agents');
 expect(within(inventory).getByText('3 configured')).toBeVisible();
 expect(within(inventory).getByText('2 cloud')).toBeVisible();
 expect(within(inventory).getByText('1 on this server')).toBeVisible();
 expect(within(inventory).getByText('2 unused')).toBeVisible();
 expect(within(inventory).getByText('Default full agent: voice · 12 calls · last 7 days')).toBeVisible();
 const health=screen.getByLabelText('Health');
 expect(within(health).getByText('Last 24 hours · full agents')).toBeVisible();
 expect(within(health).getByText('spare · 401 on last 3 calls')).toBeVisible();
 fireEvent.click(within(health).getByRole('button',{name:'Show providers that need attention →'}));
 expect(base.onAttention).toHaveBeenCalled();
 expect(screen.getByLabelText('Latency by provider')).toHaveTextContent('Last 7 days');
 expect(within(health).queryByRole('radiogroup')).toBeNull();
});
it('names a pipeline default as a pipeline instead of a full agent',()=>{
 render(<ProviderOverview {...base} tab="full" cost={null} config={{default_provider:'local_hybrid',pipelines:{local_hybrid:{stt:'local_stt',llm:'native_llm',tts:'local_tts'}}}}/>);
 expect(within(screen.getByLabelText('Full agents')).getByText('Default: pipeline local_hybrid · see the Modular tab')).toBeVisible();
 expect(screen.queryByText(/Default full agent/)).toBeNull();
 expect(screen.getByLabelText('Latency by provider')).toHaveTextContent('Full-agent calls only');
});
it('places the period chips in the latency card, not the fixed 24-hour health card',()=>{
 const onPeriodChange=vi.fn();
 const view=render(<ProviderOverview {...base} tab="full" period="30d" cost={null} onPeriodChange={onPeriodChange}/>);
 const health=screen.getByLabelText('Health');
 expect(within(health).queryByRole('radiogroup')).toBeNull();
 expect(within(health).getByText('Last 24 hours · full agents')).toBeVisible();
 const latency=screen.getByLabelText('Latency by provider');
 expect(within(latency).getByText('Period')).toBeVisible();
 expect(within(latency).queryByText('Median first reply')).toBeNull();
 const chips=within(latency).getByRole('radiogroup',{name:'Period'});
 expect(within(chips).getByRole('radio',{name:'30d'})).toHaveAttribute('aria-checked','true');
 fireEvent.click(within(chips).getByRole('radio',{name:'7d'}));
 expect(onPeriodChange).toHaveBeenCalledWith('7d');
 expect(screen.getByLabelText('Latency by provider')).toHaveTextContent('Last 30 days');
 expect(screen.getByLabelText('Cost')).toHaveTextContent('Estimate · Last 30 days');
 view.unmount();
 render(<ProviderOverview {...base} tab="modular" period="30d" cost={null} onPeriodChange={onPeriodChange}/>);
 expect(within(screen.getByRole('region',{name:'Stage latency'})).getByRole('radiogroup',{name:'Period'})).toBeVisible();
});
it('shows modular health and stage latency as aligned tables',()=>{
 const entries=[['a_stt',{capabilities:['stt']}],['b_llm',{capabilities:['llm']}],['c_tts',{capabilities:['tts']}]] as [string,any][];
 render(<ProviderOverview {...base} tab="modular" entries={entries} cost={null} health={{a_stt:{status:'healthy',total:1,failures:0}}}
  summary={{period:'all',full_agents:[],modular:[{provider:'a_stt',kind:'stt',calls:5,measured_calls:5,median_stage_ms:420}]}}/>);
 const health=screen.getByRole('table',{name:'Health by component'});
 expect(within(health).getAllByRole('row').slice(1).map(row=>row.textContent)).toEqual(['Speech to text100','Language model001','Text to speech001']);
 const stages=screen.getByRole('table',{name:'Stage latency'});
 expect(within(stages).getAllByRole('row')[1]).toHaveTextContent('Speech recognised0.42 sa_stt');
});
