// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {expect,it} from 'vitest';
import {RecentCallsCard} from './RecentCallsCard';
import type {OverviewCall} from './types';
const row:OverviewCall={record_id:'protected-uuid',start_time:'2026-01-01T00:00:00Z',duration_seconds:62,outcome:'completed',caller_label:null,agent_slug:null,agent_name:'Unmatched or removed agent',agent_join_state:'unmatched'};
it('uses the protected history detail flow without claiming transcript or recording availability',()=>{render(<MemoryRouter><RecentCallsCard calls={[row]}/></MemoryRouter>);expect(screen.getByRole('link',{name:'Details'})).toHaveAttribute('href','/history?id=protected-uuid&tab=details');expect(screen.getByText('Unknown caller')).toBeVisible();expect(screen.getByText('1m 2s')).toBeVisible();expect(screen.getByText('Unmatched or removed agent')).toBeVisible();expect(screen.queryByRole('button',{name:/audio|transcript/i})).toBeNull();});
it('never converts a failed read into an empty record list',()=>{render(<MemoryRouter><RecentCallsCard calls={[]} unavailable/></MemoryRouter>);expect(screen.getByText('Recent calls unavailable.')).toBeVisible();expect(screen.queryByText('No recorded calls.')).toBeNull();});
it('offers transcript only with a stored availability signal and content permission, using protected details',()=>{const p=render(<MemoryRouter><RecentCallsCard calls={[{...row,has_transcript:true,duration_seconds:59.9}]} canContent/></MemoryRouter>);expect(screen.getByRole('link',{name:'Transcript in call details'})).toHaveAttribute('href','/history?id=protected-uuid&tab=transcript');expect(screen.getByText('1m 0s')).toBeVisible();p.rerender(<MemoryRouter><RecentCallsCard calls={[{...row,has_transcript:true}]} canContent={false}/></MemoryRouter>);expect(screen.queryByRole('link',{name:'Transcript in call details'})).toBeNull();});
it.each([
    ['completed','Completed','text-success'],['transferred','Transferred','text-info'],
    ['abandoned','Abandoned','text-brand-text'],['no_response','No response','text-muted-foreground'],
    ['failed','Failed','text-danger'],['unknown','Unknown','text-muted-foreground'],
    ['custom_outcome','Unknown','text-muted-foreground'],
])('shows the readable semantic badge for %s', (outcome,label,tone) => {
    render(<MemoryRouter><RecentCallsCard calls={[{...row,outcome}]}/></MemoryRouter>);
    expect(screen.getByText(label,{exact:true})).toHaveClass(tone);
});
it('shows loading and denied access as separate recent-call states',()=>{
 const p=render(<MemoryRouter><RecentCallsCard calls={[]} loading/></MemoryRouter>);expect(screen.getByText('Loading recent calls…')).toBeVisible();expect(screen.queryByText('Recent calls unavailable.')).toBeNull();
 p.rerender(<MemoryRouter><RecentCallsCard calls={[]} forbidden/></MemoryRouter>);expect(screen.getByText('You do not have access to recent calls.')).toBeVisible();expect(screen.queryByText('No recorded calls.')).toBeNull();
});

it.each(['[IDENTITY_REDACTED]','[PHONE_REDACTED]',''])('never displays a caller placeholder %s',caller_label=>{
 render(<MemoryRouter><RecentCallsCard calls={[{...row,caller_label}]}/></MemoryRouter>);expect(screen.getByText('Unknown caller')).toBeVisible();if(caller_label)expect(screen.queryByText(caller_label)).toBeNull();
});
