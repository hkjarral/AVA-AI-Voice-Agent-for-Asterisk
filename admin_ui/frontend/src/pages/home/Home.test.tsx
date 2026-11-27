// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import Home from './Home';
import { QueryContext, QueryStore } from '../../lib/query';

vi.mock('axios');
const live = vi.hoisted(()=>({snapshot:null as any,loading:false,connected:false,mode:'idle',error:null,isStale:true}));
vi.mock('../../components/dashboard/DashboardHealth',()=>({useDashboardHealth:()=>live}));
const access = vi.hoisted(() => ({ isAdmin: false, capabilities: ['calls.read', 'config.read'], user: null as null | {is_recovery: boolean} }));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => access }));
const ask = vi.hoisted(() => vi.fn());
vi.mock('../../components/assistant/AskAvaDrawer', () => ({ openAskAva: ask }));
const paths = ['/api/alerts?limit=6','/api/home/checklist','/api/home/overview?minutes=5&section=history','/api/v1/health','/api/wizard/status','/api/home/overview?section=agents'];
const overview = {window:{since:'2026-01-01T00:00:00Z',until:'2026-01-02T00:00:00Z',hours:24,timezone:'UTC'},observed_at:'2026-01-02T00:00:00Z',history:{state:'ready',total:0,outcomes:{completed:0,transferred:0,abandoned:0,no_response:0,failed:0,unknown:0},duration:{average_seconds:null,sample_calls:0,denominator:'Recorded durations'},latency:{median_ms:null,sample_calls:0,sample_turns:0,coverage:'pipeline_calls_only',definition:'Processing start to first audio'},recent_calls:[{record_id:'fixture-call',start_time:'2026-01-01T12:00:00Z',duration_seconds:4,outcome:'completed',caller_label:'••••0149',agent_name:'Desk',agent_slug:'desk',agent_join_state:'matched'}]},arrivals:{state:'ready',minutes:5,bucket_seconds:60,buckets:[]},agents:{state:'ready',enabled:1,disabled:0,total:1,issues:0,rows:[]}};
const episode = {
    id: 'fixture',
    kind: 'agent_failing',
    state: 'open',
    subject: 'desk',
    summary: 'Agent calls failing',
    detail: 'Two calls failed.',
    href: '/history',
    last_seen: '2026-01-01T10:00:00Z',
    severity: 'danger',
};
const item = {
    id: 'pbx',
    label: 'Connect Asterisk',
    detail: 'ARI connection',
    state: 'done',
    href: '/wizard',
};
let data: Record<string, unknown>;
function page() {
    return render(
        <QueryContext.Provider value={new QueryStore()}>
            <MemoryRouter>
                <Home />
            </MemoryRouter>
        </QueryContext.Provider>
    );
}
beforeEach(() => {
    vi.resetAllMocks();
    live.snapshot = null; live.isStale = true; live.loading = false;
    access.isAdmin = false;
    access.user = null;
    access.capabilities = ['calls.read', 'config.read'];
    data = { [paths[0]]:{attention:episode,alerts:[episode]}, [paths[1]]:{items:[item,{...item,id:'test_call',label:'Make a test call',state:'unknown'}],dismissed:false}, [paths[2]]:structuredClone(overview), [paths[3]]:{components:[{name:'asterisk',state:'ready'}],state:'ready'},[paths[4]]:{stage:'complete'},[paths[5]]:structuredClone(overview)};
    vi.mocked(axios.get).mockImplementation(async url => {
        if (!(String(url) in data)) throw Error('Unexpected path');
        return { data: data[String(url)] };
    });
});
it('loads only granted Home reads, with real empty states and masked calls; submits to Ask', async () => {
    page();
    expect(await screen.findByText('••••0149')).toBeInTheDocument();
    expect(screen.getByText('Not measured for this agent type')).toBeVisible();
    expect(screen.getByText('Needs attention')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /acknowledge|dismiss/i })).not.toBeInTheDocument();
    expect(
        vi
            .mocked(axios.get)
            .mock.calls.map(([url]) => url)
            .sort()
    ).toEqual([...paths].sort());
    fireEvent.change(screen.getByRole('textbox', { name: /ask ava/i }), {
        target: { value: 'How are calls doing?' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Ask' }));
    expect(ask).toHaveBeenCalledWith({ question: 'How are calls doing?', submit: true });
});
it('dismisses the checklist and acknowledges alerts as administrator, then refreshes', async () => {
    access.isAdmin = true;
    data[paths[1]] = { items: [{ ...item, state: 'todo' }], dismissed: false };
    vi.mocked(axios.post).mockImplementation(async url => {
        if (url === '/api/home/checklist/dismiss') data[paths[1]] = { items: [], dismissed: true };
        if (url === '/api/alerts/fixture/acknowledge')
            data[paths[0]] = { attention: null, alerts: [{ ...episode, state: 'acknowledged' }] };
        return { data: {} };
    });
    page();
    fireEvent.click(await screen.findByRole('button', { name: 'Acknowledge' }));
    await waitFor(() => expect(screen.queryByText('Needs attention')).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole('button', { name: 'Dismiss checklist' }));
    await waitFor(() => expect(screen.queryByText('Getting started')).not.toBeInTheDocument());
});
it('restricts each HTTP request to its capability and hides a complete checklist', async () => {
    access.capabilities = ['config.read'];
    data[paths[1]] = { items: [item], dismissed: false };
    page();
    await screen.findAllByText('Agent calls failing');
    expect(screen.queryByText('Getting started')).not.toBeInTheDocument();
    expect(screen.queryByRole('textbox', { name: /ask ava/i })).not.toBeInTheDocument();
    expect(
        vi
            .mocked(axios.get)
            .mock.calls.map(([url]) => url)
            .sort()
    ).toEqual([...paths].sort());
});

it('reuses a warm Home cache across navigation and cleans up its interval on unmount', async () => {
    const store = new QueryStore();
    const mount = () =>
        render(
            <QueryContext.Provider value={store}>
                <MemoryRouter>
                    <Home />
                </MemoryRouter>
            </QueryContext.Provider>
        );
    const clearTimer = vi.spyOn(window, 'clearInterval');
    const first = mount();
    await screen.findByText('••••0149');
    first.unmount();
    expect(clearTimer).toHaveBeenCalled();
    clearTimer.mockRestore();
    mount();
    expect(screen.getByText('••••0149')).toBeInTheDocument();
    expect(vi.mocked(axios.get).mock.calls).toHaveLength(paths.length + 1);
});

it('uses the shell main landmark for the Home page', async () => {
    render(<main><QueryContext.Provider value={new QueryStore()}><MemoryRouter><Home /></MemoryRouter></QueryContext.Provider></main>);
    await screen.findByText('••••0149');
    expect(screen.getAllByRole('main')).toHaveLength(1);
});

it('keeps the other Home cards usable if one endpoint returns a non-API response', async () => {
    data['/api/home/checklist'] = '<html>Gateway sign-in</html>';
    page();
    expect(await screen.findByRole('button',{name:'Retry'})).toBeInTheDocument();
    expect(await screen.findByText('••••0149')).toBeInTheDocument();
    data['/api/home/checklist'] = {items:[{...item,state:'todo'}],dismissed:false};
    fireEvent.click(screen.getByRole('button',{name:'Retry'}));
    expect(await screen.findByText('Connect Asterisk')).toBeInTheDocument();
    expect(screen.queryByText('Gateway sign-in')).toBeNull();
});

it.each([true, false])('keeps topology available with a rejected health request (admin %s)', async isAdmin => {
    access.isAdmin = isAdmin;
    const probe = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation((url, config) =>
        url === '/api/v1/health' ? Promise.reject(new Error('health unavailable')) : probe(url, config));
    page();
    expect(await screen.findByText('System health could not be refreshed.')).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
    if (isAdmin) {
        vi.mocked(axios.post).mockResolvedValue({data:{success:true}});
        fireEvent.click(screen.getByRole('button',{name:'Reconnect ARI'}));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/restart?force=false&recreate=true'));
        fireEvent.click(screen.getByRole('button',{name:'Fix directories'}));
        await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/directories/fix'));
    } else {
        expect(screen.queryByRole('button',{name:'Reconnect ARI'})).toBeNull();
        expect(screen.queryByRole('button',{name:'Fix directories'})).toBeNull();
    }
});

it.each([true,false])('keeps topology and role-appropriate recovery when a health component is malformed (admin %s)', async isAdmin => {
    access.isAdmin = isAdmin;
    data['/api/v1/health'] = {state:'ready', components:[{name:'asterisk'}]};
    page();
    expect(await screen.findByText('System health could not be refreshed.')).toBeVisible();
    expect(Boolean(screen.queryByRole('button',{name:'Reconnect ARI'}))).toBe(isAdmin);
    expect(Boolean(screen.queryByRole('button',{name:'Fix directories'}))).toBe(isAdmin);
    expect(screen.getByText('••••0149')).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
});

it('times out the stalled health read after ten seconds and restores the status on Retry', async () => {
    vi.useFakeTimers();
    try {
        access.isAdmin = true;
        const get = vi.mocked(axios.get).getMockImplementation()!;
        let attempts = 0;
        vi.mocked(axios.get).mockImplementation((url, options) => {
            if (url === '/api/v1/health' && ++attempts === 1) {
                return new Promise((_resolve,reject) => {
                    // Model axios' timeout option. Zero or omitted leaves the stalled request open.
                    if (options?.timeout) setTimeout(() => reject(new Error('health timeout')), options.timeout);
                });
            }
            return get(url,options);
        });
        page();
        await act(() => vi.advanceTimersByTimeAsync(9_999));
        expect(screen.queryByText('System health could not be refreshed.')).toBeNull();
        expect(screen.getByText('••••0149')).toBeVisible();
        await act(() => vi.advanceTimersByTimeAsync(1));
        expect(screen.getByText('System health could not be refreshed.')).toBeVisible();
        expect(screen.getByRole('button',{name:'Reconnect ARI'})).toBeVisible();
        fireEvent.click(screen.getByRole('button',{name:'Retry'}));
        await act(() => vi.advanceTimersByTimeAsync(0));
        expect(screen.getByRole('region',{name:'Agents'})).toBeVisible();
        expect(screen.queryByText('System health could not be refreshed.')).toBeNull();
        expect(screen.queryByRole('button',{name:'Reconnect ARI'})).toBeNull();
        expect(attempts).toBe(2);
        expect(vi.mocked(axios.get).mock.calls.filter(([url])=>!['/api/v1/health','/api/wizard/status'].includes(String(url))).every(([,opt])=>opt?.timeout===10_000)).toBe(true);
        expect(axios.post).not.toHaveBeenCalled();
    } finally {vi.useRealTimers();}
});

it('lets only an administrator dismiss the optional chat card independently of onboarding', async () => {
    data[paths[1]] = {items:[], dismissed:true, show_chat_card:true};
    const viewer = page();
    expect(await screen.findByRole('region',{name:'Calls'})).toBeInTheDocument();
    expect(screen.queryByRole('link',{name:'Set up AVA Bot'})).toBeNull();
    viewer.unmount();
    access.isAdmin = true;
    vi.mocked(axios.post).mockImplementation(async url => {
        if (url === '/api/home/checklist/dismiss?item=chat')
            data[paths[1]] = {items:[], dismissed:true, show_chat_card:false};
        return {data:{}};
    });
    page();
    expect(await screen.findByRole('link',{name:'Set up AVA Bot'})).toHaveAttribute('href','/ava-bot');
    fireEvent.click(screen.getByRole('button',{name:'Dismiss chat card'}));
    await waitFor(()=>expect(screen.queryByRole('link',{name:'Set up AVA Bot'})).toBeNull());
    expect(axios.post).toHaveBeenCalledWith('/api/home/checklist/dismiss?item=chat');
});

it('keeps the neutral 8.0 card separate from prior Home dismissals and persists its own explicit dismissal', async () => {
    access.isAdmin = true;
    access.user = {is_recovery: false};
    data[paths[1]] = {items: [], dismissed: true, show_chat_card: false, whats_new: {available: true, dismissed: false, pending: {agents: true, asterisk: true, chat: true}}};
    vi.mocked(axios.post).mockImplementation(async url => {
        expect(url).toBe('/api/home/checklist/dismiss?item=whats-new-8.0');
        data[paths[1]] = {items: [], dismissed: true, whats_new: {available: true, dismissed: true}};
        return {data: {dismissed: true}};
    });
    page();
    await screen.findByText("What's new in 8.0");
    expect(screen.getByText('Needs attention').compareDocumentPosition(screen.getByText("What's new in 8.0")) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.queryByText('Getting started')).toBeNull();
    expect(screen.getByRole('link', {name: 'Link your own chat'})).toHaveAttribute('href', '/my-chat');
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', {name: "Hide for all administrators"}));
    await waitFor(() => expect(screen.queryByText("What's new in 8.0")).toBeNull());
    expect(axios.post).toHaveBeenCalledTimes(1);
});

it('keeps failed release dismissal visible and never replaces the existing fresh checklist', async () => {
    access.isAdmin = true;
    data[paths[1]] = {items: [{...item, state: 'todo'}], dismissed: false, whats_new: {available: true, dismissed: false, pending: {agents: true, asterisk: true, chat: true}}};
    vi.mocked(axios.post).mockRejectedValue(new Error('private response'));
    page();
    await screen.findByText("What's new in 8.0");
    fireEvent.click(screen.getByRole('button', {name: "Hide for all administrators"}));
    await screen.findByText('Could not dismiss the 8.0 card. Try again.');
    expect(screen.getByText("What's new in 8.0")).toBeVisible();
    expect(screen.getByText('Getting started')).toBeVisible();
    expect(screen.queryByText('private response')).toBeNull();
});

it('keeps agent review pending until the server confirms acknowledgment and refreshes the checklist', async () => {
    access.isAdmin = true;
    const value = {available: true, dismissed: false, pending: {agents: true, asterisk: false, chat: false}};
    data[paths[1]] = {items: [], dismissed: true, whats_new: value};
    let finish!: () => void;
    vi.mocked(axios.post).mockImplementation(() => new Promise(resolve => {
        finish = () => {
            data[paths[1]] = {items: [], dismissed: true, whats_new: {...value, pending: {...value.pending, agents: false}}};
            resolve({data: {dismissed: true}});
        };
    }));
    page();
    fireEvent.click(await screen.findByRole('button', {name: 'I have reviewed the agent settings'}));
    expect(axios.post).toHaveBeenCalledWith('/api/home/checklist/dismiss?item=agents-reviewed-8.0');
    expect(screen.getByRole('link', {name: 'Review your agents'})).toBeVisible();
    expect(screen.getByRole('button', {name: 'I have reviewed the agent settings'})).toBeDisabled();
    await act(async () => finish());
    await waitFor(() => expect(screen.queryByText("What's new in 8.0")).toBeNull());
});
it('retains the agent review row when acknowledgment fails', async () => {
    access.isAdmin = true;
    data[paths[1]] = {items: [], dismissed: true, whats_new: {available: true, dismissed: false, pending: {agents: true, asterisk: false, chat: false}}};
    vi.mocked(axios.post).mockRejectedValue(new Error('private error'));
    page();
    fireEvent.click(await screen.findByRole('button', {name: 'I have reviewed the agent settings'}));
    await screen.findByText('Could not save the agent review acknowledgment. Try again.');
    expect(screen.getByRole('link', {name: 'Review your agents'})).toBeVisible();
    expect(screen.queryByText('private error')).toBeNull();
});

it.each([[true,false,true],[true,true,false],[false,false,false]])('limits the Phone lines shortcut to the named administrator',async(admin,recovery,visible)=>{
    access.isAdmin=admin;
    access.user = {is_recovery: recovery};
    try {
        page();
        await screen.findByRole('region',{name:'Calls'});
        const link=screen.queryByRole('link',{name:'Phone lines'});
        if (visible) expect(link).toHaveAttribute('href','/ava-bot#phone-lines');
        else expect(link).toBeNull();
        expect(axios.get).not.toHaveBeenCalledWith('/api/chat/phone-lines', expect.anything());
    } finally { access.user = null; }
});

it('shows fresh admin recovery guidance without a mutation or dismissal, then clears after refresh', async () => {
    access.isAdmin = true;
    data['/api/home/engine-recovery'] = { item: {
        state: 'recovery_configuration', message: 'Engine is using a recovered configuration.',
        guidance: 'Fix the recent setting first. Pause new calls and let current calls finish.',
        host_command: 'cd /invented && docker compose up -d --no-deps --no-build --pull never --force-recreate ai_engine',
    }};
    const store = new QueryStore();
    render(<QueryContext.Provider value={store}><MemoryRouter><Home /></MemoryRouter></QueryContext.Provider>);
    expect(await screen.findByText('Engine is using a recovered configuration.')).toBeInTheDocument();
    expect(screen.getByText(/Fix the recent setting first/)).toBeInTheDocument();
    expect(screen.getByText(/cd \/invented/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /restart engine|dismiss recovery|recreate engine/i })).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
    data['/api/home/engine-recovery'] = { item: null };
    act(() => store.invalidate(['home']));
    await waitFor(() => expect(screen.queryByText('Engine is using a recovered configuration.')).not.toBeInTheDocument());
});

