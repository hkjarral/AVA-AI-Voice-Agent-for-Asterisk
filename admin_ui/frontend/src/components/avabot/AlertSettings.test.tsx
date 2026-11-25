// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import axios from 'axios';
import {afterEach,expect,it,vi} from 'vitest';
import AlertSettings from './AlertSettings';
vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});
const snapshot={version:1,registration_reads:false,enabled:{agent_failing:true,caller_waiting:true,extension_offline:true,callback_requested:true,phone_line_down:false,unanswered_transfer:false,unusual_activity:false,daily_all_is_well:false},
    selected_extensions:[],thresholds:{line_hold:60,offline_hold:60,recovery_hold:60,failure_count:3,failure_window:300,wait_hold:60,volume_min:10,volume_ratio:3,baseline_samples:7,repeat_count:5,repeat_window:600},
    kinds:[{id:'agent_failing',label:'Calls failing',available:true,guidance:'Three distinct calls at one stage.'},{id:'caller_waiting',label:'Caller waiting',available:true,guidance:'Known queue entry only.'},{id:'extension_offline',label:'Extension offline',available:true,guidance:'Selected transfer extensions only.'},{id:'phone_line_down',label:'Phone line down',available:false,guidance:'No verified trunk monitoring source is connected yet.'}],
    eligible_extensions:[{id:'PJSIP/100',label:'PJSIP 100'}],extensions_available:true};
function show(){render(<MemoryRouter><AlertSettings/></MemoryRouter>);}
it('explains defaults, unavailable evidence and saves versioned rules with selected extensions',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,version:2,selected_extensions:['PJSIP/100'],thresholds:{...snapshot.thresholds,wait_hold:90}}});
    show();expect(await screen.findByText(/60 seconds before alerting/)).toBeVisible();
    expect(screen.getByRole('switch',{name:'Phone line down'})).toBeDisabled();
    expect(screen.getByText(/No verified trunk monitoring/)).toBeVisible();
    expect(screen.getByText(/known queue or AVA-owned transfer wait/)).toBeVisible();
    expect(screen.getByLabelText('Queue or transfer wait (seconds)')).toHaveAttribute('max','3600');
    fireEvent.change(screen.getByLabelText('Queue or transfer wait (seconds)'),{target:{value:'90'}});
    fireEvent.click(screen.getByRole('checkbox',{name:'Monitor PJSIP 100'}));
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByText('Saved.')).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith('/api/chat/alert-settings',{enabled:snapshot.enabled,daily_time:null,registration_reads:false,selected_extensions:['PJSIP/100'],thresholds:{...snapshot.thresholds,wait_hold:90},expected:1});
});
it('blocks invalid ranges and requires refresh after a stale or uncertain save',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockRejectedValue({response:{status:409}});
    show();const input=await screen.findByLabelText('Queue or transfer wait (seconds)');
    fireEvent.change(input,{target:{value:'0'}});
    expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
    fireEvent.change(input,{target:{value:'90'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Refresh alerts/);
    expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
    fireEvent.click(screen.getByRole('button',{name:'Refresh alerts'}));
    await waitFor(()=>expect(axios.get).toHaveBeenCalledTimes(2));
});
it('shows setup guidance when eligible extensions cannot be read',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,extensions_available:false,eligible_extensions:[]}});
    show();expect(await screen.findByText(/Check Agents and refresh alerts/)).toBeVisible();
    expect(screen.getByText(/Extension-offline monitoring waits/)).toBeVisible();
});

it('requires the local registration check before monitoring a phone line', async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,
        kinds:[{id:'phone_line_down',label:'Phone line down',available:true,guidance:'Checks the local Asterisk registration.'}]}});
    show();
    const read=await screen.findByRole('switch',{name:'Read local Asterisk registrations'});
    const alert=screen.getByRole('switch',{name:'Phone line down'});
    expect(alert).toBeDisabled();
    fireEvent.click(read);
    expect(alert).toBeEnabled();
    fireEvent.click(alert);
    expect(alert).toBeChecked();
    fireEvent.click(read);
    expect(alert).not.toBeChecked();
    expect(alert).toBeDisabled();
});

it('requires an explicit local daily time and explains withheld checks',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,daily_time:null,daily_timezone:'America/New_York',
        kinds:[{id:'daily_all_is_well',label:'Daily checks passed',available:true,guidance:'Missing or configuration-only evidence withholds the notice.'}]}});
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,daily_time:'09:15',daily_timezone:'America/New_York',version:2}});
    show();
    fireEvent.click(await screen.findByRole('switch',{name:'Daily checks passed'}));
    expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
    expect(screen.getByText(/configuration-only evidence withholds/)).toBeVisible();
    const input=screen.getByLabelText('Daily check time');
    expect(input).toHaveAttribute('type','time');
    expect(screen.getByText(/America\/New_York/)).toBeVisible();
    fireEvent.change(input,{target:{value:'09:15'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/alert-settings',expect.objectContaining({daily_time:'09:15',expected:1})));
});
