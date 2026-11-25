// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import CuratedReads from './CuratedReads';
vi.mock('axios');
const enabled = {
    installed_display: false,
    applications: false,
    bridge_inventory: false,
    workload: false,
    modules:false,
    media_inventory: false,
    version: false,
    uptime: false,
    channels: false,
    pjsip_module: false,
    queues: false,
    endpoints: false,
    contacts: false,
};
beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(axios.get).mockResolvedValue({ data: { version: 1, enabled } });
});
it('shows disabled groups and viewer cannot change operator settings', async () => {
    render(<CuratedReads canManage={false} />);
    await screen.findByText('System uptime');
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0);
    expect(screen.getByRole('button', { name: 'Read System uptime' })).toBeDisabled();
});
it('saves all group choices with version and performs only fixed read', async () => {
    vi.mocked(axios.put).mockResolvedValue({
        data: { version: 2, enabled: { ...enabled, uptime: true } },
    });
    vi.mocked(axios.post).mockResolvedValue({
        data: {
            coverage: 'known',
            observed_at: 1,
            data: { uptime_seconds: 25, reload_seconds: 5 },
            reason: null,
        },
    });
    render(<CuratedReads canManage />);
    fireEvent.click(await screen.findByRole('checkbox', { name: 'Enable System uptime' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save display groups' }));
    await waitFor(() =>
        expect(axios.put).toHaveBeenCalledWith('/api/pbx/catalog/settings', {
            expected: 1,
            enabled: { ...enabled, uptime: true },
        })
    );
    await waitFor(() =>
        expect(screen.getByRole('button', { name: 'Read System uptime' })).toBeEnabled()
    );
    fireEvent.click(screen.getByRole('button', { name: 'Read System uptime' }));
    await screen.findByText('Asterisk has run for 25 seconds. The last reload was 5 seconds ago.');
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read', {
        command: 'core show uptime',
    });
});
it('keeps unknown factual and hides server error text', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, pjsip_module: true } },
    });
    vi.mocked(axios.post).mockRejectedValue(new Error('private secret'));
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read PJSIP module' }));
    await screen.findByText(/AVA could not read this measurement/);
    expect(screen.queryByText(/private secret/)).not.toBeInTheDocument();
});
it('displays queue row scope and uses the fixed reviewed command', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, queues: true } },
    });
    vi.mocked(axios.post).mockResolvedValue({
        data: {
            coverage: 'known',
            observed_at: 1,
            data: {
                observed_queues: 2,
                queued_callers: 0,
                observed_members: 1,
                inventory_complete: false,
            },
        },
    });
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read Queue display counts' }));
    await screen.findByText(
        'Asterisk listed 2 queues with 0 queued callers and 1 member. These counts cover the displayed queues.'
    );
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read', { command: 'queue show' });
});
it('explains unknown inventory formats without concluding offline or empty', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, contacts: true } },
    });
    vi.mocked(axios.post).mockResolvedValue({
        data: { coverage: 'unknown', observed_at: 1, data: null, reason: 'invalid_evidence' },
    });
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read Contact display counts' }));
    await screen.findByText(
        'AVA could not verify the format of this Asterisk listing. Check it on the PBX. Its current status is unknown.'
    );
});

it('shows version separately default off and renders only the sanitized version',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,version:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{version:'20.20.1'}}});
    render(<CuratedReads canManage={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Read Asterisk version'}));
    expect(await screen.findByText('Asterisk version 20.20.1. Build user and host are not included.')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'core show version'});
});

it('preserves one exact queue operand and clears old counts when selection changes', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,queues:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{observed_queues:1,queued_callers:1,observed_members:0,inventory_complete:false}}});
    render(<CuratedReads canManage={false}/>);
    const input = await screen.findByRole('textbox',{name:'One exact queue (optional)'});
    fireEvent.change(input,{target:{value:'Sales_Test'}});
    fireEvent.click(screen.getByRole('button',{name:'Read Queue display counts'}));
    await screen.findByText('Asterisk listed 1 queues with 1 queued callers and 0 members. These counts cover the displayed queues.');
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'queue show Sales_Test'});
    fireEvent.change(input,{target:{value:'Other'}});
    expect(screen.queryByText(/Asterisk listed 1 queues/)).not.toBeInTheDocument();
    fireEvent.change(input,{target:{value:'Sales_Test; core stop now'}});
    expect(screen.getByRole('button',{name:'Read Queue display counts'})).toBeDisabled();
    expect(axios.post).toHaveBeenCalledTimes(1);
});