it('does not request or reveal the administrator recovery command for a viewer', async () => {
    data['/api/home/engine-recovery'] = { item: { message: 'PRIVATE engine recovery', host_command: 'PRIVATE COMMAND' } };
    page();
    await screen.findByText('••••0149');
    expect(vi.mocked(axios.get).mock.calls.map(([url]) => url)).not.toContain('/api/home/engine-recovery');
    expect(screen.queryByText(/PRIVATE/)).not.toBeInTheDocument();
});

it('shows ambiguous recovery status without any mutation command even if supplied', async () => {
    access.isAdmin = true;
    data['/api/home/engine-recovery'] = { item: {
        state: 'unverified', message: 'Current recovery configuration cannot be verified.',
        guidance: 'Keep calls paused and review the recorded installation with support.',
        host_command: 'NEVER SHOW AMBIGUOUS COMMAND',
    }};
    page();
    expect(await screen.findByText('Current recovery configuration cannot be verified.')).toBeInTheDocument();
    expect(screen.queryByText('NEVER SHOW AMBIGUOUS COMMAND')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Review Docker Services' })).toHaveAttribute('href', '/docker');
    expect(axios.post).not.toHaveBeenCalled();
});


it('puts the protected command beside step two of a semantic numbered recovery list', async () => {
    access.isAdmin = true;
    data['/api/home/engine-recovery'] = { item: {
        state: 'recovery_configuration',
        message: "The engine is running a temporary recovery setup from AVA's last restart attempt.",
        guidance: 'Pause new calls at the PBX and let current calls finish.',
        steps: ['Fix the setting that failed.', 'Run this command on the server to return the engine to your saved configuration:', 'Check that this message is gone.'],
        reason: null, inspection_command: null,
        host_command: 'env -u DOCKER_CONTEXT docker --host unix:///invented.sock compose up --no-deps ai_engine',
    }};
    page();
    const heading = await screen.findByRole('heading', {name: 'Engine recovery needs attention'});
    const card = heading.parentElement!.parentElement!.parentElement!;
    const list = within(card).getByRole('list');
    expect(list.tagName).toBe('OL');
    const steps = within(list).getAllByRole('listitem');
    expect(steps).toHaveLength(3);
    expect(within(steps[1]).getByText(/env -u DOCKER_CONTEXT/)).toBeInTheDocument();
    expect(within(card).getByText(/Pause new calls at the PBX/)).toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
});

it('shows a specific verification reason and only read-only inspection in numbered steps', async () => {
    access.isAdmin = true;
    data['/api/home/engine-recovery'] = { item: {
        state: 'unverified', message: "The engine is running a temporary recovery setup from AVA's last restart attempt.",
        guidance: 'Pause new calls at the PBX and let current calls finish.',
        steps: ['Resolve the verification issue.', 'Run this read-only inspection command:', 'Refresh Home.'],
        reason: 'AVA cannot identify exactly one Admin stack for this installation.',
        inspection_command: 'env -u DOCKER_CONTEXT docker context ls',
        host_command: 'NEVER RECREATE AN AMBIGUOUS ENGINE',
    }};
    page();
    expect(await screen.findByText('AVA cannot identify exactly one Admin stack for this installation.')).toBeInTheDocument();
    const list = screen.getByRole('list', {name: 'Engine recovery steps'});
    expect(within(within(list).getAllByRole('listitem')[1]).getByText('env -u DOCKER_CONTEXT docker context ls')).toBeInTheDocument();
    expect(screen.queryByText('NEVER RECREATE AN AMBIGUOUS ENGINE')).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
});

it('uses shared live health and never fetches a second session sample',async()=>{
    live.snapshot={components:{sessions:{state:'ready',freshness:'fresh',details:{active_calls:3,count_scope:'ordinary_agent_calls'},updated_at:'2026-01-02T00:00:00Z'}}};live.isStale=false;
    const p=page();await screen.findByText('••••0149');expect(within(screen.getByRole('region',{name:'Calls'})).getByText('3')).toBeVisible();
    live.isStale=true;p.rerender(<QueryContext.Provider value={new QueryStore()}><MemoryRouter><Home/></MemoryRouter></QueryContext.Provider>);
    expect(within(screen.getByRole('region',{name:'Calls'})).getByText('Unavailable')).toBeVisible();
    expect(vi.mocked(axios.get).mock.calls.some(([url])=>String(url).includes('/home/activity'))).toBe(false);
});

it('coalesces five visible-tab returns and a timer tick while every endpoint is still in flight', async () => {
    vi.useFakeTimers();
    try {
        vi.mocked(axios.get).mockImplementation(() => new Promise(() => {}));
        page();
        await act(async () => {});
        for (let i = 0; i < 5; i++) {
            await act(async () => document.dispatchEvent(new Event('visibilitychange')));
        }
        await act(() => vi.advanceTimersByTimeAsync(60_000));
        for (const path of paths) {
            expect(vi.mocked(axios.get).mock.calls.filter(([url]) => url === path)).toHaveLength(1);
        }
    } finally {vi.useRealTimers();}
});

it('reuses fresh Home data on visibility return and refreshes stale data only once', async () => {
    vi.useFakeTimers();
    try {
        page();
        await act(() => vi.advanceTimersByTimeAsync(0));
        await act(async () => document.dispatchEvent(new Event('visibilitychange')));
        expect(axios.get).toHaveBeenCalledTimes(paths.length);
        await act(() => vi.advanceTimersByTimeAsync(15_001));
        await act(async () => document.dispatchEvent(new Event('visibilitychange')));
        expect(axios.get).toHaveBeenCalledTimes(paths.length * 2 - 1);
        await act(async () => document.dispatchEvent(new Event('visibilitychange')));
        expect(axios.get).toHaveBeenCalledTimes(paths.length * 2 - 1);
    } finally {vi.useRealTimers();}
});

it('renders independent notices while the Overview aggregate is stalled, then reads only the selected arrival window', async()=>{
    const original=vi.mocked(axios.get).getMockImplementation()!;
    let finish!:(value:{data:unknown})=>void;
    vi.mocked(axios.get).mockImplementation((url,options)=>String(url)==='/api/home/overview?minutes=5&section=history' ? new Promise(resolve=>{finish=resolve;}) : original(url,options));
    page();expect(await screen.findByText('Needs attention')).toBeVisible();
    expect(within(screen.getByRole('region',{name:'Call outcomes'})).getAllByText('Loading…').length).toBeGreaterThan(0);
    await act(async()=>finish({data:overview}));expect(await screen.findByText('••••0149')).toBeVisible();
    data['/api/home/overview?minutes=30&section=history']={...overview,arrivals:{...overview.arrivals,minutes:30}};
    fireEvent.click(screen.getByRole('button',{name:'30m'}));
    await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/home/overview?minutes=30&section=history',{timeout:10_000}));
    expect(screen.getByRole('button',{name:'30m'})).toHaveAttribute('aria-pressed','true');
    expect(vi.mocked(axios.get).mock.calls.some(([url])=>String(url).includes('/home/activity'))).toBe(false);
});
it('shows actionable routing reasons while preserving unrelated historical cards',async()=>{
    data[paths[5]]={...overview,agents:{...overview.agents,issues:1,rows:[{slug:'desk',name:'Desk',enabled:true,issues:[{code:'missing_pipeline',detail:'Pipeline is missing.',href:'/pipelines'},{code:'missing_voice',detail:'Voice is not configured.',href:'/providers'}]}]}};
    page();expect(await screen.findByText('Pipeline is missing.')).toBeVisible();expect(screen.getByText('Voice is not configured.')).toBeVisible();
    const links=within(screen.getByRole('region',{name:'Agent routing attention'})).getAllByRole('link',{name:'Review settings'});expect(links[0]).toHaveAttribute('href','/pipelines');expect(links[1]).toHaveAttribute('href','/providers');expect(screen.getByText('••••0149')).toBeVisible();
});
it('does not call legacy all-session counts ordinary calls',async()=>{
    live.snapshot={components:{sessions:{state:'ready',freshness:'fresh',details:{active_calls:9,count_scope:'all_sessions_legacy'}}}};live.isStale=false;
    page();await screen.findByText('••••0149');expect(within(screen.getByRole('region',{name:'Calls'})).getByText('Unavailable')).toBeVisible();
});

it.each(['history', 'agents', 'arrivals'])('keeps other cards usable when the %s aggregate shape is malformed', async section => {
    data[section === 'agents' ? paths[5] : paths[2]] = {...overview, [section]: {state:'ready'}};
    page();
    if (section === 'history') {
        expect(await screen.findByRole('button', {name:'Retry'})).toBeVisible();
        expect(within(screen.getByRole('region', {name:'Call outcomes'})).getAllByText('Unavailable').length).toBeGreaterThan(0);
        expect(screen.getByText('Recent calls unavailable.')).toBeVisible();
        expect(within(screen.getByRole('region', {name:'Agents'})).getAllByText('1')).toHaveLength(2);
    } else {
        expect(await screen.findByText('••••0149')).toBeVisible();
        if (section === 'agents') expect(within(screen.getByRole('region', {name:'Agents'})).getAllByText('Unavailable').length).toBeGreaterThan(0);
        else expect(screen.getByRole('img', {name:'Call starts unavailable'})).toBeVisible();
    }
    expect(screen.getByText('Needs attention')).toBeVisible();
});

it('shows recent-call loading while the first aggregate is still in flight',async()=>{
 const original=vi.mocked(axios.get).getMockImplementation()!;
 vi.mocked(axios.get).mockImplementation((url,options)=>url===paths[2]?new Promise(()=>{}):original(url,options));
 page();await screen.findByText('Needs attention');expect(screen.getByText('Loading recent calls…')).toBeVisible();expect(screen.queryByText('Recent calls unavailable.')).toBeNull();
});
it('keeps all summary cards and recent calls while a different arrival window loads or fails',async()=>{
 const original=vi.mocked(axios.get).getMockImplementation()!;
 let reject!:(error:Error)=>void;
 vi.mocked(axios.get).mockImplementation((url,options)=>url==='/api/home/overview?minutes=30&section=history'?new Promise((_resolve,no)=>{reject=no;}):original(url,options));
 page();await screen.findByText('••••0149');fireEvent.click(screen.getByRole('button',{name:'30m'}));
 await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/home/overview?minutes=30&section=history',{timeout:10_000}));
 expect(screen.getByText('Not measured for this agent type')).toBeVisible();expect(screen.getByText('••••0149')).toBeVisible();
 expect(within(screen.getByRole('region',{name:'Agents'})).getAllByText('1')).toHaveLength(2);expect(screen.getByText('Loading call starts…')).toBeVisible();
 await act(async()=>reject(new Error('arrival read failed')));
 expect(screen.getByText('Not measured for this agent type')).toBeVisible();expect(screen.getByText('••••0149')).toBeVisible();expect(screen.getByText('Call starts unavailable.')).toBeVisible();
});
it('distinguishes forbidden call history from a failed read without hiding the agent roster',async()=>{
 data[paths[2]]={...overview,history:{...overview.history,state:'forbidden',total:null,outcomes:null,recent_calls:[]},arrivals:{...overview.arrivals,state:'forbidden',buckets:[]}};
 page();expect(await screen.findByText('You do not have access to recent calls.')).toBeVisible();expect(within(screen.getByRole('region',{name:'Call outcomes'})).getAllByText('No access').length).toBeGreaterThan(0);expect(within(screen.getByRole('region',{name:'Agents'})).getAllByText('1')).toHaveLength(2);
});
it('keeps the selected five-minute chart when a late thirty-minute read finishes',async()=>{
 const original=vi.mocked(axios.get).getMockImplementation()!;
 let finish!:(value:{data:unknown})=>void;
 vi.mocked(axios.get).mockImplementation((url,options)=>url==='/api/home/overview?minutes=30&section=history'?new Promise(resolve=>{finish=resolve;}):original(url,options));
 page();await screen.findByText('••••0149');fireEvent.click(screen.getByRole('button',{name:'30m'}));
 await waitFor(()=>expect(axios.get).toHaveBeenCalledWith('/api/home/overview?minutes=30&section=history',{timeout:10_000}));
 fireEvent.click(screen.getByRole('button',{name:'5m'}));
 await act(async()=>finish({data:{...overview,arrivals:{...overview.arrivals,minutes:30,buckets:[{since:'2026-01-01T23:59:00Z',calls:99}]}}}));
 expect(screen.getByRole('button',{name:'5m'})).toHaveAttribute('aria-pressed','true');expect(screen.getByRole('img',{name:/^Call starts per minute:$/})).toBeVisible();expect(screen.queryByRole('img',{name:'Call starts per minute: 99'})).toBeNull();
 expect(screen.getByText('••••0149')).toBeVisible();
});
