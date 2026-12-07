// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axios from 'axios';
import {MemoryRouter} from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';
import AvaBotPage from '../../pages/AvaBotPage';

vi.mock('axios');
afterEach(() => { cleanup(); vi.resetAllMocks(); window.history.replaceState(null, '', '/'); });
const url = '/api/chat/actions';
const snapshot = {
    master: {enabled:true,version:1},
    actions: [
        {name:'proposal.apply',title:'Apply proposal',risk:'This changes your live settings.',
            approve_capability:'config.approve',enabled:true,version:4,editable:true,used_today:3,daily_ceiling:5},
        {name:'proposal.undo',title:'Undo proposal',risk:'This restores earlier settings.',
            approve_capability:'config.approve',enabled:true,version:1,editable:false,used_today:1,daily_ceiling:null},
    ],
};
const backups = {default:null,overrides:{},version:1,engines:['backup'],agents:['desk'],switch_revisions:[]};
const calling = {settings:{id:1,timezone:'UTC',window_start:'09:00',window_end:'17:00',daily_cap:5,ring_timeout_seconds:25,connected_cap_seconds:180,version:1,outbound_agent_slug:null},
    suppressed:[],accounts:[{id:'one',name:'Operator',daily_cap:3}]};
/** Every chat action the current Admin build registers, in API order, with the `family` field the newer build adds. */
const action = (name:string,title:string,family:string|null,extra={}) => ({name,title,family,risk:'Risk of '+title+'. Second sentence stays in the tooltip.',approve_capability:'config.approve',
    enabled:false,version:1,editable:true,used_today:0,daily_ceiling:5,...extra});
const full = {master:{enabled:true,version:1},actions:[
    action('service.restart','Restart an AVA service','service'),
    action('pbx.reload_dialplan','Reload the dialplan','pbx'),
    action('pbx.reload_pjsip','Reload SIP phone connections','pbx'),
    action('pbx.channel_hangup','Hang up one named PBX channel','pbx_member'),
    action('call.place','Place an outbound call','call',{approve_capability:'outbound.call'}),
    action('engine.switch','Switch to configured backup engine','engine'),
    action('engine.switch_back','Switch back an engine change','engine'),
    action('agent.set_enabled','Enable or disable an agent','agent'),
    action('pbx.qualify_endpoint','Ask one phone or device to respond','pbx'),
    action('proposal.apply','Apply a proposed change','proposal',{enabled:true,used_today:2}),
    action('proposal.undo','Undo your own applied change','proposal',{editable:false,enabled:true,daily_ceiling:null}),
]};
function setup(actions: unknown = snapshot, capabilities: string[] = []) {
    vi.mocked(axios.get).mockImplementation(async path => ({data: path === '/api/pbx/catalog/settings' ? {version:1,enabled:{uptime:false,channels:false,pjsip_module:false}} : path === url ? actions
        : path === '/api/chat/actions/backups' ? backups : path === '/api/chat/calling' ? calling
        : path === '/api/frogman/settings' ? {version:1,enabled:false,origin:'',token_set:false}
        : path.endsWith('approval-settings') ? {enabled:true,version:4} : {generation:1,core_version:'test',channel_state:'disabled'}}));
    render(<MemoryRouter initialEntries={[window.location.pathname+window.location.search+window.location.hash]}><ConfirmDialogProvider><AvaBotPage named capabilities={capabilities}/></ConfirmDialogProvider></MemoryRouter>);
}
const rows = () => Array.from(document.querySelectorAll('[data-tool-row]')).map(row => row.getAttribute('data-tool-row'));
const tip = async (name: string) => { fireEvent.focus(screen.getByRole('button', {name})); return (await screen.findByRole('tooltip')).textContent; };

