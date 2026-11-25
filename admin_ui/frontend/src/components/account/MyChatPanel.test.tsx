// @vitest-environment jsdom
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, describe, expect, it, vi } from 'vitest';
import axios from 'axios';
import {MemoryRouter} from 'react-router-dom';
import MyChatPanel from './MyChatPanel';
vi.mock('axios');
afterEach(() => vi.resetAllMocks());

const available = (links: unknown[] = []) => ({data:{links,readiness:{telegram:'ready',slack:'ready',whatsapp:'ready'}}});

describe('My chat', () => {
    it('shows the single-use code only for its channel and clears it when switching channels', async () => {
        vi.mocked(axios.get).mockResolvedValue(available());
        vi.mocked(axios.post).mockResolvedValue({
            data: { code: 'synthetic-once', expires_at: Date.now() / 1000 + 600 },
        });
        render(<MyChatPanel named />);
        await screen.findByText('You have no linked chats.');
        fireEvent.click(screen.getByRole('button', { name: 'Create linking code' }));
        expect(await screen.findByText('synthetic-once')).toBeVisible();
        expect(axios.post).toHaveBeenCalledWith(
            '/api/chat/me/codes',
            { channel: 'telegram' },
            expect.anything()
        );
        fireEvent.change(screen.getByLabelText('Chat app'), { target: { value: 'slack' } });
        expect(screen.queryByText('synthetic-once')).toBeNull();
    });
    it('only removes a selected own link after confirmation and refreshes from Core', async () => {
        vi.mocked(axios.get)
            .mockResolvedValueOnce(available([{ id:'own', channel:'telegram', external_id:'fixture-sender' }]))
            .mockResolvedValue(available());
        vi.mocked(axios.delete).mockResolvedValue({});
        render(<MyChatPanel named />);
        fireEvent.click(await screen.findByRole('button', { name: 'Unlink fixture-sender' }));
        expect(axios.delete).not.toHaveBeenCalled();
        fireEvent.click(screen.getByRole('button', { name: 'Confirm unlink' }));
        expect(await screen.findByText('You have no linked chats.')).toBeVisible();
        await waitFor(() =>
            expect(axios.delete).toHaveBeenCalledWith('/api/chat/me/links/own', expect.anything())
        );
    });
    it('explains the named-account requirement without loading or issuing codes for recovery', () => {
        render(<MyChatPanel named={false} />);
        expect(
            screen.getByText('Sign in with a named operator account to link a chat.')
        ).toBeVisible();
        expect(axios.get).not.toHaveBeenCalled();
        expect(screen.queryByRole('button', { name: 'Create linking code' })).toBeNull();
    });
});
it('shows the shared numbered direct-link check next to the named account controls',async()=>{
    vi.mocked(axios.get).mockResolvedValue(available());
    render(<MyChatPanel named/>);
    const steps=(await screen.findByText('Link your own chat account',{selector:'summary'})).closest('details')!;
    expect(steps.querySelectorAll('ol > li')).toHaveLength(7);
    expect(steps).toHaveTextContent('Your AVA account is linked.');
});

