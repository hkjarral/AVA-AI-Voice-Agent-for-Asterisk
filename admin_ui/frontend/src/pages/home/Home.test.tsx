// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import Home from './Home';
import { QueryContext, QueryStore } from '../../lib/query';

vi.mock('axios');
const access = vi.hoisted(() => ({ isAdmin: false, capabilities: ['calls.read', 'config.read'], user: null as null | {is_recovery: boolean} }));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => access }));
const ask = vi.hoisted(() => vi.fn());
vi.mock('../../components/assistant/AskAvaDrawer', () => ({ openAskAva: ask }));
const paths = [
    '/api/alerts?limit=6',
    '/api/home/checklist',
    '/api/home/agents?limit=12',
    '/api/v1/calls/stats?window_hours=24',
    '/api/calls/latency?hours=24',
    '/api/v1/calls?limit=5',
    '/api/v1/health',
    '/api/home/activity',
];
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
    access.isAdmin = false;
    access.user = null;
    access.capabilities = ['calls.read', 'config.read'];
    data = Object.fromEntries(
        paths.map((url, i) => [
            url,
            [
                { attention: episode, alerts: [episode] },
                {
                    items: [
                        item,
                        { ...item, id: 'test_call', label: 'Make a test call', state: 'unknown' },
                    ],
                    dismissed: false,
                },
                {
                    agents: [{ slug: 'desk', outcomes: [], calls: 0, failed: 0, unknown: 0 }],
                    next_after: null,
                },
                { total: 0, completed: 0, transferred: 0, window_hours: 24 },
                { stacks: [], window_hours: 24 },
                {
                    calls: [
                        {
                            call_id: 'fixture-call',
                            start_time: '2026-01-01T12:00:00Z',
                            outcome: 'completed',
                            caller_number: '••••0149',
                        },
                    ],
                },
                { components: [{ name: 'asterisk', state: 'ready' }], state: 'ready' },
                { active_calls: null, buckets: [] },
            ][i],
        ])
    );
    vi.mocked(axios.get).mockImplementation(async url => {
        if (!(String(url) in data)) throw Error('Unexpected path');
        return { data: data[String(url)] };
    });
});
it('loads only granted Home reads, with real empty states and masked calls; submits to Ask', async () => {
    page();
    expect(await screen.findByText('••••0149')).toBeInTheDocument();
    expect(screen.getAllByText('No samples yet').length).toBeGreaterThan(1);
    expect(screen.getByText('No calls yet')).toBeInTheDocument();
    expect(screen.queryByText('Getting started')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: /live system topology/i })).toHaveAttribute(
        'href',
        '/?view=topology'
    );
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
    ).toEqual([paths[0], paths[1], paths[6]].sort());
});

