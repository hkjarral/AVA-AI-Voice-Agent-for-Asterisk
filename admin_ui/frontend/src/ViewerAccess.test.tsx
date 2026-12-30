// @vitest-environment jsdom
import { fireEvent, render, screen, within, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { ApplicationRoutes } from './App';
import { ConfirmDialogProvider } from './hooks/useConfirmDialog';

function TestRoutes() {
    return <ConfirmDialogProvider><ApplicationRoutes /></ConfirmDialogProvider>;
}

const viewer = vi.hoisted(() => ({
    user: { username: 'observer', role: 'viewer', is_recovery: false },
    isAdmin: false,
    capabilities: ['calls.read', 'config.read'],
    isAuthenticated: true,
    loading: false,
    logout: vi.fn(),
}));
vi.mock('./auth/AuthContext', () => ({ useAuth: () => viewer, AuthProvider: ({ children }: any) => children }));
vi.mock('axios');
vi.mock('./hooks/useTheme', () => ({ useTheme: () => ({ theme: 'system', cycleTheme: vi.fn() }) }));
beforeEach(() => {
    vi.resetAllMocks();
    viewer.capabilities = ['calls.read','config.read'];
});

const noticeReads = {'/api/notices': {items:[],unread:0}};
const configReads = {
    ...noticeReads,
    '/api/alerts?limit=6': {alerts:[],attention:null},
    '/api/home/checklist': {items:[],dismissed:true},
    '/api/v1/health': {state:'ready',components:[{name:'Fixture engine',state:'ready'}]},
};
const callReads = {
    '/api/v1/calls/stats?window_hours=24': {total:1,completed:1,transferred:0,window_hours:24},
    '/api/calls/latency?hours=24': {stacks:[],window_hours:24},
    '/api/v1/calls?limit=5': {calls:[{call_id:'public-fixture',start_time:null,duration_seconds:4,outcome:'completed',caller_number:'••••0149'}]},
    '/api/home/activity': {active_calls:0,buckets:[]},
};
const agentReads = {
    '/api/home/agents?limit=12': {agents:[],next_after:null},
};
function fixtures(values:Record<string,unknown>) {
    vi.mocked(axios.get).mockImplementation(async path => {
        if (!(path in values)) throw new Error('Unexpected fixture request');
        return {data:values[path]};
    });
}
const reads = () => vi.mocked(axios.get).mock.calls.map(([url]) => url).sort();


it.each(['/yaml', '/agents/new', '/users', '/logs', '/wizard', '/reference/api'])(
    'refuses %s before a page or setup probe loads',
    async path => {
        fixtures(noticeReads);
        render(
            <MemoryRouter initialEntries={[path]}>
                <TestRoutes />
            </MemoryRouter>
        );
        expect(await screen.findByText("You don't have access to this page")).toBeTruthy();
        expect(screen.queryByRole('link', { name: 'Environment' })).toBeNull();
        expect(screen.queryByRole('link', { name: 'Users & Roles' })).toBeNull();
        expect(screen.getByRole('link', { name: 'Call history' })).toBeTruthy();
        // The config.read shell may read notices; the denied page and setup
        // probe must issue no requests of their own.
        expect(reads()).toEqual(Object.keys(noticeReads));
    }
);
it.each([
    {grants:['config.read','calls.read'], resources:{...configReads,...callReads,...agentReads}},
    {grants:['config.read'], resources:configReads},
])('reads only the Home resources allowed by $grants',async({grants,resources})=>{
    viewer.capabilities=grants;
    fixtures(resources);
    render(<MemoryRouter><TestRoutes/></MemoryRouter>);
    expect(await screen.findByRole('heading',{name:'Dashboard'})).toBeTruthy();
    await screen.findByText('Fixture engine · ready');
    if (grants.includes('calls.read')) await screen.findByText('••••0149');
    else expect(screen.queryByText('Recent calls')).toBeNull();
    await waitFor(()=>expect(reads()).toEqual(Object.keys(resources).sort()));
    expect(screen.queryByRole('button',{name:/acknowledge|dismiss checklist/i})).toBeNull();
    expect(axios.post).not.toHaveBeenCalled();
});
it('preserves viewer topology through its dedicated Home link and Back to Home',async()=>{
    fixtures({...configReads,...callReads,...agentReads,'/api/system/live-status':{components:{ai_engine:{state:'ready'}}}});
    render(<MemoryRouter><TestRoutes/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('link',{name:'Live System Topology'}));
    expect(await screen.findByRole('heading',{name:'Live System Topology'})).toBeTruthy();
    await screen.findByText('ai_engine');
    expect(reads()).toEqual([...Object.keys(configReads),...Object.keys(callReads),...Object.keys(agentReads),'/api/system/live-status'].sort());
    fireEvent.click(screen.getByRole('link',{name:'Back to Dashboard'}));
    await screen.findByRole('heading',{name:'Dashboard'});
    expect(axios.post).not.toHaveBeenCalled();
});
it('opens a viewer Ask question from the header and keyboard palette without submitting it',async()=>{
    fixtures({...noticeReads,'/api/assistant/status':{enabled:true}});
    render(<MemoryRouter initialEntries={['/users']}><TestRoutes/></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Ask AVA'}));
    expect(screen.getByRole('dialog',{name:'Ask AVA'})).toBeTruthy();
    fireEvent.click(screen.getByRole('button',{name:'Close'}));
    fireEvent.keyDown(window,{key:'k',ctrlKey:true});
    const palette=within(screen.getByRole('dialog',{name:'Command Palette'}));
    expect(palette.queryByText('Environment')).toBeNull();
    const input=palette.getByRole('textbox',{name:'Search or ask AVA'});
    const question='Which agent answered the most calls last Friday?';
    fireEvent.change(input,{target:{value:question}});
    fireEvent.keyDown(input,{key:'Enter'});
    const drawer=within(await screen.findByRole('dialog',{name:'Ask AVA'}));
    const composer=drawer.getByRole('textbox',{name:'Question'}) as HTMLTextAreaElement;
    expect(composer.value).toBe(question);
    expect(document.activeElement).toBe(composer);
    expect(axios.post).not.toHaveBeenCalled();
});


it('passes current personal-call grants through the canonical My Chat route without configuring a feed', async()=>{
    viewer.capabilities=['calls.read','calls.content'];
    const links=[{id:'own',channel:'telegram',external_id:'synthetic-viewer'}];
    vi.mocked(axios.get).mockImplementation(async(url,options)=>({data:url==='/api/chat/me/links'
        ? (options?.params as {include_readiness?:boolean}|undefined)?.include_readiness ? {links,readiness:{telegram:'ready'}} : links
        : []}));
    render(<MemoryRouter initialEntries={['/my-chat']}><TestRoutes/></MemoryRouter>);
    const guide=await screen.findByRole('region',{name:'Completed-call messages'});
    await waitFor(()=>expect(guide.querySelector('code')?.textContent).toBe('feed'));
    expect(within(guide).getByRole('link',{name:'Call History'}).getAttribute('href')).toBe('/history');
    expect(axios.post).not.toHaveBeenCalled();
    expect(axios.put).not.toHaveBeenCalled();
});
