// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup,render,screen} from '@testing-library/react';
import {MemoryRouter} from 'react-router-dom';
import {beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {AvaBotSummary} from './AvaBotSummary';
import {QueryContext,QueryStore} from '../../lib/query';
const auth=vi.hoisted(()=>({isAdmin:true,capabilities:['config.approve'],user:{is_recovery:false}}));
vi.mock('../../auth/AuthContext',()=>({useAuth:()=>auth}));vi.mock('axios');
const page=()=>render(<QueryContext.Provider value={new QueryStore()}><MemoryRouter><AvaBotSummary/></MemoryRouter></QueryContext.Provider>);
const status={installation_epoch:1,enabled:true,channel_state:'ready',license_state:'licensed'};
beforeEach(()=>{vi.resetAllMocks();auth.isAdmin=true;auth.user.is_recovery=false;auth.capabilities=['config.approve'];});
it.each([
 ['ready','Connected','Open your linked chat to talk to AVA.'],
 ['connecting','Connecting','Wait a moment, then check the connection in AVA Bot.'],
 ['reconnecting','Reconnecting','AVA Bot is restoring its chat connection.'],
 ['stopped','Stopped','Open AVA Bot to check setup and start the service.'],
 ['degraded','Connection needs attention','Open AVA Bot to review the connection issue.'],
 ['offline','Offline','The service has not checked in recently. Open AVA Bot to check its connection.'],
 ['version_mismatch','Update needed','Update Core and AVA Bot to compatible versions.'],
 ['unexpected_state','Status unknown','Open AVA Bot to check its current status.'],
])('explains the %s state without exposing internal state keys',async(channel_state,title,guidance)=>{
 vi.mocked(axios.get).mockResolvedValue({data:{...status,channel_state}});page();
 expect(await screen.findByText(title,{exact:true})).toBeVisible();expect(screen.getByText(guidance,{exact:true})).toBeVisible();
 if(channel_state.includes('_'))expect(screen.queryByText(channel_state,{exact:true})).toBeNull();
});
it('explains that a missing installation must be set up before connection is possible',async()=>{
 vi.mocked(axios.get).mockResolvedValue({data:{...status,installation_epoch:null,channel_state:'offline'}});page();
 expect(await screen.findByText('Put AVA in your chat app')).toBeVisible();expect(screen.getByText('Link your account to ask about calls in your chat app.')).toBeVisible();expect(screen.queryByText('Offline',{exact:true})).toBeNull();
});
it('distinguishes a disabled installed bot from an absent installation',async()=>{
 vi.mocked(axios.get).mockResolvedValue({data:{...status,enabled:false}});page();expect(await screen.findByText('Turned off')).toBeVisible();expect(screen.getByText('Open AVA Bot to enable a chat channel.')).toBeVisible();
});
it.each([['trial','Trial active'],['licensed','Active'],['grace','Extension needed'],['lapsed','Expired'],['idle','Not activated'],[null,'Could not check license']])('explains license state %s',async(license_state,label)=>{
 vi.mocked(axios.get).mockResolvedValue({data:{...status,license_state}});page();expect(await screen.findByText('License: '+label)).toBeVisible();
});
it('links to Bot setup and tells authorized approvers to answer requests in linked chat',async()=>{
 vi.mocked(axios.get).mockResolvedValue({data:status});page();await screen.findByText('Connected');
 expect(screen.getByRole('link',{name:'Open AVA Bot'})).toHaveAttribute('href','/ava-bot');expect(screen.getAllByRole('link')).toHaveLength(1);
 const guidance=screen.getByText('Approval requests arrive in your linked chat. Answer them there.',{exact:true});expect(guidance).toBeVisible();expect(guidance.tagName).toBe('P');expect(guidance.closest('a')).toBeNull();expect(screen.queryByText(/count is unavailable/)).toBeNull();
 expect(vi.mocked(axios.get).mock.calls.map(([url])=>url)).toEqual(['/api/chat/bot']);
});
it('does not request own-session bot state for a recovery account',()=>{auth.user.is_recovery=true;page();expect(axios.get).not.toHaveBeenCalled();expect(screen.getByText('Sign in with a personal administrator account to view Bot setup.')).toBeVisible();expect(screen.queryByRole('link')).toBeNull();expect(screen.queryByText('Approval requests arrive in your linked chat. Answer them there.')).toBeNull();});
it('distinguishes a forbidden request from an offline service',async()=>{vi.mocked(axios.get).mockRejectedValue({response:{status:403}});page();expect(await screen.findByText('You do not have access to Bot status.')).toBeVisible();expect(screen.queryByText('Offline',{exact:true})).toBeNull();});
it('does not offer the administrator page to a non-admin config approver',()=>{auth.isAdmin=false;page();expect(axios.get).not.toHaveBeenCalled();expect(screen.getByText('Bot setup is available to administrators.')).toBeVisible();expect(screen.queryByRole('link')).toBeNull();expect(screen.queryByText('Approval requests arrive in your linked chat. Answer them there.')).toBeNull();});

it('keeps Bot setup available without approval permission and omits approval guidance',async()=>{auth.capabilities=[];vi.mocked(axios.get).mockResolvedValue({data:status});page();await screen.findByText('Connected');expect(screen.getByRole('link',{name:'Open AVA Bot'})).toHaveAttribute('href','/ava-bot');expect(screen.getAllByRole('link')).toHaveLength(1);expect(screen.queryByText('Approval requests arrive in your linked chat. Answer them there.')).toBeNull();});
it('offers the guided setup until any channel is installed',async()=>{
 vi.mocked(axios.get).mockResolvedValue({data:{...status,installation_epoch:null,channels:{slack:{installation_epoch:null},whatsapp:{installation_epoch:null}}}});page();
 const link=await screen.findByRole('link',{name:'Set up AVA Bot'});expect(link).toHaveAttribute('href','/ava-bot');expect(link).toHaveTextContent('Set up AVA Bot →');
 cleanup();
 vi.mocked(axios.get).mockResolvedValue({data:{...status,installation_epoch:null,channel_state:'stopped',channels:{slack:{installation_epoch:4},whatsapp:{installation_epoch:null}}}});page();
 expect(await screen.findByRole('link',{name:'Open AVA Bot'})).toBeVisible();expect(screen.queryByText('Put AVA in your chat app')).toBeNull();
});