it('shows the dominant stack’s sampled median with its own sample count and the recorded success rate', async () => {
    data[paths[3]] = { window_hours: 24, total: 5, completed: 3, transferred: 1 };
    data[paths[4]] = {
        window_hours: 24,
        stacks: [
            { stack: 'rare', samples: 1, median_ms: 1500 },
            { stack: 'local', samples: 8, median_ms: 220 },
        ],
    };
    data[paths[7]] = {
        active_calls: 0,
        buckets: [
            { calls: 2, successful: 1 },
            { calls: 3, successful: 3 },
        ],
    };
    page();
    expect(await screen.findByText('0.22 s')).toBeInTheDocument();
    expect(screen.getByText('local · 8 turns · last 24 hours')).toBeInTheDocument();
    expect(screen.getByText('80%')).toBeInTheDocument();
    expect(screen.getByText('Latest session sample')).toBeInTheDocument();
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
    expect(vi.mocked(axios.get).mock.calls).toHaveLength(paths.length);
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
    const heading = screen.getByRole('heading', {name:'Home'});
    const link = screen.getByRole('link', {name:'Live System Topology'});
    expect(heading.parentElement!.parentElement).toContainElement(link);
    expect(link).toHaveAttribute('href','/?view=topology');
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

it('keeps keyboard focus visible on the topology link while health is pending', async () => {
    const get = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation((url, options) =>
        url === '/api/v1/health' ? new Promise(() => {}) : get(url, options));
    page();
    await screen.findByText('••••0149');
    const link = screen.getByRole('link', {name: 'Live System Topology'});
    link.focus();
    expect(link).toHaveFocus();
    expect(link).toHaveAttribute('href', '/?view=topology');
    expect(link).toHaveClass('focus-visible:outline-2', 'focus-visible:outline-offset-2', 'focus-visible:outline-brand-text');
    expect(screen.queryByText('System health could not be refreshed.')).toBeNull();
});

it.each([true,false])('keeps topology and role-appropriate recovery when a health component is malformed (admin %s)', async isAdmin => {
    access.isAdmin = isAdmin;
    data['/api/v1/health'] = {state:'ready', components:[{name:'asterisk'}]};
    page();
    expect(await screen.findByText('System health could not be refreshed.')).toBeVisible();
    expect(screen.getByRole('link',{name:'Live System Topology'})).toHaveAttribute('href','/?view=topology');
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
        expect(screen.getByRole('link',{name:'Live System Topology'})).toBeVisible();
        expect(screen.queryByText('System health could not be refreshed.')).toBeNull();
        expect(screen.getByText('••••0149')).toBeVisible();
        await act(() => vi.advanceTimersByTimeAsync(1));
        expect(screen.getByText('System health could not be refreshed.')).toBeVisible();
        expect(screen.getByRole('button',{name:'Reconnect ARI'})).toBeVisible();
        fireEvent.click(screen.getByRole('button',{name:'Retry'}));
        await act(() => vi.advanceTimersByTimeAsync(0));
        expect(screen.getByText('asterisk · ready')).toBeVisible();
        expect(screen.queryByText('System health could not be refreshed.')).toBeNull();
        expect(screen.queryByRole('button',{name:'Reconnect ARI'})).toBeNull();
        expect(attempts).toBe(2);
        expect(vi.mocked(axios.get).mock.calls.filter(([url])=>url!=='/api/v1/health').every(([,opt])=>opt?.timeout===10_000)).toBe(true);
        expect(axios.post).not.toHaveBeenCalled();
    } finally {vi.useRealTimers();}
});

it('lets only an administrator dismiss the optional chat card independently of onboarding', async () => {
    data[paths[1]] = {items:[], dismissed:true, show_chat_card:true};
    const viewer = page();
    expect(await screen.findByText('Home')).toBeInTheDocument();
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
        await screen.findByRole('heading',{name:'Home'});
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

it('distinguishes loading metrics from failures while independent reads finish', async () => {
    const get = vi.mocked(axios.get).getMockImplementation()!;
    let finish!: (value: unknown) => void;
    vi.mocked(axios.get).mockImplementation((url, options) =>
        url === '/api/calls/latency?hours=24'
            ? new Promise(resolve => { finish = resolve; })
            : get(url, options));
    page();
    expect(within(screen.getByRole('region', {name: 'Call metrics'})).getAllByText('Loading…')).toHaveLength(4);
    await screen.findByText('••••0149');
    const latency = screen.getByText('Median turn latency').closest('div')!;
    expect(within(latency).getByText('Loading…')).toBeVisible();
    expect(within(latency).queryByText('Unavailable')).toBeNull();
    await act(async () => finish({data: {stacks: [], window_hours: 24}}));
    expect(within(latency).getByText('No samples yet')).toBeVisible();
});

it('bounds a stalled metrics request and lets Retry replace unavailable data', async () => {
    vi.useFakeTimers();
    try {
        const get = vi.mocked(axios.get).getMockImplementation()!;
        let attempts = 0;
        vi.mocked(axios.get).mockImplementation((url, options) => {
            if (url === '/api/v1/calls/stats?window_hours=24' && ++attempts === 1) {
                return new Promise((_resolve, reject) => {
                    if (options?.timeout) setTimeout(() => reject(Error('stats timeout')), options.timeout);
                });
            }
            return get(url, options);
        });
        page();
        await act(() => vi.advanceTimersByTimeAsync(9_999));
        const total = screen.getByText('Recorded calls').closest('div')!;
        expect(within(total).getByText('Loading…')).toBeVisible();
        await act(() => vi.advanceTimersByTimeAsync(1));
        expect(within(total).getByText('Unavailable')).toBeVisible();
        fireEvent.click(screen.getByRole('button', {name: 'Retry'}));
        await act(() => vi.advanceTimersByTimeAsync(0));
        expect(within(total).getByText('No samples yet')).toBeVisible();
        expect(attempts).toBe(2);
    } finally {vi.useRealTimers();}
});

it('hides failed live counts but retains 24-hour metrics with a stale warning until retry', async () => {
    vi.useFakeTimers();
    try {
        data['/api/home/activity'] = {active_calls: 2, buckets: []};
        data[paths[3]] = {total: 17, completed: 12, transferred: 2, window_hours: 24};
        const get = vi.mocked(axios.get).getMockImplementation()!;
        let fail = false;
        vi.mocked(axios.get).mockImplementation((url, options) =>
            ['/api/home/activity', paths[3]].includes(String(url)) && fail ? Promise.reject(Error('offline')) : get(url, options));
        page();
        await act(() => vi.advanceTimersByTimeAsync(0));
        const active = screen.getByText('Active calls').closest('div')!;
        expect(within(active).getByText('2')).toBeVisible();
        fail = true;
        await act(() => vi.advanceTimersByTimeAsync(60_000));
        expect(within(active).queryByText('2')).toBeNull();
        expect(within(active).getByText('Unavailable')).toBeVisible();
        const recorded = screen.getByText('Recorded calls').closest('div')!;
        expect(within(recorded).getByText('17')).toBeVisible();
        expect(within(recorded).getByText(/Last received.*refresh failed/i)).toBeVisible();
        expect(within(active).queryByText(/Current/)).toBeNull();
        fail = false;
        fireEvent.click(screen.getByRole('button', {name: 'Retry'}));
        await act(() => vi.advanceTimersByTimeAsync(0));
        expect(within(active).getByText('2')).toBeVisible();
        expect(within(active).queryByText('Unavailable')).toBeNull();
        expect(within(recorded).queryByText(/refresh failed/i)).toBeNull();
    } finally {vi.useRealTimers();}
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
        expect(axios.get).toHaveBeenCalledTimes(paths.length * 2);
        await act(async () => document.dispatchEvent(new Event('visibilitychange')));
        expect(axios.get).toHaveBeenCalledTimes(paths.length * 2);
    } finally {vi.useRealTimers();}
});
