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
    expect(await screen.findByText('2 checks need attention')).toBeVisible();
    expect(screen.queryByRole('region',{name:'Connection check'})).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Show all checks'}));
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
it.each(['ordinary','yielding'] as const)('runs detection before checks with inline progress and no writes (%s scheduler)',async scheduler=>{
    // A busy runner can yield after the initial check report commits, before the
    // Agent route's passive mount effect issues its independent GET.
    const nativeNow=performance.now.bind(performance);
    let schedulerTick=0;
    const clock=scheduler==='yielding'
        ? vi.spyOn(performance,'now').mockImplementation(()=>nativeNow()+(schedulerTick+=6))
        : null;
    try {
        const initialRead=vi.mocked(axios.get).getMockImplementation()!;
        const requests:string[]=[];
        let detectionReads=0;
        let finish!: (value:{data:typeof detection})=>void;
        vi.mocked(axios.get).mockImplementation((url,options)=>{
            requests.push(String(url));
            if(url==='/api/pbx/detect' && ++detectionReads===2) {
                return new Promise(resolve=>{finish=resolve;});
            }
            // Keep this ordinary read real in the mounted component, with an
            // explicit settled UI state rather than an unrelated invalid payload.
            if(url==='/api/agents')return Promise.resolve({data:[]});
            return initialRead(url,options);
        });
        open();
        await screen.findByText('2 checks need attention');
        await screen.findByText('Activate an Agent to test its route.');
        await act(async()=>{});
        expect(requests).toEqual([
            '/api/pbx/detect','/api/system/connection-check','/api/system/asterisk-status',
            '/api/wizard/status','/api/home/checklist','/api/setup/summary','/api/agents',
        ]);
        const start=requests.length;
        const rerun=screen.getByRole('button',{name:'Run checks again'});
        expect(rerun).toBeEnabled();
        fireEvent.click(rerun);
        expect(screen.getByRole('status')).toHaveTextContent('Detecting Asterisk…');
        expect(requests.slice(start)).toEqual(['/api/pbx/detect']);
        expect(rerun).toBeDisabled();
        await act(async()=>{finish({data:detection});});
        await waitFor(()=>expect(rerun).toBeEnabled());
        const rerunRequests=requests.slice(start);
        expect(rerunRequests.filter(url=>url!=='/api/agents')).toEqual([
            '/api/pbx/detect','/api/system/connection-check',
        ]);
        // The independent route read may run on either side of the checks.
        expect(rerunRequests.filter(url=>url==='/api/agents')).toEqual(['/api/agents']);
        expect(screen.getByText('2 checks need attention')).toBeVisible();
        expect(axios.post).not.toHaveBeenCalled();
        expect(axios.put).not.toHaveBeenCalled();
        expect(axios.patch).not.toHaveBeenCalled();
        expect(axios.delete).not.toHaveBeenCalled();
    } finally {clock?.mockRestore();}
});
it('keeps hidden checklist visible here and preserves the mounted Status draft',async()=>{
    const router=open();await screen.findByText('2 checks need attention');
    fireEvent.click(screen.getByRole('button',{name:'Show all checks'}));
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
    const router=open();await screen.findByText('2 checks need attention');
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

it('shows the header actions without help glyphs',async()=>{
    open();await screen.findByText('2 checks need attention');
    expect(screen.getByRole('button',{name:'Run checks again'})).toHaveAttribute('title','Run detection again · Run checks again');
    for(const name of ['Run checks again help','Run setup wizard help','Need attention help'])expect(screen.queryByRole('button',{name})).toBeNull();
});
it('shows the four summary cards from the setup summary and hides a card without data',async()=>{
    const base=vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async(url,options)=>url==='/api/setup/summary'?{data:{asterisk:{connected:true,version:'22.0.0'},engine:null,providers:{configured:4,enabled:3,failing:1},readiness:{ready:false,failing_checks:2}}}:base(url,options));
    open();await screen.findByText('2 checks need attention');
    const cards=await screen.findByRole('region',{name:'Setup status'});
    expect(within(cards).getByRole('region',{name:'Asterisk'})).toHaveTextContent('ARI connected');
    expect(within(cards).getByRole('region',{name:'Asterisk'})).toHaveTextContent('Version 22.0.0');
    expect(within(cards).queryByRole('region',{name:'Engine'})).toBeNull();
    expect(within(cards).getByRole('region',{name:'Providers'})).toHaveTextContent('4Configured3Enabled1Failing');
    const readiness=within(cards).getByRole('region',{name:'Readiness'});
    expect(readiness).toHaveTextContent('Not ready');
    fireEvent.click(within(readiness).getByRole('button',{name:'Show the 2 failed checks →'}));
    expect(screen.getByRole('region',{name:'Connection check'})).toBeVisible();
});
it('flattens What\'s new into one list',async()=>{
    open('/setup?tab=whats-new');
    const list=await screen.findByRole('list',{name:'8.0 review checklist'});
    expect(within(list).queryAllByRole('list')).toHaveLength(0);
    expect(within(list).getAllByRole('listitem')).toHaveLength(3);
});
it('replaces stale attention counts after checks fail to load',async()=>{
    open();await screen.findByText('2 checks need attention');
    fireEvent.click(screen.getByRole('button',{name:'Show all checks'}));
    vi.mocked(axios.get).mockResolvedValueOnce({data:detection}).mockRejectedValueOnce(new Error('offline'));
    fireEvent.click(screen.getByRole('button',{name:'Run checks again'}));
    expect(await screen.findByText('Attention count not verified')).toBeVisible();
    expect(screen.queryByText('2 checks need attention')).toBeNull();
    expect(screen.getByText('Connection checks are unavailable. Run the checks again to retry.')).toBeVisible();
});

it('shows an incomplete setup without inventing a completion date',async()=>{
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/wizard/status'?{configured:false,stage:'not_started',resume_required:false}:url==='/api/pbx/detect'?detection:url==='/api/system/connection-check'?{checks:[],ports:[]}:url==='/api/home/checklist'?checklist:{live:{modules:{}},manifest:null,mode:'remote'}}));
    open();expect(await screen.findByText('Setup not completed',{exact:true})).toBeVisible();
    expect(screen.getByRole('button',{name:'Run setup wizard'})).toBeVisible();
});
