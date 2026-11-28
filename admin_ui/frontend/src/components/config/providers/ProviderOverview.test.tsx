// @vitest-environment jsdom
import {fireEvent,render,screen,within} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {expect,it,vi} from 'vitest';
import {ProviderOverview} from './ProviderOverview';
const base={entries:[['cloud_llm',{enabled:true,capabilities:['llm']}]] as [string,any][],config:{},health:{},healthUnavailable:false,summary:{period:'all',full_agents:[],modular:[]},summaryUnavailable:false,costUnavailable:false,onAttention:vi.fn()};
it('shows the agreed cost placeholder without provider price rows',()=>{
 render(<ProviderOverview {...base} tab="modular" cost={{rate_table_date:null,total_estimate:null,providers:[{provider:'cloud_llm',unit:'token',status:'no_rate'}]}}/>);
 const card=screen.getByLabelText('Cost (estimate)');
 expect(within(card).getByText('—')).toBeVisible();
 expect(within(card).getByText('No rate table yet · estimate arrives in 8.1')).toBeVisible();
 expect(within(card).getByRole('button',{name:'Set my rates'})).toBeDisabled();
 expect(within(card).queryByText(/cloud_llm/)).toBeNull();
 expect(within(card).getByText(/not an invoice/)).toBeVisible();
 fireEvent.focus(within(card).getByRole('button',{name:'Set my rates help'}));
 expect(screen.getByRole('tooltip')).toHaveTextContent('Custom rates are planned for 8.1');
});
it('ranks the top four by call count in aligned seconds and count columns',()=>{
 const providers=[['alpha',20,850,20],['bravo',1025,1234,1010],['charlie',100,100,100],['delta',50,null,0],['echo',2,750,2]] as const;
 render(<ProviderOverview {...base} entries={providers.map(([key])=>[key,{}])} tab="full" cost={null} summary={{period:'all',modular:[],full_agents:providers.map(([provider,calls,median_first_reply_ms,measured_calls])=>({provider,calls,median_first_reply_ms,measured_calls}))}}/>);
 const card=screen.getByLabelText('Latency by provider');
 expect(within(card).getByText('Median first reply')).toBeVisible();
 expect(within(card).getByText('Calls')).toBeVisible();
 expect(within(card).getAllByRole('row').map(row=>row.textContent)).toEqual(['bravo1.2 s1,025','charlie0.1 s100','deltaNo measured calls50','alpha0.8 s20']);
 expect(within(card).getAllByRole('button')).toHaveLength(1);
 expect(within(card).getByRole('link',{name:'All providers →'})).toHaveAttribute('href','#provider-list');
 fireEvent.focus(within(card).getByRole('button',{name:'About Latency by provider'}));
 expect(screen.getByRole('tooltip')).toHaveTextContent('measured calls');
});