it.each([
    [403, /Telegram.*verified.*AVA Bot.*Overview.*ready.*Create linking code/i],
    [429, /ten minutes/i],
    [503, /storage.*administrator/i],
    [401, /sign in again/i],
    [0, /connection.*Create linking code/i],
])('gives a next step when issuing a code returns %i',async(status,expected)=>{
    vi.mocked(axios.get).mockResolvedValue(available());
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    vi.mocked(axios.post).mockRejectedValue({response:{status,data:{detail:'private-error-canary'}}});
    render(<MyChatPanel named/>);
    await screen.findByText('You have no linked chats.');
    fireEvent.click(screen.getByRole('button',{name:'Create linking code'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(expected);
    expect(screen.getByRole('alert')).not.toHaveTextContent('private-error-canary');
});

it.each([false,true])('walks through the private Telegram link, copy fallback and verified Done, compact=%s',async telegramOnly=>{
    const copy = vi.fn().mockResolvedValue(undefined);
    vi.stubGlobal('navigator',Object.assign(Object.create(navigator),{clipboard:{writeText:copy}}));
    const value='avl_synthetic_code_0123456';
    const expires=Math.floor(Date.now()/1000)+599;
    vi.mocked(axios.get).mockResolvedValueOnce(available()).mockResolvedValue(available([{id:'new',channel:'telegram',external_id:'synthetic-sender'}]));
    vi.mocked(axios.post).mockResolvedValue({data:{code:value,expires_at:expires,start_url:'https://t.me/FixtureBot?start='+value}});
    try {
        render(<MyChatPanel named telegramOnly={telegramOnly}/>);
        await screen.findByText('You have no linked chats.');
        fireEvent.click(screen.getByRole('button',{name:'Create linking code'}));
        const steps=await screen.findByRole('list',{name:'Link Telegram in a direct message'});
        const rows=steps.querySelectorAll(':scope > li');
        expect(rows).toHaveLength(3);
        expect(rows[0]).toContainElement(screen.getByRole('link',{name:'Link in Telegram'}));
        expect(rows[1]).toContainElement(screen.getByText(value));
        expect(rows[1]).toContainElement(screen.getByRole('button',{name:'Copy code'}));
        expect(rows[2]).toContainElement(screen.getByRole('button',{name:'Done'}));
        expect(steps.parentElement?.querySelector('time')).toHaveAttribute('datetime',new Date(expires*1000).toISOString());
        fireEvent.click(screen.getByRole('button',{name:'Copy code'}));
        await waitFor(()=>expect(copy).toHaveBeenCalledWith(value));
        fireEvent.click(screen.getByRole('button',{name:'Done'}));
        expect(await screen.findByText('Telegram · synthetic-sender')).toBeVisible();
        expect(screen.queryByText(value)).toBeNull();
    } finally {
        vi.unstubAllGlobals();
    }
});

it('keeps creation disabled until Core verifies this channel and rechecks without submitting a code', async()=>{
    const snapshot=(state:string)=>({data:{links:[],readiness:{telegram:state,slack:'waiting',whatsapp:'limited'}}});
    vi.mocked(axios.get).mockResolvedValueOnce(snapshot('waiting')).mockResolvedValue(snapshot('ready'));
    render(<MyChatPanel named/>);
    const action=screen.getByRole('button',{name:'Create linking code'});
    expect(action).toBeDisabled();
    expect(await screen.findByText(/Telegram has not verified this connection yet/)).toBeVisible();
    fireEvent.click(screen.getByRole('button',{name:'Check again'}));
    await waitFor(()=>expect(action).toBeEnabled());
    fireEvent.change(screen.getByLabelText('Chat app'),{target:{value:'whatsapp'}});
    expect(action).toBeDisabled();
    expect(screen.getByText(/too many linking codes/i)).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
});

it('polls for a verified connection and explains code expiry without exposing the old code', async()=>{
    vi.useFakeTimers();
    const snapshot=(state:string)=>({data:{links:[],readiness:{telegram:state}}});
    vi.mocked(axios.get).mockResolvedValueOnce(snapshot('not_ready')).mockResolvedValue(snapshot('ready'));
    vi.mocked(axios.post).mockResolvedValue({data:{code:'fixture-expiring',expires_at:(Date.now()+2000)/1000}});
    try {
        await act(async()=>{render(<MyChatPanel named/>);});
        const action=screen.getByRole('button',{name:'Create linking code'});
        expect(action).toBeDisabled();
        expect(screen.getByText(/waiting for Telegram to report that it is ready/)).toBeVisible();
        await act(async()=>{await vi.advanceTimersByTimeAsync(5000);});
        expect(action).toBeEnabled();
        await act(async()=>{fireEvent.click(action);});
        expect(screen.queryByText('fixture-expiring')).toBeNull();
        vi.mocked(axios.post).mockResolvedValue({data:{code:'fixture-current',expires_at:(Date.now()+2000)/1000}});
        await act(async()=>{fireEvent.click(action);});
        expect(screen.getByText('fixture-current')).toBeVisible();
        await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});
        expect(screen.getByText(/This linking code expired/)).toBeVisible();
        expect(screen.queryByText('fixture-current')).toBeNull();
    } finally {
        vi.useRealTimers();
    }
});

it.each([false,true])('automatically closes only the exact confirmed link for this channel and attempt (compact=%s)', async telegramOnly=>{
    vi.useFakeTimers();
    const before = {id:'older-link',channel:'telegram',external_id:'existing-peer'};
    const elsewhere = {id:'issued-id',channel:'slack',external_id:'another-room'};
    const simultaneous = {id:'other-attempt',channel:'telegram',external_id:'another-peer'};
    const target = {id:'issued-id',channel:'telegram',external_id:'new-peer'};
    let rows = [before];
    vi.mocked(axios.get).mockImplementation(async()=>available(rows));
    vi.mocked(axios.post).mockResolvedValue({data:{
        code:'fixture-active',expected_link_id:target.id,expires_at:Date.now()/1000+600,
    }});
    try {
        await act(async()=>{render(<MyChatPanel named telegramOnly={telegramOnly}/>);});
        await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Create linking code'}));});
        expect(screen.getByText('fixture-active')).toBeVisible();
        rows = [before,elsewhere,simultaneous];
        await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});
        expect(screen.getByText('fixture-active')).toBeVisible();
        rows = [before,simultaneous,target];
        await act(async()=>{
            if (telegramOnly) window.dispatchEvent(new Event('focus'));
            else await vi.advanceTimersByTimeAsync(2000);
        });
        expect(screen.queryByText('fixture-active')).toBeNull();
        expect(screen.getByText('Telegram · new-peer')).toBeVisible();
        expect(axios.post).toHaveBeenCalledTimes(1);
    } finally {vi.useRealTimers();}
});

