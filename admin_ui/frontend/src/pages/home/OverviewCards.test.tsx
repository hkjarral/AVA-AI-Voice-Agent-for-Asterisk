import {MemoryRouter} from 'react-router-dom';
// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { render as renderBase, screen, within, fireEvent } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { OverviewCards } from './OverviewCards';
import {parseOverviewHistory,type Overview} from './types';
const render=(ui:Parameters<typeof renderBase>[0],options?:Parameters<typeof renderBase>[1])=>renderBase(<MemoryRouter>{ui}</MemoryRouter>,options);
const fixture: Overview = { window:{since:'2026-01-01T00:00:00Z',until:'2026-01-02T00:00:00Z',hours:24,timezone:'UTC'},observed_at:'2026-01-02T00:00:00Z',history:{state:'ready',total:21,outcomes:{completed:6,transferred:5,abandoned:4,no_response:3,failed:2,unknown:1},duration:{average_seconds:90,median_seconds:30,sample_calls:20,denominator:'Recorded durations'},latency:{median_ms:260,sample_calls:4,sample_turns:8,coverage:'pipeline_calls_only',definition:'Processing start to first audio'},recent_calls:[]},arrivals:{state:'ready',minutes:1440,bucket_seconds:1440,buckets:[{since:'2026-01-01T23:59:00Z',calls:2}]},agents:{state:'ready',enabled:4,disabled:2,total:6,issues:1,rows:[]}};
it('shows Completed, Transferred and Total figures, tinted outcome pills and one quality footnote line',()=>{
 render(<OverviewCards data={fixture} activeCalls={0} observedAt={fixture.observed_at} outcomesWindow={fixture.window} callsWindow="24h" setCallsWindow={()=>{}}/>);
 const outcomes=within(screen.getByRole('region',{name:'Call outcomes'}));
 for(const [caption,figure] of [['Completed','6'],['Transferred','5'],['Total','21']]) expect(outcomes.getByText(caption).previousElementSibling).toHaveTextContent(figure);
 expect(outcomes.getByRole('link',{name:'4 Abandoned'})).toHaveClass('bg-brand-muted');
 expect(outcomes.getByRole('link',{name:'2 Failed'})).toHaveClass('bg-danger-muted');
 expect(outcomes.getByRole('link',{name:'3 No response'})).toBeVisible();
 expect(outcomes.getByText('1 Unknown').tagName).toBe('SPAN');
 expect(outcomes.getByText('Recorded calls · last 24 hours · UTC')).toBeVisible();
 const quality=within(screen.getByRole('region',{name:'Conversation quality'}));
 expect(quality.getByText('0.26 s')).toBeVisible();
 expect(quality.getByText("Latency: AVA's first reply after the caller stops · 4 of 21 calls measured")).toBeVisible();
 expect(quality.queryByText(/measured replies/)).toBeNull();
 expect(quality.queryByText(fixture.history.latency.definition)).toBeNull();
 expect(within(screen.getByRole('region',{name:'Calls'})).getByText('0')).toBeVisible();
});
it('links each outcome pill to Call history filtered by its stored outcome and the card window',()=>{
 render(<OverviewCards data={fixture} activeCalls={0} outcomesWindow={fixture.window} callsWindow="24h" setCallsWindow={()=>{}}/>);
 const params=(name:string)=>new URLSearchParams(screen.getByRole('link',{name}).getAttribute('href')!.split('?')[1]);
 expect(params('2 Failed').get('outcome')).toBe('failed,error');
 expect(params('3 No response').get('outcome')).toBe('no_input_timeout');
 expect(params('4 Abandoned').get('start_date')).toBe(fixture.window.since);
 expect(params('4 Abandoned').get('end_date')).toBe(fixture.window.until);
});
it.each([[1,1,'1 of 1 call measured'],[0,2,'0 of 2 calls measured'],[3,null,'3 calls measured']] as const)('pluralises the quality footnote for %s of %s',(measured,total,text)=>{
 render(<OverviewCards data={{...fixture,history:{...fixture.history,total,latency:{...fixture.history.latency,sample_calls:measured}}}} activeCalls={0} callsWindow="24h" setCallsWindow={()=>{}}/>);
 expect(screen.getByText(`Latency: AVA's first reply after the caller stops · ${text}`)).toBeVisible();
});
it('shows unavailable rather than zero or retained active counts and separates failed history from roster',()=>{
 render(<OverviewCards data={{...fixture,history:{...fixture.history,state:'unavailable'}}} activeCalls={null} callsWindow="24h" setCallsWindow={()=>{}}/>);
 expect(within(screen.getByRole('region',{name:'Calls'})).getByText('Unavailable')).toBeVisible();expect(within(screen.getByRole('region',{name:'Agents'})).getByText('4')).toBeVisible();expect(screen.queryByText('0.26 s')).toBeNull();
});
it('changes only the explicitly selected arrival window',()=>{const change=vi.fn();render(<OverviewCards data={fixture} activeCalls={null} callsWindow="24h" setCallsWindow={change}/>);fireEvent.click(screen.getByRole('radio',{name:'30m'}));expect(change).toHaveBeenCalledWith('30m');expect(screen.getByText('Call starts')).toBeVisible();});
it('rounds durations before separating minutes and seconds and labels unmeasured agent types',()=>{render(<OverviewCards data={{...fixture,history:{...fixture.history,duration:{...fixture.history.duration,median_seconds:59.9},latency:{...fixture.history.latency,median_ms:null}}}} activeCalls={null} callsWindow="24h" setCallsWindow={()=>{}}/>);expect(screen.getByText('1m 0s')).toBeVisible();expect(screen.getByText('Not measured for this agent type')).toBeVisible();expect(screen.queryByText('0m 60s')).toBeNull();});
it('carries no help glyphs and draws the call-start bars in the accent token',()=>{
 const {container}=render(<OverviewCards data={fixture} activeCalls={0} callsWindow="24h" setCallsWindow={()=>{}}/>);
 expect(container.querySelector('button[aria-expanded]')).toBeNull();
 expect(screen.getByRole('img',{name:'Call starts: 2'}).firstElementChild).toHaveClass('bg-brand-text');
});
it('shows the Agents roster with the configured count and the two-line caption',()=>{
 render(<OverviewCards data={fixture} activeCalls={0} callsWindow="24h" setCallsWindow={()=>{}}/>);
 const agents=within(screen.getByRole('region',{name:'Agents'}));
 expect(agents.getByText('6 configured')).toBeVisible();
 expect(agents.getByRole('link',{name:'1 issues'})).toHaveClass('text-brand-text');
 expect(agents.getByText(/Agents with issues are included in Enabled\./)).toHaveTextContent('Issue counts are not added to the total.');
});