it('groups media forms under one audited opt-in and submits only its selected closed form', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,media_inventory:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{observed_codecs:2,audio_codecs:0,video_codecs:2,image_codecs:0,text_codecs:0,inventory_complete:false}}});
    render(<CuratedReads canManage={false}/>);
    fireEvent.change(await screen.findByRole('combobox',{name:'Media display'}),{target:{value:'core show codecs video'}});
    fireEvent.click(screen.getByRole('button',{name:'Read Media inventory'}));
    expect(await screen.findByText(/2 codec rows.*not verify configured codecs/)).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'core show codecs video'});
    expect(screen.queryAllByRole('checkbox')).toHaveLength(0);
});

it('keeps PJPROJECT version under the existing version switch', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,version:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{pjproject_version:'2.17'}}});
    render(<CuratedReads canManage={false}/>);
    fireEvent.change(await screen.findByRole('combobox',{name:'Version display'}),{target:{value:'pjsip show version'}});
    fireEvent.click(screen.getByRole('button',{name:'Read Asterisk version'}));
    expect(await screen.findByText('PJPROJECT version 2.17. This does not establish provider readiness.')).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'pjsip show version'});
});

it('requests schema2 and never labels NonQual registered or offline', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, contacts: true } },
    });
    vi.mocked(axios.post).mockResolvedValue({
        data: {
            coverage: 'known',
            observed_at: 1,
            data: {
                schema_version: 2,
                observed_contacts: 1,
                available_contacts: 0,
                nonqualified_contacts: 1,
                inventory_complete: true,
            },
        },
    });
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read Contact display counts' }));
    expect(
        await screen.findByText(
            'Asterisk listed 1 contacts: 0 marked Avail, 1 marked NonQual and 0 marked Unavail. NonQual reachability is unknown.'
        )
    ).toBeVisible();
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read', {
        command: 'pjsip show contacts',
        listing_schema: 2,
    });
});
it('falls back to the unchanged old API payload only on schema rejection', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, endpoints: true } },
    });
    vi.mocked(axios.post)
        .mockRejectedValueOnce({ response: { status: 422 } })
        .mockResolvedValueOnce({
            data: {
                coverage: 'known',
                observed_at: 1,
                data: {
                    observed_endpoints: 2,
                    unavailable_endpoints: 2,
                    active_channels: 0,
                    inventory_complete: false,
                },
            },
        });
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read Endpoint display counts' }));
    expect(
        await screen.findByText(
            'Asterisk listed 2 endpoints marked Unavailable with 0 active channels. These counts cover the displayed endpoints.'
        )
    ).toBeVisible();
    expect(vi.mocked(axios.post).mock.calls.map(call => call[1])).toEqual([
        { command: 'pjsip show endpoints', listing_schema: 2 },
        { command: 'pjsip show endpoints' },
    ]);
});
it('does not retry schema1 after a permission refusal', async () => {
    vi.mocked(axios.get).mockResolvedValue({
        data: { version: 1, enabled: { ...enabled, contacts: true } },
    });
    vi.mocked(axios.post).mockRejectedValue({ response: { status: 403 } });
    render(<CuratedReads canManage={false} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Read Contact display counts' }));
    await screen.findByText(
        'AVA could not read this measurement. Check your access and the Asterisk connection, then try again.'
    );
    expect(axios.post).toHaveBeenCalledTimes(1);
});
it('reports the Unavail qualifier count without claiming carrier health', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,contacts:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{schema_version:2,observed_contacts:1,available_contacts:0,nonqualified_contacts:0,unavailable_contacts:1,inventory_complete:true}}});
    render(<CuratedReads canManage={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Read Contact display counts'}));
    expect(await screen.findByText('Asterisk listed 1 contacts: 0 marked Avail, 0 marked NonQual and 1 marked Unavail. NonQual reachability is unknown.')).toBeVisible();
});

