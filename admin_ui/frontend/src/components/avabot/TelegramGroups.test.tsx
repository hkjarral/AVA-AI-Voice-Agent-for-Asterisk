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
    expect(screen.queryByLabelText('Telegram group ID')).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Add it by ID'}));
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
    fireEvent.click(screen.getByRole('button',{name:'Add it by ID'}));
    fireEvent.change(screen.getByLabelText('Slack group ID'),{target:{value:'C123'}});
    fireEvent.click(screen.getByRole('button',{name:'Save group'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/groups',{channel:'slack',group_id:'C123',audience:'counts',expected_epoch:7}));
});
it('locally converts a copied private supergroup message link and shows the reviewed numeric destination',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:[]});
    vi.mocked(axios.put).mockResolvedValue({data:null});
    render(<TelegramGroups epoch={2}/>);
    fireEvent.click(screen.getByRole('button',{name:'Add it by ID'}));
    const input=screen.getByLabelText('Telegram group ID');
    fireEvent.change(input,{target:{value:'https://t.me/c/123456789/41'}});
    expect(input).toHaveValue('-1000123456789');
    fireEvent.click(screen.getByRole('button',{name:'Save group'}));
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/groups',
        {channel:'telegram',group_id:'-1000123456789',audience:'counts',expected_epoch:2}));
    fireEvent.change(input,{target:{value:'https://example.invalid/c/123456789/41'}});
    expect(screen.getByRole('button',{name:'Save group'})).toBeDisabled();
});
it.each(['telegram','slack'] as const)('mounts the numbered group guides beside %s destination controls',async channel=>{
    vi.mocked(axios.get).mockResolvedValue({data:[]});
    render(<TelegramGroups channel={channel} epoch={1}/>);
    const [current,fallback]=channel==='telegram'?['Add AVA to a Telegram group','Allow a Telegram group']:['Add AVA to a Slack channel','Allow a Slack channel'];
    const guide=screen.getByText(current,{selector:'summary'}).closest('details')!;
    expect(guide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(3);
    expect(guide).toHaveTextContent('Counts only');
    const manual=screen.getByText(fallback,{selector:'summary'}).closest('details')!;
    expect(manual.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(3);
    expect(manual).toHaveTextContent('Save group');
    await screen.findByText(/No .* groups allowed/);
});

it('lists groups waiting for approval with Allow and Remove, and edits audience and reply mode in place',async()=>{
    let rows=[{channel:'telegram',group_id:'-100555',title:'Night shift',audience:'counts',state:'pending',added_by_name:'Sam'},
        {channel:'telegram',group_id:'-100777',title:'Ops team',audience:'counts',state:'active',reply_mode:'always'}];
    vi.mocked(axios.get).mockImplementation(async()=>({data:rows}));
    vi.mocked(axios.post).mockImplementation(async()=>{rows=rows.map(r=>r.group_id==='-100555'?{...r,state:'active'}:r);return {data:null};});
    vi.mocked(axios.patch).mockResolvedValue({data:null});
    vi.mocked(axios.delete).mockResolvedValue({data:null});
    render(<TelegramGroups epoch={3} username="frontdesk_bot"/>);
    expect(await screen.findByText('Waiting for your approval')).toBeVisible();
    expect(screen.getByText('Night shift · added by Sam')).toBeVisible();
    expect(screen.getByText('Add @frontdesk_bot to the group.')).toBeVisible();
    fireEvent.change(screen.getByLabelText('Replies in Ops team'),{target:{value:'addressed'}});
    await waitFor(()=>expect(axios.patch).toHaveBeenCalledWith('/api/chat/groups/telegram/-100777',{reply_mode:'addressed'}));
    fireEvent.change(screen.getByLabelText('Audience for Ops team'),{target:{value:'call_content'}});
    await waitFor(()=>expect(axios.patch).toHaveBeenCalledWith('/api/chat/groups/telegram/-100777',{audience:'call_content'}));
    fireEvent.click(screen.getByRole('button',{name:'Allow Night shift'}));
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/chat/groups/telegram/-100555/allow',{audience:'counts'}));
    await waitFor(()=>expect(screen.queryByText('Waiting for your approval')).toBeNull());
});
it('removes a pending group directly',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:[{channel:'slack',group_id:'C123',title:'general',audience:'counts',state:'pending'}]});
    vi.mocked(axios.delete).mockResolvedValue({data:null});
    render(<TelegramGroups channel="slack" epoch={4}/>);
    fireEvent.click(await screen.findByRole('button',{name:'Remove general'}));
    await waitFor(()=>expect(axios.delete).toHaveBeenCalledWith('/api/chat/groups/slack/C123',{params:{expected_epoch:4}}));
});
it('picks WhatsApp groups from the number instead of typing an ID',async()=>{
    vi.mocked(axios.get).mockImplementation(async url=>({data:url==='/api/chat/groups'?[]:{groups:[{group_id:'120363000000000001@g.us',title:'Front desk',members:12}]}}));
    vi.mocked(axios.put).mockResolvedValue({data:null});
    render(<TelegramGroups channel="whatsapp" epoch={5}/>);
    await screen.findByText('No WhatsApp groups allowed.');
    expect(screen.queryByLabelText(/group ID/)).toBeNull();
    fireEvent.click(screen.getByRole('button',{name:'Pick WhatsApp groups'}));
    fireEvent.click(await screen.findByRole('button',{name:'Add Front desk'}));
    expect(screen.getByText('Front desk · 12 members')).toBeVisible();
    await waitFor(()=>expect(axios.put).toHaveBeenCalledWith('/api/chat/groups',{channel:'whatsapp',group_id:'120363000000000001@g.us',audience:'counts',expected_epoch:5}));
});