it('renders the accepted duration median rather than the average',()=>{
 render(<OverviewCards data={fixture} activeCalls={0} callsWindow="24h" setCallsWindow={()=>{}}/>);
 const quality=within(screen.getByRole('region',{name:'Conversation quality'}));
 expect(quality.getByText('Median duration')).toBeVisible();
 expect(quality.getByText('0m 30s')).toBeVisible();
 expect(quality.queryByText('1m 30s')).toBeNull();
 expect(quality.queryByText('Average duration')).toBeNull();
});
it.each([{median:0,label:'0m 0s'},{median:null,label:'No samples yet'}])('keeps the actual duration median $median without an average fallback',({median,label})=>{
 const data={...fixture,history:{...fixture.history,duration:{...fixture.history.duration,median_seconds:median}}};
 render(<OverviewCards data={data} activeCalls={0} callsWindow="24h" setCallsWindow={()=>{}}/>);
 const quality=within(screen.getByRole('region',{name:'Conversation quality'}));
 expect(quality.getByText(label)).toBeVisible();
 expect(quality.queryByText('1m 30s')).toBeNull();
});
it.each([0,null,30])('accepts the nullable duration median contract value %s',median=>{
 const data={...fixture,history:{...fixture.history,duration:{...fixture.history.duration,median_seconds:median}}};
 expect(parseOverviewHistory(data)?.history.duration.median_seconds).toBe(median);
});
it.each([undefined,NaN,Infinity,-1,'30'])('rejects a missing or malformed duration median %s',median=>{
 const data={...fixture,history:{...fixture.history,duration:{...fixture.history.duration,median_seconds:median}}};
 expect(parseOverviewHistory(data)).toBeNull();
});

it.each([24,168,720,null])('accepts window metadata for the selected history period: %s',hours=>{
 expect(parseOverviewHistory({...fixture,window:hours===null?{since:null,until:fixture.window.until,hours:null,label:'all',timezone:'UTC'}:{...fixture.window,hours},period_counts:{'24h':0,'7d':1,'30d':2,all:3}})?.window.hours).toBe(hours);
});
it('preserves absent period preferences in the API contract and optional legacy hang-up data',()=>{
 const parsed=parseOverviewHistory({...fixture,history:{...fixture.history,hangup:{caller:1,ava:2,unknown:3}}});
 expect(parsed?.history.hangup).toEqual({caller:1,ava:2,unknown:3});expect(parseOverviewHistory(fixture)?.period_counts).toBeUndefined();
});
it.each([{caller:0,ava:-1,unknown:1},{caller:0,ava:1,unknown:null},{caller:0,unknown:1}])('rejects malformed ended-by source counts %j',hangup=>{
 expect(parseOverviewHistory({...fixture,history:{...fixture.history,hangup}})).toBeNull();
});
it('accepts the all-time window with its unbounded null start',()=>{
 const response={...fixture,window:{since:null,until:fixture.window.until,hours:null,label:'all',timezone:'UTC'}};
 expect(parseOverviewHistory(response)?.window).toEqual(response.window);
});
it.each(['unavailable','forbidden'])('accepts nullable unavailable summaries for %s history',state=>{
 const parsed=parseOverviewHistory({...fixture,period_counts:null,history:{...fixture.history,state,hangup:null,total:null,outcomes:null,recent_calls:[]}});
 expect(parsed?.period_counts).toBeNull();expect(parsed?.history.hangup).toBeNull();expect(parsed?.history.state).toBe(state);
});
