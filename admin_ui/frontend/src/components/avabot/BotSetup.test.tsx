// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import BotSetup from './BotSetup';
import { canVisitPage } from '../../auth/pageAccess';

vi.mock('axios');
vi.mock('../../auth/AuthContext', () => ({useAuth: () => ({user:{is_recovery:false}})}));
vi.mock('../account/MyChatPanel', () => ({default: () => <p>My Telegram link</p>}));
afterEach(cleanup);
const status = {installation_epoch:1, enabled: false, generation: 2, telegram_token_set: false, license_key_set: false, telegram_username: null,
    core_version:'fixture', install_id:'a'.repeat(32), channel_state:'stopped', last_error:null,
    exchange_count:2, my_exchange_count:0, my_test_exchange_count:0, license_state:'idle', days_remaining:0, warn:false};
beforeEach(() => {vi.clearAllMocks(); vi.mocked(axios.get).mockResolvedValue({data:status}); vi.mocked(axios.put).mockResolvedValue({data:{...status,enabled:true,generation:3,telegram_token_set:true}});});
it.each([true,false])('saves an identical protected Telegram setup, compact=%s', async compact => {
    render(<BotSetup compact={compact}/>);
    const input=await screen.findByLabelText('Telegram bot token');
    expect(input).toHaveAttribute('type','password');
    fireEvent.change(input,{target:{value:'123456789:synthetic_token_for_testing'}});
    fireEvent.click(screen.getByRole('checkbox',{name:'Enable Telegram'}));
    fireEvent.click(screen.getByRole('button',{name:'Save Telegram settings'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/bot',{expected:2,enabled:true,telegram_token:'123456789:synthetic_token_for_testing'}));
    expect(await screen.findByRole('button',{name:'Replace Telegram bot token'})).toBeVisible();
    expect(screen.queryByDisplayValue('123456789:synthetic_token_for_testing')).toBeNull();
});
it('reports success only after this administrator receives a later reply',async()=>{
    const onExchange=vi.fn();
    render(<BotSetup compact onExchange={onExchange}/>);
    await screen.findByText('My Telegram link');
    vi.mocked(axios.get).mockResolvedValue({data:{...status,exchange_count:3,my_exchange_count:1}});
    fireEvent.click(screen.getByRole('button',{name:'Refresh chat status'}));
    await waitFor(()=>expect(axios.get).toHaveBeenCalledTimes(2));
    expect(onExchange).not.toHaveBeenCalledWith(true);
    vi.mocked(axios.get).mockResolvedValue({data:{...status,exchange_count:4,my_exchange_count:2,my_test_exchange_count:1}});
    fireEvent.click(screen.getByRole('button',{name:'Refresh chat status'}));
    await waitFor(()=>expect(onExchange).toHaveBeenCalledWith(true));
});
it('admits the bot page only for an administrator',()=>{
    expect(canVisitPage('/ava-bot',{isAdmin:false,capabilities:['calls.read','config.read']})).toBe(false);
    expect(canVisitPage('/ava-bot',{isAdmin:true,capabilities:[]})).toBe(true);
});
it('requires a reply from the currently verified Telegram installation',async()=>{
    const onExchange=vi.fn();
    vi.mocked(axios.get).mockResolvedValue({data:{...status,installation_epoch:1,my_test_exchange_count:2}});
    render(<BotSetup compact onExchange={onExchange}/>);
    await screen.findByText('My Telegram link');
    const refresh=async(epoch:number, count:number)=>{
        vi.mocked(axios.get).mockResolvedValue({data:{...status,installation_epoch:epoch,my_test_exchange_count:count}});
        fireEvent.click(screen.getByRole('button',{name:'Refresh chat status'}));
        await waitFor(()=>expect(onExchange).toHaveBeenCalled());
    };
    onExchange.mockClear();
    await refresh(2,5);
    expect(onExchange).toHaveBeenLastCalledWith(false);
    onExchange.mockClear();
    await refresh(2,6);
    expect(onExchange).toHaveBeenLastCalledWith(true);
});
it('includes dated numbered BotFather, linking and delivery instructions in the shared Telegram setup',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:status});
    render(<BotSetup compact/>);
    const toggle=await screen.findByText('Create and connect a Telegram bot');
    const guide=toggle.closest('details')!;
    expect(guide.querySelectorAll('ol > li').length).toBeGreaterThan(8);
    expect(guide).toHaveTextContent('/newbot');
    expect(guide).toHaveTextContent('Create linking code');
    expect(guide).toHaveTextContent('Test chat in Telegram');
    expect(guide).toHaveTextContent(/checked on/i);
    expect(guide).toHaveTextContent(/password manager/i);
    expect(guide.querySelector('a[href="https://t.me/BotFather"]')).toBeTruthy();
});

it('keeps linking instructions at the saved Telegram settings until verification finishes',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{...status,enabled:true,installation_epoch:null,channel_state:'connecting'}});
    render(<BotSetup/>);
    expect(await screen.findByText(/wait for Telegram to show ready/i)).toBeVisible();
    vi.mocked(axios.get).mockResolvedValue({data:{...status,enabled:true,installation_epoch:1,channel_state:'ready'}});
    fireEvent.click(screen.getByRole('button',{name:'Refresh chat status'}));
    expect(await screen.findByText(/Telegram is ready.*My Chat/i)).toBeVisible();
});