it('drops a pending result when the channel changes even if old data arrives after a new attempt', async()=>{
    vi.useFakeTimers();
    let staleResolve: ((data:ReturnType<typeof available>)=>void)|undefined;
    let delayNextRead = false;
    vi.mocked(axios.get).mockImplementation(async()=>{
        if (!delayNextRead) return available();
        delayNextRead=false;
        return new Promise(resolve=>{staleResolve=resolve;});
    });
    const attempt=(id:string)=>({data:{code:'code-'+id, expected_link_id:id, expires_at:Date.now()/1000+600}});
    vi.mocked(axios.post).mockResolvedValueOnce(attempt('old')).mockResolvedValueOnce(attempt('new'));
    try {
        await act(async()=>{render(<MyChatPanel named/>);});
        delayNextRead=true;
        await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Create linking code'}));});
        expect(staleResolve).toBeDefined();
        await act(async()=>{fireEvent.change(screen.getByLabelText('Chat app'),{target:{value:'slack'}});});
        await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Create linking code'}));});
        await act(async()=>{staleResolve!(available([{id:'old',channel:'telegram',external_id:'obsolete'}]));});
        expect(screen.getByText('code-new')).toBeVisible();
        expect(screen.queryByText(/obsolete/)).toBeNull();
    } finally {vi.useRealTimers();}
});

it('clears the code on lost installation or session authority', async()=>{
    vi.useFakeTimers();
    let state='ready';
    vi.mocked(axios.get).mockImplementation(async()=>({data:{links:[],readiness:{telegram:state}}}));
    vi.mocked(axios.post).mockResolvedValue({data:{code:'fixture-live',expected_link_id:'current',expires_at:Date.now()/1000+600}});
    try {
        await act(async()=>{render(<MyChatPanel named/>);});
        const issue=()=>fireEvent.click(screen.getByRole('button',{name:'Create linking code'}));
        await act(async()=>{issue();});
        state='waiting';
        await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});
        expect(screen.queryByText('fixture-live')).toBeNull();
        state='ready';
        await act(async()=>{fireEvent.click(screen.getByRole('button',{name:'Check again'}));});
        await act(async()=>{issue();});
        expect(screen.getByText('fixture-live')).toBeVisible();
        vi.mocked(axios.get).mockRejectedValue({response:{status:403}});
        vi.mocked(axios.isAxiosError).mockReturnValue(true);
        await act(async()=>{await vi.advanceTimersByTimeAsync(2000);});
        expect(screen.queryByText('fixture-live')).toBeNull();
    } finally {vi.useRealTimers();}
});

