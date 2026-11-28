import {MemoryRouter} from 'react-router-dom';
// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render as renderBase, screen, within, fireEvent } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { OverviewCards } from './OverviewCards';
import type { Overview } from './types';
const render=(ui:Parameters<typeof renderBase>[0],options?:Parameters<typeof renderBase>[1])=>renderBase(<MemoryRouter>{ui}</MemoryRouter>,options);
const fixture: Overview = { window:{since:'2026-01-01T00:00:00Z',until:'2026-01-02T00:00:00Z',hours:24,timezone:'UTC'},observed_at:'2026-01-02T00:00:00Z',history:{state:'ready',total:21,outcomes:{completed:6,transferred:5,abandoned:4,no_response:3,failed:2,unknown:1},duration:{average_seconds:90,sample_calls:20,denominator:'Recorded durations'},latency:{median_ms:260,sample_calls:4,sample_turns:8,coverage:'pipeline_calls_only',definition:'Processing start to first audio'},recent_calls:[]},arrivals:{state:'ready',minutes:5,bucket_seconds:60,buckets:[{since:'2026-01-01T23:59:00Z',calls:2}]},agents:{state:'ready',enabled:4,disabled:2,total:6,issues:1,rows:[]}};
it('uses all six recorded outcomes and honest pipeline coverage with independent duration samples',()=>{
 render(<OverviewCards data={fixture} activeCalls={0} observedAt={fixture.observed_at} minutes={5} setMinutes={()=>{}}/>);
 const outcomes=screen.getByRole('region',{name:'Call outcomes'});for(const label of ['Completed','Transferred','Abandoned','No response','Failed','Unknown']) expect(within(outcomes).getByText(label)).toBeVisible();
 expect(within(outcomes).getByText('21')).toBeVisible();expect(screen.getByText('0.26 s')).toBeVisible();expect(screen.getByText(/4 calls · 8 measured replies/)).toBeVisible();expect(screen.getByText(/20 measured calls/)).toBeVisible();expect(within(screen.getByRole('region',{name:'Calls'})).getByText('0')).toBeVisible();
});
it('shows unavailable rather than zero or retained active counts and separates failed history from roster',()=>{
 render(<OverviewCards data={{...fixture,history:{...fixture.history,state:'unavailable'}}} activeCalls={null} minutes={5} setMinutes={()=>{}}/>);
 expect(within(screen.getByRole('region',{name:'Calls'})).getByText('Unavailable')).toBeVisible();expect(within(screen.getByRole('region',{name:'Agents'})).getByText('4')).toBeVisible();expect(screen.queryByText('0.26 s')).toBeNull();
});
it('changes only the explicitly selected arrival window',()=>{const change=vi.fn();render(<OverviewCards data={fixture} activeCalls={null} minutes={5} setMinutes={change}/>);fireEvent.click(screen.getByRole('button',{name:'30m'}));expect(change).toHaveBeenCalledWith(30);expect(screen.getByText('Call starts per minute')).toBeVisible();});
it('rounds durations before separating minutes and seconds and labels unmeasured agent types',()=>{render(<OverviewCards data={{...fixture,history:{...fixture.history,duration:{...fixture.history.duration,average_seconds:59.9},latency:{...fixture.history.latency,median_ms:null}}}} activeCalls={null} minutes={5} setMinutes={()=>{}}/>);expect(screen.getByText('1m 0s')).toBeVisible();expect(screen.getByText('Not measured for this agent type')).toBeVisible();expect(screen.queryByText('0m 60s')).toBeNull();});
it('keeps tooltip buttons outside paragraph wrappers',()=>{
 const {container}=render(<OverviewCards data={fixture} activeCalls={0} minutes={5} setMinutes={()=>{}}/>);
 const tooltips=container.querySelectorAll('button[aria-expanded]');
 expect(tooltips.length).toBeGreaterThan(0);
 for(const tooltip of tooltips) expect(tooltip.closest('p')).toBeNull();
});