it('opens Tools → Actions from #operations with the master switch first and each API row as a switch', async () => {
    window.history.replaceState(null,'','/ava-bot#operations');
    setup();
    expect(screen.getByRole('tab',{name:'Tools'})).toHaveAttribute('aria-selected','true');
    expect(screen.getByRole('radio',{name:'Actions'})).toHaveAttribute('aria-checked','true');
    const master = await screen.findByRole('switch',{name:'All chat actions'});
    expect(rows().slice(0,3)).toEqual(['All chat actions','Apply proposal','Undo proposal']);
    expect(screen.getByText('On · 3 of 5 used today (UTC)')).toBeVisible();
    expect(screen.getByText('On · 1 used today (UTC)')).toBeVisible();
    expect(screen.getByRole('switch',{name:'Undo proposal'})).toBeDisabled();
    expect(await tip('About Apply proposal')).toMatch(/This changes your live settings\..*issued Undo.*Needs: config approve/);
    fireEvent.blur(screen.getByRole('button',{name:'About Apply proposal'}));
    expect(await tip('About All chat actions')).toMatch(/including Undo.*web Change History/i);
    vi.mocked(axios.put).mockResolvedValue({data:{...snapshot,master:{enabled:false,version:2}}});
    fireEvent.click(master);
    await waitFor(()=>expect(screen.getByRole('switch',{name:'All chat actions'})).not.toBeChecked());
    expect(screen.getByText('Suspended')).toBeVisible();
    expect(screen.getByText('On · Suspended by All chat actions · 3 of 5 used today (UTC)')).toBeVisible();
    expect(axios.put).toHaveBeenCalledWith(url+'/master',{enabled:false,expected:1});
});
it('sends the action version and requires a refresh after an unconfirmed write', async () => {
    setup();
    fireEvent.click(screen.getByRole('tab',{name:'Tools'}));
    vi.mocked(axios.put).mockRejectedValue(new Error('conflict'));
    fireEvent.click(await screen.findByRole('switch',{name:'Apply proposal'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(/refresh/i);
    expect(screen.queryByRole('switch',{name:'All chat actions'})).not.toBeInTheDocument();
    expect(axios.put).toHaveBeenCalledWith(url+'/settings/proposal.apply',{enabled:false,expected:4});
    fireEvent.click(screen.getByRole('button',{name:'Refresh actions'}));
    expect(await screen.findByRole('switch',{name:'Apply proposal'})).toBeVisible();
});

it('states what AVA reads and keeps PBX configuration out of chat', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup();
    expect(await screen.findByText('AVA reads call history, live calls and trunk status through this server. Each switch below allows a change; every change still needs your approval in chat. Who may ask is set per person under People.')).toBeVisible();
    expect(await tip('About chat actions')).toMatch(/cannot create extensions, ring groups or trunks.*configuration files on plain Asterisk/);
    expect(screen.queryByRole('button', {name: /create (extension|ring group|trunk)/i})).not.toBeInTheDocument();
    expect(axios.put).not.toHaveBeenCalled();
});

it('renders every API action as a row, grouped by family, with settings on the right rows', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup(full, ['config.read']);
    await screen.findByRole('switch', {name: 'Restart an AVA service'});
    // Fixed family order (proposal, service, engine, agent, call, pbx, pbx_member), API order within a family.
    expect(rows()).toEqual(['All chat actions', 'Apply a proposed change', 'Undo your own applied change', 'Restart an AVA service',
        'Switch to configured backup engine', 'Switch back an engine change', 'Enable or disable an agent', 'Place an outbound call',
        'Reload the dialplan', 'Reload SIP phone connections', 'Ask one phone or device to respond', 'Hang up one named PBX channel',
        'Check trunks and the PBX', 'Full FreePBX control']);
    for (const title of ['Apply proposed changes', 'Switch engines', 'Check trunks and the PBX']) expect(screen.getByRole('button', {name: 'Configure ' + title})).toHaveAttribute('aria-expanded', 'false');
    for (const title of ['Make calls', 'Full FreePBX control']) expect(screen.getByRole('button', {name: 'Configure ' + title})).toHaveAttribute('aria-haspopup', 'dialog');
    expect(await tip('About Place an outbound call')).toMatch(/Risk of Place an outbound call\..*Needs: outbound call/);
    expect(await screen.findByText('Not connected')).toBeVisible();
});

it('falls back to name prefixes when the API sends no family and stays usable without a description', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup({...full, actions: full.actions.map(({family: _family, ...row}) => row)});
    await screen.findByRole('switch', {name: 'Restart an AVA service'});
    // Without `family`, rows group by name prefix, so the pbx and pbx_member rows share "pbx" (API order within it).
    expect(rows()).toEqual(['All chat actions', 'Apply a proposed change', 'Undo your own applied change', 'Restart an AVA service',
        'Switch to configured backup engine', 'Switch back an engine change', 'Enable or disable an agent', 'Place an outbound call',
        'Reload the dialplan', 'Reload SIP phone connections', 'Hang up one named PBX channel', 'Ask one phone or device to respond',
        'Check trunks and the PBX']);
    expect(screen.getByRole('button', {name: 'Configure Switch engines'})).toBeVisible();
    expect(document.querySelector('[data-tool-row="Restart an AVA service"]')).toHaveTextContent('Risk of Restart an AVA service.');
});