function FeedPanel(props:Parameters<typeof MyChatPanel>[0]) {return <MemoryRouter><MyChatPanel {...props}/></MemoryRouter>;}
const feedAccess=['calls.read','calls.content'];
const ownLink={id:'own-link',channel:'telegram',external_id:'synthetic-owner'};
it('explains personal completed-call messages after a verified own link without changing settings', async()=>{
    vi.mocked(axios.get).mockResolvedValue(available([ownLink]));
    render(<FeedPanel named capabilities={feedAccess}/>);
    const guide=await screen.findByRole('region',{name:'Completed-call messages'});
    await waitFor(()=>expect(guide.querySelector('code')).toHaveTextContent('feed'));
    expect(guide).toHaveTextContent('Every call');
    expect(guide).toHaveTextContent(/normal incoming Agent call/);
    expect(guide).toHaveTextContent(/administrator alerts and outgoing phone-line checks are separate/);
    expect(screen.getByRole('link',{name:'Call History'})).toHaveAttribute('href','/history');
    expect(axios.post).not.toHaveBeenCalled();
    expect(axios.put).not.toHaveBeenCalled();
});
it.each([{capabilities:[]},{capabilities:['calls.read']}])('gives a permission next step instead of feed commands with $capabilities', async ({capabilities})=>{
    vi.mocked(axios.get).mockResolvedValue(available([ownLink]));
    render(<FeedPanel named capabilities={capabilities}/>);
    const guide=await screen.findByRole('region',{name:'Completed-call messages'});
    expect(guide).toHaveTextContent(/Ask your AVA administrator/);
    expect(guide.querySelector('code')).toBeNull();
    expect(screen.queryByRole('link',{name:'Call History'})).toBeNull();
});
it('waits for a real link instead of claiming call messages are enabled by setup', async()=>{
    vi.mocked(axios.get).mockResolvedValue(available());
    render(<FeedPanel named capabilities={feedAccess}/>);
    await screen.findByText('You have no linked chats.');
    const guide=screen.getByRole('region',{name:'Completed-call messages'});
    expect(guide).toHaveTextContent(/Link your own account above first/);
    expect(guide.querySelector('code')).toBeNull();
    expect(axios.post).not.toHaveBeenCalled();
});
it('requires current channel readiness and clears commands when access is removed', async()=>{
    vi.mocked(axios.get).mockResolvedValue(available([ownLink]));
    const view=render(<FeedPanel named capabilities={feedAccess}/>);
    await waitFor(()=>expect(screen.getByRole('region',{name:'Completed-call messages'}).querySelector('code')).toHaveTextContent('feed'));
    view.rerender(<FeedPanel named capabilities={['calls.read']}/>);
    expect(screen.getByRole('region',{name:'Completed-call messages'}).querySelector('code')).toBeNull();
    expect(screen.queryByRole('link',{name:'Call History'})).toBeNull();
});
it('does not offer commands while the linked channel is unverified or offline', async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{links:[ownLink],readiness:{telegram:'not_ready'}}});
    render(<FeedPanel named capabilities={feedAccess}/>);
    await screen.findByText('Telegram · synthetic-owner');
    const guide=screen.getByRole('region',{name:'Completed-call messages'});
    expect(guide).toHaveTextContent(/connection is not ready/);
    expect(guide.querySelector('code')).toBeNull();
});
it('keeps recovery and capability-unknown embedded linking panels unchanged', async()=>{
    vi.mocked(axios.get).mockResolvedValue(available());
    const view=render(<FeedPanel named={false} capabilities={feedAccess}/>);
    expect(screen.queryByRole('region',{name:'Completed-call messages'})).toBeNull();
    expect(axios.get).not.toHaveBeenCalled();
    view.rerender(<FeedPanel named/>);
    await screen.findByText('You have no linked chats.');
    expect(screen.queryByRole('region',{name:'Completed-call messages'})).toBeNull();
});
