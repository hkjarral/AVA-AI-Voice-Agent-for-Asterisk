// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import axios from 'axios';
import { afterEach, expect, it, vi } from 'vitest';
import TelegramGroups from './TelegramGroups';

vi.mock('axios');
afterEach(cleanup);

it('defaults new Telegram groups to counts and requires a separate explicit removal', async()=>{
    let rows: {group_id:string;channel:string;audience:string}[] = [];
    vi.mocked(axios.get).mockImplementation(async()=>({data:rows}));
    vi.mocked(axios.put).mockImplementation(async(_url, body)=>{rows=[body as typeof rows[number]];return {data:null};});
    vi.mocked(axios.delete).mockImplementation(async()=>{rows=[];return {data:null};});
    render(<TelegramGroups epoch={2}/>);
    await screen.findByText('No Telegram groups allowed.');
    fireEvent.change(screen.getByLabelText('Telegram group ID'),{target:{value:'-100123'}});
    fireEvent.click(screen.getByRole('button',{name:'Save group'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/groups',{channel:'telegram',group_id:'-100123',audience:'counts',expected_epoch:2}));
    fireEvent.click(await screen.findByRole('button',{name:'Remove -100123'}));
    expect(axios.delete).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button',{name:'Confirm removal'}));
    await screen.findByText('No Telegram groups allowed.');
    expect(axios.delete).toHaveBeenCalledWith('/api/chat/groups/telegram/-100123',{params:{expected_epoch:2}});
});
it('reviews Slack group changes against the selected installation',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:[]});
    vi.mocked(axios.put).mockResolvedValue({data:null});
    render(<TelegramGroups channel="slack" epoch={7}/>);
    await screen.findByText('No Slack groups allowed.');
    fireEvent.change(screen.getByLabelText('Slack group ID'),{target:{value:'C123'}});
    fireEvent.click(screen.getByRole('button',{name:'Save group'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/groups',{channel:'slack',group_id:'C123',audience:'counts',expected_epoch:7}));
});
it('locally converts a copied private supergroup message link and shows the reviewed numeric destination',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:[]});
    vi.mocked(axios.put).mockResolvedValue({data:null});
    render(<TelegramGroups epoch={2}/>);
    const input=screen.getByLabelText('Telegram group ID');
    fireEvent.change(input,{target:{value:'https://t.me/c/123456789/41'}});
    expect(input).toHaveValue('-1000123456789');
    fireEvent.click(screen.getByRole('button',{name:'Save group'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/groups',
        {channel:'telegram',group_id:'-1000123456789',audience:'counts',expected_epoch:2}));
    fireEvent.change(input,{target:{value:'https://example.invalid/c/123456789/41'}});
    expect(screen.getByRole('button',{name:'Save group'})).toBeDisabled();
});
it.each(['telegram','slack'] as const)('mounts the numbered group guide beside %s destination controls',async channel=>{
    vi.mocked(axios.get).mockResolvedValue({data:[]});
    render(<TelegramGroups channel={channel} epoch={1}/>);
    const title=channel==='telegram'?'Allow a Telegram group':'Allow a Slack channel';
    const guide=screen.getByText(title,{selector:'summary'}).closest('details')!;
    expect(guide.querySelectorAll('ol > li').length).toBeGreaterThan(5);
    expect(guide).toHaveTextContent('Save group');
    expect(guide).toHaveTextContent(/If it doesn't work/);
    await screen.findByText(/No .* groups allowed/);
});
