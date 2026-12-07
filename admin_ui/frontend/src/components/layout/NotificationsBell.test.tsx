// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { NotificationsBell } from './NotificationsBell';
import { clearActivity, notify } from '../ui/notify';

vi.mock('axios');
const attention = {id:'attention',kind:'agents_attention',title:'Review agents',detail:'One agent needs attention.',href:'/agents?attention=1',severity:'warn',created_at:'2026-11-28T10:00:00Z',read:false};
const release = {id:'whats_new:8.0',kind:'whats_new',title:'What’s new in 8.0',detail:'Review the release notes.',href:'/setup?tab=whats-new',severity:'info',created_at:null,read:true};
const payload = {items:[attention,release],unread:1};
const mount = () => render(<MemoryRouter><NotificationsBell/></MemoryRouter>);
it('accepts the durable bot lifecycle record and links to AVA Bot',async()=>{
 vi.mocked(axios.get).mockResolvedValue({data:{items:[{...attention,id:'bot_lifecycle:removed:fixture',kind:'bot_lifecycle',title:'AVA Bot removed',href:'/ava-bot'}],unread:1}});
 mount();await screen.findByLabelText('1 unread notification');
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 expect(await screen.findByRole('link',{name:'AVA Bot removed'})).toHaveAttribute('href','/ava-bot');
});
beforeEach(()=>{
 vi.resetAllMocks();
 clearActivity();
 let server=structuredClone(payload);
 vi.mocked(axios.get).mockImplementation(async()=>({data:structuredClone(server)}));
 vi.mocked(axios.post).mockImplementation(async url=>{
  server=String(url).endsWith('/read')?{items:server.items.map(item=>item.id===attention.id?{...item,read:true}:item),unread:0}
   :{items:server.items.filter(item=>item.id!==release.id),unread:server.unread};
  return {data:structuredClone(server)};
 });
});
afterEach(()=>{cleanup();vi.useRealTimers();});