it('groups optional exact-module checks with aggregate inventory and refuses extra operands', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,modules:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{state:'not_running',use_count:2}}});
    render(<CuratedReads canManage={false}/>);
    const operand=await screen.findByRole('textbox',{name:'One exact module file (optional)'});
    fireEvent.change(operand,{target:{value:'app_queue.so extra'}});
    expect(screen.getByRole('button',{name:'Read Module inventory'})).toBeDisabled();
    fireEvent.change(operand,{target:{value:'app_queue.so'}});
    fireEvent.click(screen.getByRole('button',{name:'Read Module inventory'}));
    await screen.findByText('The exact requested module is not running. Its use count is 2. This is not a phone-line health check.');
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'module show like app_queue.so'});
    expect(screen.queryByText(/Synthetic queue description/)).not.toBeInTheDocument();
});

it('distinguishes current workload, historical depth and Asterisk alert observations', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,workload:true}}});
    vi.mocked(axios.post).mockResolvedValueOnce({data:{coverage:'known',observed_at:1,data:{reported_taskprocessors:1,queued_tasks:2,nonempty_queues:1,largest_current_queue:2,historical_max_depth:9,processed_tasks:12}}})
        .mockResolvedValueOnce({data:{coverage:'known',observed_at:2,data:{reported_alerted_subsystems:0}}});
    render(<CuratedReads canManage={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Read PBX workload'}));
    expect(await screen.findByText(/2 queued tasks across 1 nonempty queues.*historical maximum depth is 9/)).toBeVisible();
    expect(screen.getByText(/does not measure CPU use or call health/)).toBeVisible();
    expect(axios.post).toHaveBeenLastCalledWith('/api/pbx/catalog/read',{command:'core show taskprocessors'});
    fireEvent.change(screen.getByRole('combobox',{name:'Workload display'}),{target:{value:'core show taskprocessor alerted subsystems'}});
    expect(screen.queryByText(/historical maximum depth is 9/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button',{name:'Read PBX workload'}));
    expect(await screen.findByText(/reported 0 alerted taskprocessor subsystems/)).toBeVisible();
    expect(axios.post).toHaveBeenLastCalledWith('/api/pbx/catalog/read',{command:'core show taskprocessor alerted subsystems'});
});
it('explicit active endpoint view requests schema3 and labels counts without caller details', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,endpoints:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{schema_version:3,observed_endpoints:2,unavailable_endpoints:0,not_in_use_endpoints:1,in_use_endpoints:1,active_channels:1,available_contacts:0,nonqualified_contacts:2,unavailable_contacts:0}}});
    render(<CuratedReads canManage />);
    fireEvent.change(await screen.findByLabelText('Endpoint display'),{target:{value:'3'}});
    expect(screen.getByRole('option', {name:'Include active endpoints'})).toBeVisible();
    expect(screen.getByLabelText('Endpoint display')).toHaveAccessibleDescription(/Active endpoint counts require call read permission/);
    expect(screen.getByText(/Active endpoint counts require call read permission/)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Read Endpoint display counts'}));
    await screen.findByText(/1 marked In use across 1 active endpoint channels/);
    expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'pjsip show endpoints',listing_schema:3});
});
it('active view falls back only on schema rejection, never on permission refusal', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,endpoints:true}}});
    vi.mocked(axios.post).mockRejectedValueOnce({response:{status:422}}).mockResolvedValueOnce({data:{coverage:'unknown',observed_at:1,data:null,reason:'invalid_evidence'}});
    render(<CuratedReads canManage={false} />);
    fireEvent.change(await screen.findByLabelText('Endpoint display'),{target:{value:'3'}});
    fireEvent.click(screen.getByRole('button',{name:'Read Endpoint display counts'}));
    await screen.findByText(/could not verify the format/);
    expect(axios.post).toHaveBeenNthCalledWith(2,'/api/pbx/catalog/read',{command:'pjsip show endpoints',listing_schema:2});
    vi.mocked(axios.post).mockClear().mockRejectedValue({response:{status:403}});
    fireEvent.click(screen.getByRole('button',{name:'Read Endpoint display counts'}));
    await screen.findByText(/could not read this measurement/);
    expect(axios.post).toHaveBeenCalledTimes(1);
});

