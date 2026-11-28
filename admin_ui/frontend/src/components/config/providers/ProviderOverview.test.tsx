// @vitest-environment jsdom
import {render,screen} from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import {expect,it,vi} from 'vitest';
import {ProviderOverview,type ProviderCost} from './ProviderOverview';
const base={entries:[['cloud_llm',{enabled:true,capabilities:['llm']}]] as [string,any][],config:{},health:{},healthUnavailable:false,summary:{period:'all',full_agents:[],modular:[]},summaryUnavailable:false,costUnavailable:false,onAttention:vi.fn()};
it('keeps missing cost evidence explicit and explains token billing',()=>{render(<ProviderOverview {...base} tab="modular" cost={{rate_table_date:null,total_estimate:null,providers:[{provider:'cloud_llm',unit:'token',status:'no_rate'}]}}/>);expect(screen.getByText('No rate table yet')).toBeVisible();expect(screen.getByText('Estimate not available yet')).toBeVisible();expect(screen.getByText(/estimate in 8.1/)).toBeVisible();expect(screen.getByText(/not an invoice/)).toBeVisible();});
it('shows a returned dated rate table and rates without manufacturing totals',()=>{const cost:ProviderCost={rate_table_date:'2026-01-01',currency:'USD',total_estimate:1.25,providers:[{provider:'cloud_llm',unit:'minute',status:'estimated',rate:0.01,total:1.25}]};render(<ProviderOverview {...base} tab="full" cost={cost}/>);expect(screen.getByText('Rate table dated 2026-01-01')).toBeVisible();expect(screen.getByText('USD 1.25')).toBeVisible();expect(screen.getByText(/0.01 \/ minute/)).toBeVisible();});