it('opens one inline section at a time, collapsed on every visit', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup(full);
    fireEvent.click(await screen.findByRole('button', {name: 'Configure Switch engines'}));
    expect(await screen.findByLabelText('Default backup engine')).toBeVisible();
    fireEvent.click(screen.getByRole('button', {name: 'Configure Check trunks and the PBX'}));
    expect(await screen.findByRole('checkbox', {name: 'Enable System uptime'})).toBeVisible();
    expect(screen.queryByLabelText('Default backup engine')).toBeNull();
    expect(screen.getByRole('button', {name: 'Hide Check trunks and the PBX'})).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(screen.getByRole('tab', {name: 'Overview'}));
    await waitFor(() => expect(screen.getByRole('tab', {name: 'Overview'})).toHaveAttribute('aria-selected', 'true'));
    fireEvent.click(screen.getByRole('tab', {name: 'Tools'}));
    expect(await screen.findByRole('button', {name: 'Configure Check trunks and the PBX'})).toHaveAttribute('aria-expanded', 'false');
    expect(screen.queryByRole('checkbox', {name: 'Enable System uptime'})).toBeNull();
});

it('shows the approval controls and undo state inline on the Apply row', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup(full);
    fireEvent.click(await screen.findByRole('button', {name: 'Configure Apply proposed changes'}));
    expect(await screen.findByRole('button', {name: 'Turn off chat approval'})).toBeVisible();
    expect(screen.getByRole('heading', {name: 'Chat approval'})).toBeVisible();
});

it('opens Make calls in a drawer that repeats the switch, closes on Escape and returns focus to the row', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup(full);
    const configure = await screen.findByRole('button', {name: 'Configure Make calls'});
    configure.focus();
    fireEvent.click(configure);
    const drawer = await screen.findByRole('dialog', {name: 'Make calls'});
    expect(within(drawer).getByRole('switch', {name: 'Place an outbound call'})).not.toBeChecked();
    for (const name of ['When and how', 'Who may ask', 'Do-not-call list']) expect(await within(drawer).findByRole('heading', {name})).toBeVisible();
    expect(within(drawer).getAllByRole('button', {name: 'Close'})).toHaveLength(2);
    fireEvent.keyDown(document, {key: 'Escape'});
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(configure).toHaveFocus();
});

it('shows the first sentence of the risk as the row line and keeps the full risk and capability in the tooltip', async () => {
    window.history.replaceState(null, '', '/ava-bot#operations');
    setup(full);
    await screen.findByRole('switch', {name: 'Restart an AVA service'});
    const row = document.querySelector('[data-tool-row="Restart an AVA service"]') as HTMLElement;
    expect(within(row).getByText('Risk of Restart an AVA service.')).toBeVisible();
    expect(row).not.toHaveTextContent('Second sentence');
    expect(await tip('About Restart an AVA service')).toMatch(/Risk of Restart an AVA service\. Second sentence stays in the tooltip\..*Needs: config approve/);
});