it('uses only exact application registration through the separate group', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,applications:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,data:{state:'registered'},reason:null}});
    render(<CuratedReads canManage />);
    const input=await screen.findByLabelText('One exact application name (optional)');
    const read=screen.getByRole('button',{name:'Read Dialplan application registration'});
    fireEvent.change(input,{target:{value:'../Stasis'}});expect(read).toBeDisabled();
    fireEvent.change(input,{target:{value:'Stasis'}});fireEvent.click(read);
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/pbx/catalog/read',{command:'core show application Stasis'}));
    expect(await screen.findByText(/exact requested dialplan application is registered/)).toBeInTheDocument();
});

it('shows partial bridge membership counts and separate technology inventory', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,bridge_inventory:true}}});
    vi.mocked(axios.post).mockResolvedValueOnce({data:{coverage:'known',observed_at:1,data:{observed_bridges:1,observed_bridge_member_channels:1,inventory_complete:false}}})
        .mockResolvedValueOnce({data:{coverage:'known',observed_at:2,data:{observed_bridge_technologies:4,observed_suspended_technologies:0,inventory_complete:false}}});
    render(<CuratedReads canManage={false}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Read Bridge observations'}));
    expect(await screen.findByText(/1 bridge row with 1 bridge-member channel.*not distinct calls/)).toBeVisible();
    expect(screen.getByText(/Active bridge counts require call read permission/)).toBeVisible();
    expect(axios.post).toHaveBeenLastCalledWith('/api/pbx/catalog/read',{command:'bridge show all'});
    fireEvent.change(screen.getByLabelText('Bridge display'),{target:{value:'bridge technology show'}});
    expect(screen.queryByText(/1 bridge row with/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button',{name:'Read Bridge observations'}));
    expect(await screen.findByText(/4 bridge technology rows.*no native total/)).toBeVisible();
    expect(axios.post).toHaveBeenLastCalledWith('/api/pbx/catalog/read',{command:'bridge technology show'});
});


it('saves the independent default-off bridge choice without widening other groups', async () => {
    vi.mocked(axios.put).mockResolvedValue({data:{version:2,enabled:{...enabled,bridge_inventory:true}}});
    render(<CuratedReads canManage />);
    fireEvent.click(await screen.findByRole('checkbox',{name:'Enable Bridge observations'}));
    expect(screen.getByRole('button',{name:'Read Bridge observations'})).toBeDisabled();
    fireEvent.click(screen.getByRole('button',{name:'Save display groups'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/pbx/catalog/settings',{expected:1,enabled:{...enabled,bridge_inventory:true}}));
    await waitFor(()=>expect(screen.getByRole('button',{name:'Read Bridge observations'})).toBeEnabled());
});

it('shows sanitized evidence once and requests raw detail only on opt in', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,installed_display:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,
        data:{measurement:'functions',value:23,detail:'23 custom functions installed.',output:'23 custom functions installed.',sanitized:true,truncated:false}}});
    render(<CuratedReads canManage />);
    const run = await screen.findByRole('button',{name:'Read Other Asterisk displays'});
    fireEvent.click(run);
    await screen.findByText('Asterisk reported 23 installed dialplan functions.');
    expect(axios.post).toHaveBeenLastCalledWith('/api/pbx/catalog/read',{command:'core show functions'});
    expect(screen.getAllByText('23 custom functions installed.')).toHaveLength(1);
    fireEvent.click(screen.getByLabelText('Include the sanitized technical output'));
    fireEvent.click(run);
    await screen.findByText('23 custom functions installed.');
    expect(axios.post).toHaveBeenLastCalledWith('/api/pbx/catalog/read',{command:'core show functions',raw:true});
});


it('keeps unfamiliar sanitized operational rows visible and labels a partial listing', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{version:1,enabled:{...enabled,installed_display:true}}});
    vi.mocked(axios.post).mockResolvedValue({data:{coverage:'known',observed_at:1,
        data:{measurement:'output_lines',value:2,detail:null,output:'Fixture state: waiting\n<script>fixture</script>',sanitized:true,truncated:true}}});
    render(<CuratedReads canManage />);
    fireEvent.click(await screen.findByRole('button',{name:'Read Other Asterisk displays'}));
    await screen.findByText(/This is a partial listing/);
    expect(screen.getByText(/Fixture state: waiting/).tagName).toBe('PRE');
    expect(document.querySelector('script')).toBeNull();
});
