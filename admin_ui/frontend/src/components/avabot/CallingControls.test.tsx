// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup,fireEvent,render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import axios from 'axios';
import {afterEach,expect,it,vi} from 'vitest';
import CallingControls from './CallingControls';
import {hasPendingSettings} from '../../hooks/settingsNavigation';

vi.mock('axios');
vi.mock('./CallingAttempts',()=>({default:()=>null}));
afterEach(()=>{cleanup();vi.resetAllMocks();});
const snapshot={settings:{id:1,timezone:'America/Los_Angeles',window_start:null,window_end:null,daily_cap:5,
    ring_timeout_seconds:25,connected_cap_seconds:180,version:1,outbound_agent_slug:null},suppressed:['15551234567'],
    accounts:[{id:'one',name:'Operator',daily_cap:3}],caller_id:'6789'};
it('shows unset-hours guidance and saves bounded controls with account caps',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,settings:{...snapshot.settings,window_start:'09:00',window_end:'17:00',version:2}}});
    render(<MemoryRouter><CallingControls/></MemoryRouter>);
    expect(await screen.findByText(/Calling hours are not configured/)).toBeVisible();
    expect(screen.getByLabelText('Ring timeout (seconds)')).toHaveAttribute('max','60');
    expect(screen.getByLabelText('Connected-call limit (seconds)')).toHaveAttribute('min','15');
    fireEvent.change(screen.getByLabelText('Calling hours start'),{target:{value:'09:00'}});
    fireEvent.change(screen.getByLabelText('Calling hours end'),{target:{value:'17:00'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByText(/^Saved( ·|$)/)).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith('/api/chat/calling',{timezone:'America/Los_Angeles',window_start:'09:00',window_end:'17:00',
        daily_cap:5,ring_timeout_seconds:25,connected_cap_seconds:180,outbound_agent_slug:null,account_caps:{one:3},expected:1});
});
it('edits do-not-call through a versioned request and refreshes after uncertain writes',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:snapshot});
    vi.mocked(axios.put).mockRejectedValue(new Error('lost response'));
    render(<MemoryRouter><CallingControls/></MemoryRouter>);
    fireEvent.change(await screen.findByLabelText('Phone number'),{target:{value:'+15559999999'}});
    fireEvent.click(screen.getByRole('button',{name:'Add to do-not-call'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/Refresh Calling/);
    expect(axios.put).toHaveBeenCalledWith('/api/chat/calling/suppression',{number:'+15559999999',expected:1,remove:false});
});
const agents=[
    {slug:'main',name:'Main',eligible:true,reason:null,tools:['blind_transfer','hangup_call'],is_default:true},
    {slug:'sales',name:'Sales',eligible:true,reason:null,tools:['hangup_call'],is_default:false},
    {slug:'old',name:'Old',eligible:false,reason:'Agent is not active.',tools:['hangup_call'],is_default:false},
    {slug:'quiet',name:'Quiet',eligible:false,reason:'Agent has no hang-up tool.',tools:[],is_default:false},
];
it('prefills a never-saved form with the suggested agent and default hours until saved',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,agents,suggested_agent_slug:'main'}});
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,agents,suggested_agent_slug:null,
        settings:{...snapshot.settings,window_start:'09:00',window_end:'17:00',outbound_agent_slug:'main',version:2}}});
    render(<MemoryRouter><CallingControls/></MemoryRouter>);
    expect(await screen.findByText('Review and Save to enable the agent.')).toBeVisible();
    expect(screen.getByLabelText('Outbound agent')).toHaveValue('main');
    expect(screen.getByLabelText('Calling hours start')).toHaveValue('09:00');
    expect(screen.getByLabelText('Calling hours end')).toHaveValue('17:00');
    expect(screen.getByLabelText('Time zone')).toHaveValue('America/Los_Angeles');
    expect(screen.getByText(/Calling hours are not configured/)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    expect(await screen.findByText(/^Saved( ·|$)/)).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith('/api/chat/calling',{timezone:'America/Los_Angeles',window_start:'09:00',window_end:'17:00',
        daily_cap:5,ring_timeout_seconds:25,connected_cap_seconds:180,outbound_agent_slug:'main',account_caps:{one:3},expected:1});
    expect(screen.queryByText('Review and Save to enable the agent.')).not.toBeInTheDocument();
    expect(screen.queryByText(/Calling hours are not configured/)).not.toBeInTheDocument();
});
it('lists every agent, disables ineligible ones with a reason and shows the selected tools',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,agents,suggested_agent_slug:null,
        settings:{...snapshot.settings,window_start:'08:00',window_end:'18:00',outbound_agent_slug:'sales'}}});
    render(<MemoryRouter><CallingControls/></MemoryRouter>);
    const select=await screen.findByLabelText('Outbound agent');
    expect(screen.getByRole('option',{name:'Main · 2 tools'})).toBeEnabled();
    expect(screen.getByRole('option',{name:'Old · 1 tool (not active)'})).toBeDisabled();
    expect(screen.getByRole('option',{name:'Quiet · 0 tools (no hang-up tool)'})).toBeDisabled();
    expect(screen.getByText('Tools: hangup_call')).toBeVisible();
    expect(screen.getByLabelText('Calling hours start')).toHaveValue('08:00');
    expect(screen.queryByText('Review and Save to enable the agent.')).not.toBeInTheDocument();
    fireEvent.change(select,{target:{value:'main'}});
    expect(screen.getByText('Tools: blind_transfer, hangup_call')).toBeVisible();
});
it('tests the route with the entered number and shows the message',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,settings:{...snapshot.settings,window_start:'09:00',window_end:'17:00'}}});
    vi.mocked(axios.post).mockResolvedValue({data:{checked_at:1,trunks:[],route:{matched:null,context:null,trunk:null},verdict:'unknown',
        message:'Registered trunks: Main line · route matching is not available on this PBX.'}});
    render(<MemoryRouter><CallingControls/></MemoryRouter>);
    const button=await screen.findByRole('button',{name:'Test the route'});
    expect(button).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Number to test'),{target:{value:'555-555-0123'}});
    fireEvent.click(button);
    expect(await screen.findByText('Registered trunks: Main line · route matching is not available on this PBX.')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/chat/bot/calling/route-test',{number:'555-555-0123'});
});
it('treats the untouched prefilled draft as no pending edit until a field changes',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...snapshot,agents,suggested_agent_slug:'main'}});
    render(<MemoryRouter><CallingControls/></MemoryRouter>);
    expect(await screen.findByText('Review and Save to enable the agent.')).toBeVisible();
    expect(screen.getByRole('button',{name:'Save Changes'})).toBeEnabled();
    expect(hasPendingSettings()).toBe(false);
    fireEvent.change(screen.getByLabelText('Phone number'),{target:{value:'+15550100'}});
    expect(screen.getByRole('button',{name:'Add to do-not-call'})).toBeEnabled();
    expect(screen.getByRole('button',{name:'Refresh Calling'})).toBeEnabled();
    fireEvent.change(screen.getByLabelText('Calling hours end'),{target:{value:'18:00'}});
    expect(hasPendingSettings()).toBe(true);
    expect(screen.getByRole('button',{name:'Add to do-not-call'})).toBeDisabled();
    expect(screen.getByRole('button',{name:'Refresh Calling'})).toBeDisabled();
});
