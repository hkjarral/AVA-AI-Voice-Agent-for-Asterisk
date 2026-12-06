// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, fireEvent, render, screen, waitFor} from '@testing-library/react';
import axios from 'axios';
import {afterEach, expect, it, vi} from 'vitest';
import ReportsPanel from './ReportsPanel';

vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});
const link={id:'link-a',channel:'telegram',external_id:'self',report:{timezone:'America/New_York',proactive:true}};
const row={handle:'fixture',link_id:'link-a',channel:'telegram',group_id:null,local_time:'18:00',weekdays:[0,1,2,3,4],
    version:2,paused:false,state:'held',reason:'license_lapsed',last_occurrence:0};
function serve(links:unknown[]=[link],rows:unknown[]=[row]) {
    vi.mocked(axios.get).mockImplementation(async url=>({data:url.endsWith('/me/links')?links:url.endsWith('/groups')?
        [{channel:'telegram',group_id:'-1001',audience:'counts'}]:rows}));
    vi.mocked(axios.post).mockResolvedValue({});vi.mocked(axios.put).mockResolvedValue({});vi.mocked(axios.delete).mockResolvedValue({});
}
it('lets a named viewer schedule its own DM in site time without looking up group permissions',async()=>{
    serve([link],[]);render(<ReportsPanel named capabilities={['calls.read']} admin={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Schedule report'}));
    expect(screen.getByText(/America\/New_York/)).toBeVisible();
    expect(axios.get).not.toHaveBeenCalledWith('/api/chat/groups',expect.anything());
    expect(screen.queryByRole('combobox',{name:'Approved group'})).toBeNull();
    fireEvent.change(screen.getByLabelText('Local delivery time'),{target:{value:'17:45'}});
    fireEvent.click(screen.getByRole('button',{name:'Save schedule'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/me/reports',{link_id:'link-a',group_id:null,weekdays:[0,1,2,3,4],local_time:'17:45'}));
});
it('exposes versioned ownership actions and distinguishes held and uncertain delivery',async()=>{
    serve();render(<ReportsPanel named capabilities={['calls.read']} admin/>);
    expect(await screen.findByText(/license lapsed/i)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Pause'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/me/reports/fixture',{version:2,paused:true}));
    fireEvent.click(screen.getByRole('button',{name:'Send now'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/me/reports/fixture/send'));
    fireEvent.click(screen.getByRole('button',{name:'Cancel report'}));
    expect(axios.delete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Confirm cancellation'}));
    await waitFor(()=>expect(axios.delete).toHaveBeenCalledWith('/api/chat/me/reports/fixture',{params:{version:2}}));
});
it('offers only approved groups to an admin and warns before saving a Cloud schedule',async()=>{
    serve([link,{id:'cloud',channel:'whatsapp',external_id:'wa',report:{timezone:'UTC',mode:'WHATSAPP-BUSINESS',template_verified:false}}],[]);
    render(<ReportsPanel named capabilities={['calls.read']} admin/>);
    fireEvent.click(await screen.findByRole('button',{name:'Schedule report'}));
    expect(screen.getByRole('option',{name:/-1001/})).toBeVisible();
    fireEvent.change(screen.getByLabelText('Linked account'),{target:{value:'cloud'}});
    expect(screen.getByText(/24 hours/i)).toBeVisible();
    expect(screen.queryByRole('option',{name:/-1001/})).toBeNull();
});
it('keeps the recovery account out of the named operator report flow',()=>{
    render(<ReportsPanel named={false} admin/>);
    expect(axios.get).not.toHaveBeenCalled();
    expect(screen.getByText(/named operator account/i)).toBeVisible();
});
it('keeps uncertain delivery visible and submits a reviewed edit with its version',async()=>{
    serve([link],[{...row,state:'uncertain',reason:'unknown_delivery',paused:true}]);
    render(<ReportsPanel named capabilities={['calls.read']} admin={false}/>);
    expect(await screen.findByText(/may have received this report/i)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Edit'}));
    fireEvent.change(screen.getByLabelText('Local delivery time'),{target:{value:'19:15'}});
    fireEvent.click(screen.getByRole('button',{name:'Save schedule'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/me/reports/fixture',{version:2,paused:true,
        schedule:{link_id:'link-a',group_id:null,weekdays:[0,1,2,3,4],local_time:'19:15'}}));
});
it('creates an after-call subscription with only the event filters and recipient-safe output',async()=>{
    serve([link],[]);render(<ReportsPanel named capabilities={['calls.read']} admin={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Schedule report'}));
    fireEvent.change(screen.getByLabelText('Report type'),{target:{value:'after_call'}});
    expect(screen.queryByLabelText('Local delivery time')).toBeNull();
    expect(screen.getByText(/destination receives counts only/i)).toBeVisible();
    fireEvent.change(screen.getByLabelText('Agent filter'),{target:{value:'frontdesk'}});
    fireEvent.change(screen.getByLabelText('Call outcome'),{target:{value:'transferred'}});
    fireEvent.click(screen.getByRole('button',{name:'Save schedule'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/me/reports',{
        link_id:'link-a',group_id:null,kind:'after_call',agent:'frontdesk',outcome:'transferred'}));
});
it('saves paired alert quiet hours for a config reader in a direct chat',async()=>{
    serve([link],[]);render(<ReportsPanel named admin capabilities={['calls.read','config.read']}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Schedule report'}));
    fireEvent.change(screen.getByLabelText('Report type'),{target:{value:'alert'}});
    expect(screen.queryByLabelText('Approved group')).toBeNull();
    fireEvent.change(screen.getByLabelText('Quiet hours start'),{target:{value:'22:30'}});
    expect(screen.getByRole('button',{name:'Save schedule'})).toBeDisabled();
    fireEvent.change(screen.getByLabelText('Quiet hours end'),{target:{value:'07:00'}});
    fireEvent.click(screen.getByRole('button',{name:'Save schedule'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/me/reports',{
        link_id:'link-a',group_id:null,kind:'alert',quiet_start:'22:30',quiet_end:'07:00'}));
});
it.each(['held','uncertain','scheduled'])('limits manual event retry to held or uncertain and preserves versioned filters (%s)',async state=>{
    serve([link],[{...row,kind:'after_call',agent:'frontdesk',outcome:'failed',state,reason:null}]);
    render(<ReportsPanel named capabilities={['calls.read']} admin/>);
    expect(await screen.findByText(/After-call summary · Telegram/)).toBeVisible();
    expect(screen.queryByRole('button',{name:'Send now'})!==null).toBe(state!=='scheduled');
    fireEvent.click(screen.getByRole('button',{name:'Edit'}));
    expect(screen.getByLabelText('Linked account')).toBeDisabled();
    expect(screen.getByLabelText('Call outcome')).toHaveValue('failed');
    fireEvent.change(screen.getByLabelText('Call outcome'),{target:{value:'all'}});
    fireEvent.click(screen.getByRole('button',{name:'Save schedule'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/me/reports/fixture',{
        version:2,paused:false,schedule:{link_id:'link-a',group_id:null,kind:'after_call',agent:'frontdesk',outcome:'all'}}));
});

it('honors the lesser grant for an approved after-call group and reserves alerts for eligible direct messages',async()=>{
    serve([link],[]);render(<ReportsPanel named admin capabilities={['calls.read','calls.content','config.read']}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Schedule report'}));
    fireEvent.change(screen.getByLabelText('Report type'),{target:{value:'after_call'}});
    expect(screen.queryByText(/destination receives counts only/i)).toBeNull();
    fireEvent.change(screen.getByLabelText('Approved group'),{target:{value:'-1001'}});
    expect(screen.getByText(/destination receives counts only/i)).toBeVisible();
    expect(screen.queryByRole('option',{name:'Needs attention alert'})).toBeNull();
});
it('limits a viewer without configuration access to summaries',async()=>{
    serve([link],[]);render(<ReportsPanel named capabilities={['calls.read']} admin={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Schedule report'}));
    expect(screen.queryByRole('option',{name:'Needs attention alert'})).toBeNull();
});

it('keeps cancellation available after call-read access is removed',async()=>{
    serve();render(<ReportsPanel named admin={false}/>);
    expect(await screen.findByRole('button',{name:'Cancel report'})).toBeEnabled();
    expect(screen.queryByRole('button',{name:'Schedule report'})).toBeNull();
    expect(screen.getByRole('button',{name:'Send now'})).toBeDisabled();
});


it('opens a held Cloud report on demand without queueing a delivery',async()=>{
    const cloudLink={...link,channel:'whatsapp',report:{...link.report,mode:'WHATSAPP-BUSINESS'}};
    const held={...row,channel:'whatsapp',reason:'customer_window_unverified'};
    serve([cloudLink],[held]);
    render(<ReportsPanel named admin={false} capabilities={['calls.read']}/>);
    const open=await screen.findByRole('button',{name:'Open held report'});
    expect(screen.queryByText('5 calls, 2 answered.')).toBeNull();
    vi.mocked(axios.get).mockResolvedValueOnce({data:{text:'5 calls, 2 answered.'}});
    fireEvent.click(open);
    expect(await screen.findByText('5 calls, 2 answered.')).toBeVisible();
    expect(axios.get).toHaveBeenCalledWith('/api/chat/me/reports/fixture/content',expect.anything());
    expect(axios.post).not.toHaveBeenCalled();
});