it('fetches on mount and open, shows only confirmed unread, and restricts dismiss to release notices', async()=>{
 mount();
 expect(await screen.findByLabelText('1 unread notification')).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 const panel=await screen.findByRole('dialog',{name:'Notifications'});
 expect(axios.get).toHaveBeenCalledTimes(2);
 expect(within(panel).getByRole('link',{name:'Review agents'})).toHaveAttribute('href','/agents?attention=1');
 expect(within(panel).getByRole('link',{name:'What’s new in 8.0'})).toHaveAttribute('href','/setup?tab=whats-new');
 expect(within(panel).queryByText(/ago|just now/i)).toBeNull();
 expect(within(panel).getAllByRole('button',{name:'Dismiss'})).toHaveLength(1);
 expect(within(panel).getAllByRole('button',{name:'Mark read'})).toHaveLength(1);
 fireEvent.click(within(panel).getByRole('button',{name:'Mark read'}));
 await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/notices/attention/read'));
 await waitFor(()=>expect(screen.queryByLabelText('1 unread notification')).toBeNull());
 fireEvent.click(within(panel).getByRole('button',{name:'Dismiss'}));
 await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/notices/whats_new%3A8.0/dismiss'));
 await waitFor(()=>expect(within(panel).queryByText('What’s new in 8.0')).toBeNull());
});
it('uses the canonical POST response when sources change during a mark',async()=>{
 mount();
 await screen.findByLabelText('1 unread notification');
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 vi.mocked(axios.post).mockResolvedValueOnce({data:{items:[{...release,read:false}],unread:1}});
 fireEvent.click(screen.getByRole('button',{name:'Mark read'}));
 await waitFor(()=>expect(screen.queryByRole('link',{name:'Review agents'})).toBeNull());
 expect(screen.getByLabelText('1 unread notification')).toBeVisible();
 expect(screen.getByRole('button',{name:'Mark read'})).toBeVisible();
});
it('polls at 60 seconds and stops polling after unmount', async()=>{
 vi.useFakeTimers();
 const view=mount();
 await act(async()=>{});
 expect(axios.get).toHaveBeenCalledTimes(1);
 await act(async()=>{vi.advanceTimersByTime(60000);});
 expect(axios.get).toHaveBeenCalledTimes(2);
 view.unmount();
 await act(async()=>{vi.advanceTimersByTime(60000);});
 expect(axios.get).toHaveBeenCalledTimes(2);
});
it('keeps failures distinct from an empty inbox and allows retry without an unread badge', async()=>{
 vi.mocked(axios.get).mockRejectedValue(new Error('offline'));
 mount();
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('Could not load notifications');
 expect(screen.queryByText('Nothing needs your attention')).toBeNull();
 expect(screen.queryByLabelText(/unread notification/)).toBeNull();
 vi.mocked(axios.get).mockResolvedValue({data:{items:[],unread:0}});
 fireEvent.click(screen.getByRole('button',{name:'Retry'}));
 expect(await screen.findByText('Nothing needs your attention')).toBeVisible();
});
it('preserves a notice and unread count when marking it read fails', async()=>{
 vi.mocked(axios.post).mockRejectedValue(new Error('offline'));
 mount();
 await screen.findByLabelText('1 unread notification');
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 fireEvent.click(await screen.findByRole('button',{name:'Mark read'}));
 expect(await screen.findByRole('alert')).toHaveTextContent('Could not update this notification');
 expect(screen.getByLabelText('1 unread notification')).toBeVisible();
 expect(screen.getByRole('button',{name:'Mark read'})).toBeEnabled();
});
it('omits server notices and stops forbidden polling after a 403 while keeping recent activity',async()=>{
 vi.useFakeTimers();
 vi.mocked(axios.get).mockRejectedValue({response:{status:403}});
 mount();
 await act(async()=>{});
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 await act(async()=>{});
 expect(screen.queryByText(/Nothing needs your attention|Loading notifications/)).toBeNull();
 expect(screen.getByRole('region',{name:'Recent activity'})).toHaveTextContent('No recent activity');
 expect(screen.queryByRole('button',{name:'Retry'})).toBeNull();
 const count=vi.mocked(axios.get).mock.calls.length;
 await act(async()=>{vi.advanceTimersByTime(120000);});
 expect(axios.get).toHaveBeenCalledTimes(count);
 expect(screen.queryByLabelText(/unread notification/)).toBeNull();
});
it('ignores a pre-mutation refresh that resolves after a successful read', async()=>{
 let finish!: (response: unknown)=>void;
 mount();
 await screen.findByLabelText('1 unread notification');
 vi.mocked(axios.get).mockReturnValueOnce(new Promise(resolve=>{finish=resolve;}));
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 fireEvent.click(screen.getByRole('button',{name:'Mark read'}));
 await waitFor(()=>expect(screen.queryByLabelText('1 unread notification')).toBeNull());
 await act(async()=>{finish({data:payload});});
 expect(screen.queryByLabelText('1 unread notification')).toBeNull();
});
it('closes on Escape and restores keyboard focus to the bell', async()=>{
 mount();
 const bell=screen.getByRole('button',{name:'Notifications'});
 fireEvent.click(bell);
 fireEvent.keyDown(await screen.findByRole('dialog',{name:'Notifications'}),{key:'Escape'});
 expect(screen.queryByRole('dialog')).toBeNull();
 expect(bell).toHaveFocus();
});
it('lists recent activity under the notices and counts unseen entries until the popover opens',async()=>{
 mount();
 await screen.findByLabelText('1 unread notification');
 act(()=>{notify('error','Could not restart ai_engine',{href:'/docker',hrefLabel:'Open Docker'});notify('success','Saved',{record:false});});
 expect(screen.getByLabelText('2 unread notifications')).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 const panel=await screen.findByRole('dialog',{name:'Notifications'});
 const recent=within(panel).getByRole('region',{name:'Recent activity'});
 expect(within(panel).getByRole('link',{name:'Review agents'}).compareDocumentPosition(recent) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
 expect(within(recent).getAllByRole('listitem')).toHaveLength(1);
 expect(recent).toHaveTextContent('Could not restart ai_engine');
 expect(recent).toHaveTextContent(/\ds ago/);
 expect(within(recent).getByRole('link',{name:'Open Docker'})).toHaveAttribute('href','/docker');
 expect(screen.getByLabelText('1 unread notification')).toBeVisible();
});
it('shows only recent activity without polling when server notices are not permitted',async()=>{
 vi.useFakeTimers();
 render(<MemoryRouter><NotificationsBell serverNotices={false}/></MemoryRouter>);
 act(()=>{notify('error','Import failed');});
 expect(screen.getByLabelText('1 unread notification')).toBeVisible();
 fireEvent.click(screen.getByRole('button',{name:'Notifications'}));
 await act(async()=>{vi.advanceTimersByTime(120000);});
 expect(axios.get).not.toHaveBeenCalled();
 expect(screen.getByRole('region',{name:'Recent activity'})).toHaveTextContent('Import failed');
 expect(screen.queryByText(/Loading notifications|Nothing needs your attention/)).toBeNull();
 expect(screen.queryByLabelText(/unread notification/)).toBeNull();
});
