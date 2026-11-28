// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, cleanup, fireEvent, render, screen, waitFor, within} from '@testing-library/react';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import {createMemoryRouter, RouterProvider} from 'react-router-dom';
import axios from 'axios';
import {ConfirmDialogProvider} from '../hooks/useConfirmDialog';
import SetupPage from './SetupPage';
import SettingsNavigationGuard from '../components/SettingsNavigationGuard';
const access=vi.hoisted(() => ({isAdmin:true}));
vi.mock('axios');
vi.mock('../auth/AuthContext', () => ({useAuth: () => ({isAdmin: access.isAdmin, capabilities: ['config.read'], user: {username: 'fixture', is_recovery: false}})}));
vi.mock('../components/pbx/CuratedReads', () => ({default: () => <p>Existing curated read controls</p>}));
vi.mock('./System/CallAvaPanel', () => ({default: () => <p>Existing handset controls</p>}));
vi.mock('../components/config/ConnectionSettings', async () => {
    const {useSettingsForm}=await import('../hooks/useSettingsForm');
    const {TextInput}=await import('../components/ui/TextInput');
    return {ConnectionSettings: ({preservesSectionNavigation}:{preservesSectionNavigation?:boolean}) => {
        const form=useSettingsForm({initial:()=> 'original',load:async()=> 'original',save:async()=>{},preservesSectionNavigation});
        return <TextInput aria-label="Existing connection draft" value={form.value} onChange={event=>form.setValue(event.target.value)}/>;
    }};
});
const checks = [
    {id:'ari_login', title:'ARI login accepted', status:'pass', detail:'Login accepted.', source:'ARI HTTP', fix:''},
    {id:'dialplan_loaded', title:'Dialplan loaded', status:'fail', detail:'Route missing.', source:'Asterisk dialplan', fix:'Existing exact fix.'},
    {id:'media_permissions', title:'Shared media directory', status:'fail', detail:'Group missing.', source:'Media mount', fix:'Existing permissions fix.'},
    {id:'rtp_listening', title:'RTP range listening', status:'unknown', detail:'No socket verified.', source:'Engine socket', fix:''},
];
const detection = {detection:{mode:'guided_remote', flavour:'freepbx',config_dir:'/etc/asterisk',reason:'remote_host', guidance:'Existing remote detection guidance.', version:'22.0.0', already_connected:true, missing:[]}};
const checklist = {dismissed:true, items:[], whats_new:{available:true,dismissed:true,pending:{agents:false,asterisk:true,chat:false}}};
beforeEach(() => {
    vi.resetAllMocks(); access.isAdmin=true;
    vi.mocked(axios.get).mockImplementation(async url => ({data: url === '/api/pbx/detect' ? detection : url === '/api/system/connection-check' ? {checks,ports:[]} : url === '/api/wizard/status' ? {configured:true,stage:'existing',resume_required:false} : url === '/api/home/checklist' ? checklist : {live:{modules:{}},manifest:null,mode:'remote'}}));
    vi.mocked(axios.post).mockResolvedValue({data:{}});
});
afterEach(cleanup);
function open(path='/setup') {
    const router=createMemoryRouter([{path:'/setup',element:<ConfirmDialogProvider><SettingsNavigationGuard/><SetupPage/></ConfirmDialogProvider>},{path:'/wizard',element:<p>Standalone wizard</p>}],{initialEntries:[path]});
    render(<RouterProvider router={router}/>);return router;
}
it('shows exact check evidence, attention count and existing controls on Status',async()=>{
    open();
    expect(await screen.findByText('2 need attention')).toBeVisible();
    expect(screen.getByText('Setup completed', {exact:true})).toBeVisible();
    for(const label of ['Connection','Media','Dialplan','Permissions']) expect(screen.getByRole('heading',{name:label})).toBeVisible();
    const report=screen.getByRole('region',{name:'Connection check'});
    const rows=within(report).getAllByRole('listitem');
    expect(rows[0]).toHaveTextContent('Failed');expect(rows[1]).toHaveTextContent('Failed');expect(rows[2]).toHaveTextContent('Not checked from here');
    expect(within(report).getByText('Suggested fix: Existing exact fix.')).toBeVisible();
    expect(within(report).getByText('Asterisk dialplan')).toBeVisible();
    expect(screen.getByText('Existing curated read controls')).toBeVisible();expect(screen.getByText('Existing handset controls')).toBeVisible();
    expect(screen.getByLabelText('Existing connection draft')).toBeVisible();
    expect(screen.getByText('freepbx', {exact:true})).toBeVisible();
    expect(screen.getByText('/etc/asterisk', {exact:true})).toBeVisible();
    expect(screen.getAllByRole('button',{name:'Run checks again'})).toHaveLength(1);
    expect(screen.queryByRole('button',{name:'Run detection again'})).toBeNull();
});
it('runs detection before checks with inline progress and no writes',async()=>{
    open();await screen.findByText('2 need attention');
    let finish!: (value:{data:typeof detection})=>void;
    vi.mocked(axios.get).mockClear();
    vi.mocked(axios.get).mockImplementationOnce(() => new Promise(resolve=>{finish=resolve;})).mockResolvedValueOnce({data:{checks,ports:[]}});
    fireEvent.click(screen.getByRole('button',{name:'Run checks again'}));
    expect(screen.getAllByText('Detecting Asterisk…',{exact:true}).some(node => node.closest('[hidden]') === null)).toBe(true);
    expect(axios.get).toHaveBeenCalledTimes(1);expect(axios.get).toHaveBeenCalledWith('/api/pbx/detect');
    await act(async()=>{finish({data:detection});});
    await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/system/connection-check'));
    expect(axios.post).not.toHaveBeenCalled();
});
it('keeps hidden checklist visible here and preserves the mounted Status draft',async()=>{
    const router=open();await screen.findByText('2 need attention');
    fireEvent.change(screen.getByLabelText('Existing connection draft'),{target:{value:'unsaved draft'}});
    fireEvent.click(screen.getByRole('tab',{name:"What's new in 8.0"}));
    await waitFor(()=>expect(router.state.location.search).toBe('?tab=whats-new'));
    expect(await screen.findByRole('list',{name:'8.0 review checklist'})).toBeVisible();
    expect(screen.getByRole('link',{name:'Review your agents'})).toBeVisible();
    expect(screen.queryByRole('button',{name:'I have reviewed the agent settings'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Hide for all administrators'}));
    fireEvent.click(await screen.findByRole('button',{name:'Hide for everyone'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/home/checklist/dismiss?item=whats-new-8.0'));
    expect(screen.getByRole('list',{name:'8.0 review checklist'})).toBeVisible();
    fireEvent.click(screen.getByRole('tab',{name:'Status'}));
    expect(screen.getByLabelText('Existing connection draft')).toHaveValue('unsaved draft');
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull();
});
it('confirms before opening the existing wizard without writing',async()=>{
    const router=open();await screen.findByText('2 need attention');
    fireEvent.click(screen.getByRole('button',{name:'Run setup wizard again'}));
    expect(await screen.findByRole('alertdialog')).toHaveTextContent('Nothing on the PBX is changed until you confirm each step inside the wizard.');
    fireEvent.click(screen.getByRole('button',{name:'Open setup wizard'}));
    expect(await screen.findByText('Standalone wizard')).toBeVisible();expect(router.state.location.pathname).toBe('/wizard');
    expect(axios.post).not.toHaveBeenCalled();
});

it('preserves read-only access without privileged controls or detection calls', async () => {
    access.isAdmin=false;
    open('/setup?tab=whats-new');
    await screen.findByRole('list', {name:'8.0 review checklist'});
    expect(screen.queryByRole('button',{name:'Hide for all administrators'})).toBeNull();
    expect(screen.queryByRole('button',{name:'Run setup wizard again'})).toBeNull();
    expect(screen.queryByLabelText('Existing connection draft')).toBeNull();
    expect(axios.get).not.toHaveBeenCalledWith('/api/pbx/detect');
    expect(axios.get).not.toHaveBeenCalledWith('/api/wizard/status');
    expect(axios.post).not.toHaveBeenCalled();
});

it('provides the three exact action and attention tooltips',async()=>{
    open();await screen.findByText('2 need attention');
    for(const [name,copy] of [
        ['Run checks again help','Detects Asterisk again, then re-runs every connection, media, dialplan and permission check. Takes about a minute.'],
        ['Run setup wizard help','Opens the guided setup. Nothing on the PBX is changed until you confirm each step inside the wizard.'],
        ['Need attention help','Checks that failed on the last run.'],
    ]) {
        const button=screen.getByRole('button',{name});fireEvent.focus(button);
        expect(await screen.findByRole('tooltip')).toHaveTextContent(copy);fireEvent.blur(button);
    }
});
it('replaces stale attention counts after checks fail to load',async()=>{
    open();await screen.findByText('2 need attention');
    vi.mocked(axios.get).mockResolvedValueOnce({data:detection}).mockRejectedValueOnce(new Error('offline'));
    fireEvent.click(screen.getByRole('button',{name:'Run checks again'}));
    expect(await screen.findByText('Attention count not verified')).toBeVisible();
    expect(screen.queryByText('2 need attention')).toBeNull();
    expect(screen.getByText('Connection checks are unavailable. Run the checks again to retry.')).toBeVisible();
});

it('shows an incomplete setup without inventing a completion date',async()=>{
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/wizard/status'?{configured:false,stage:'not_started',resume_required:false}:url==='/api/pbx/detect'?detection:url==='/api/system/connection-check'?{checks:[],ports:[]}:url==='/api/home/checklist'?checklist:{live:{modules:{}},manifest:null,mode:'remote'}}));
    open();expect(await screen.findByText('Setup not completed',{exact:true})).toBeVisible();
    expect(screen.getByRole('button',{name:'Run setup wizard'})).toBeVisible();
});
