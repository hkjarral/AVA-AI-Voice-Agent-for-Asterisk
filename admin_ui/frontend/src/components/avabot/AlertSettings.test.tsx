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
    kinds:[{id:'agent_failing',label:'Calls failing',available:true,guidance:'Three distinct calls at one stage.'},{id:'caller_waiting',label:'Caller waiting',available:true,guidance:'Known queue entry only.'},{id:'extension_offline',label:'Extension offline',available:true,guidance:'Selected transfer extensions only.'},{id:'phone_line_down',label:'Trunk down',available:false,guidance:'No verified trunk monitoring source is connected yet.'}],
    eligible_extensions:[{id:'PJSIP/100',label:'PJSIP 100'}],extensions_available:true};
function show(){render(<MemoryRouter><AlertSettings/></MemoryRouter>);}
it('explains defaults, unavailable evidence and saves versioned rules with selected extensions',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,version:2,selected_extensions:['PJSIP/100'],thresholds:{...snapshot.thresholds,wait_hold:90}}});
    show();await screen.findByRole("switch",{name:"Trunk down"});
    expect(screen.getByRole('switch',{name:'Trunk down'})).toBeDisabled();
    fireEvent.click(screen.getByRole('button',{name:'About Trunk down'}));
    expect(screen.getByRole('tooltip')).toHaveTextContent(/No verified trunk monitoring/);
    fireEvent.keyDown(screen.getByRole('button',{name:'About Trunk down'}),{key:'Escape'});
    fireEvent.click(screen.getByRole('button',{name:'Configure Thresholds'}));
    fireEvent.click(screen.getByRole('button',{name:'About Queue or transfer wait (seconds)'}));
    expect(screen.getByRole('tooltip')).toHaveTextContent(/Default 60 seconds/);
    expect(screen.getByLabelText('Queue or transfer wait (seconds)')).toHaveAttribute('max','3600');
    fireEvent.change(screen.getByLabelText('Queue or transfer wait (seconds)'),{target:{value:'90'}});
    fireEvent.click(screen.getByRole('button',{name:'Configure Extension offline'}));
    expect(screen.queryByLabelText('Queue or transfer wait (seconds)')).toBeNull();
    fireEvent.click(screen.getByRole('checkbox',{name:'Monitor PJSIP 100'}));
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByText(/^Saved( ·|$)/)).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith('/api/chat/alert-settings',{enabled:snapshot.enabled,daily_time:null,registration_reads:false,selected_extensions:['PJSIP/100'],thresholds:{...snapshot.thresholds,wait_hold:90},expected:1});
});
it('blocks invalid ranges and requires refresh after a stale or uncertain save',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockRejectedValue({response:{status:409}});
    show();fireEvent.click(await screen.findByRole('button',{name:'Configure Thresholds'}));
    const input=screen.getByLabelText('Queue or transfer wait (seconds)');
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
    show();fireEvent.click(await screen.findByRole('button',{name:'Configure Extension offline'}));
    expect(screen.getByText(/Check Agents and refresh alerts/)).toBeVisible();
    expect(screen.getByText(/automatically watches/)).toBeVisible();
});

it('keeps the alert preference independent of local phone-system access', async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,
        kinds:[{id:'phone_line_down',label:'Trunk down',available:true,guidance:'Checks the local Asterisk registration.'}]}});
    show();
    const read=await screen.findByRole('switch',{name:'Check outgoing trunks'});
    const alert=screen.getByRole('switch',{name:'Trunk down'});
    expect(alert).toBeEnabled();
    fireEvent.click(read);
    expect(alert).toBeEnabled();
    fireEvent.click(alert);
    expect(alert).toBeChecked();
    fireEvent.click(read);
    expect(alert).toBeChecked();
    expect(read).not.toBeChecked();
});

it('requires an explicit local daily time and explains withheld checks',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,daily_time:null,daily_timezone:'America/New_York',
        kinds:[{id:'daily_all_is_well',label:'Daily checks passed',available:true,guidance:'Missing or configuration-only evidence withholds the notice.'}]}});
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,daily_time:'09:15',daily_timezone:'America/New_York',version:2}});
    show();
    fireEvent.click(await screen.findByRole('switch',{name:'Daily checks passed'}));
    expect(screen.getByRole('button',{name:'Save Changes'})).toBeDisabled();
    fireEvent.click(screen.getByRole("button",{name:"About Daily checks passed"}));
    expect(screen.getByRole("tooltip")).toHaveTextContent(/configuration-only evidence withholds/);
    const input=screen.getByLabelText('Daily check time');
    expect(input).toHaveAttribute('type','time');
    expect(screen.getByText(/America\/New_York/)).toBeVisible();
    fireEvent.change(input,{target:{value:'09:15'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/alert-settings',expect.objectContaining({daily_time:'09:15',expected:1})));
});

it('shows the truthful withheld startup reason and a plain phone-line check control',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,enabled:{...snapshot.enabled,daily_all_is_well:true},daily_time:'09:00',
        daily_status:{state:'withheld',reason:'line_not_seen_working',message:'The main phone line has not been seen working since AVA started. Daily checks are withheld.'}}});
    show();
    expect(await screen.findByText(/main phone line has not been seen working since AVA started/)).toBeVisible();
    expect(screen.getByRole('switch',{name:'Check outgoing trunks'})).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'About outgoing trunk checks'}));
    expect(screen.getByRole('tooltip')).toHaveTextContent(/does not test incoming calls/i);
});

it('opens the section holding an invalid choice so the warning has a visible cause',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,selected_extensions:['PJSIP/200']}});
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent(/clear unavailable extension choices/);
    // The section opens in an effect after the warning renders, so wait for it.
    expect(await screen.findByRole('checkbox',{name:'Remove unavailable extension PJSIP/200'})).toBeVisible();
    expect(await screen.findByRole('button',{name:'Hide Extension offline'})).toHaveAttribute('aria-expanded','true');
    cleanup();
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,thresholds:{...snapshot.thresholds,wait_hold:0}}});
    show();
    expect(await screen.findByLabelText('Queue or transfer wait (seconds)')).toHaveValue(0);
    expect(await screen.findByRole('button',{name:'Hide Thresholds'})).toHaveAttribute('aria-expanded','true');
});
