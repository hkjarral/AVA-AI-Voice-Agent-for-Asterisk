// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {act, cleanup, render, screen, within} from '@testing-library/react';
import {MemoryRouter, useLocation} from 'react-router-dom';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import {notify} from '../../components/ui/notify';
import UsersPage from './UsersPage';

vi.mock('axios', () => ({default:{get:vi.fn(), post:vi.fn(), patch:vi.fn(), delete:vi.fn()}}));
vi.mock('../../components/ui/notify', () => ({notify:vi.fn()}));
const capabilities=['calls.read','calls.content','config.read','config.approve','outbound.call'];
const roles={viewer:['calls.read','config.read'],admin:capabilities.slice(0,-1)};
const recovery={id:'recovery',username:'Legacy admin',role:'admin',disabled:false,is_recovery:true,
    extra_capabilities:[],capabilities:roles.admin};
const staff={id:'u1',username:'Dana',role:'viewer',disabled:false,is_recovery:false,extra_capabilities:[],
    capabilities:roles.viewer};
beforeEach(() => {vi.clearAllMocks();});
afterEach(cleanup);
const activeToken={id:'t1',name:'Reporter',scopes:['calls.read'],expires_at:null,revoked_at:null,last_used_at:null};
const revokedToken={...activeToken,id:'t2',name:'Old',revoked_at:'2030-01-01T00:00:00Z'};
function accounts(users=[recovery,staff],{tokens=[] as object[],links=[] as object[]}={}) {
    vi.mocked(axios.get).mockImplementation(async url => url==='/api/users' ? {data:{users,capabilities,roles}}
        : url==='/api/chat/me/links' ? {data:{links,readiness:{}}}
        : url==='/api/users/tokens' ? {data:{tokens,scopes:['calls.read']}} : {data:[]});
}
function Location() {return <output data-testid="location">{useLocation().search}</output>;}
function renderPage(props:{named?:boolean}={}, entry='/users') {
    return render(<MemoryRouter initialEntries={[entry]}><UsersPage {...props}/><Location/></MemoryRouter>);
}
it('lists effective access and explains the immutable recovery account',async()=>{
    accounts();
    renderPage();
    const row=await screen.findByRole('row',{name:/Legacy admin/});
    expect(within(row).getByText(/cannot link to chat or place calls/i)).toBeVisible();
    expect(within(row).queryByRole('button')).not.toBeInTheDocument();
    expect(await screen.findByRole('row',{name:/Dana.*viewer/i})).toBeVisible();
});
it('creates a named user with only the selected additional grants',async()=>{
    accounts([recovery]);
    vi.mocked(axios.post).mockResolvedValue({data:{...staff,extra_capabilities:['outbound.call'],
        capabilities:[...roles.viewer,'outbound.call']}});
    renderPage();
    await userEvent.click(await screen.findByRole('button',{name:'Add user'}));
    const form=screen.getByRole('form',{name:'Add user'});
    await userEvent.type(within(form).getByLabelText('Username'),'Dana');
    await userEvent.type(within(form).getByLabelText('Password'),'fixture-password');
    expect(within(form).getByLabelText('See call transcripts and full numbers')).not.toBeChecked();
    await userEvent.click(within(form).getByLabelText('Place calls from chat'));
    await userEvent.click(within(form).getByRole('button',{name:'Create user'}));
    expect(axios.post).toHaveBeenCalledWith('/api/users',{username:'Dana',password:'fixture-password',
        role:'viewer',extra_capabilities:['outbound.call']});
    expect(await screen.findByRole('row',{name:/Dana.*Place calls from chat/i})).toBeVisible();
    expect(screen.queryByLabelText('Password')).not.toBeInTheDocument();
});
it('can edit grants, reset a password and disable a named user',async()=>{
    accounts();
    vi.mocked(axios.patch).mockResolvedValue({data:{...staff,extra_capabilities:['calls.content'],
        capabilities:[...roles.viewer,'calls.content']}});
    vi.mocked(axios.post).mockImplementation(async url=>({data:{...staff,disabled:url.endsWith('/disabled')}}));
    renderPage();
    const row=await screen.findByRole('row',{name:/Dana/});
    await userEvent.click(within(row).getByRole('button',{name:'Edit access'}));
    await userEvent.click(screen.getByLabelText('See call transcripts and full numbers'));
    await userEvent.click(screen.getByRole('button',{name:'Save access'}));
    expect(axios.patch).toHaveBeenCalledWith('/api/users/u1',{role:'viewer',extra_capabilities:['calls.content']},
        {headers:{'Idempotency-Key':expect.any(String)}});
    await userEvent.click(within(row).getByRole('button',{name:'Reset password'}));
    await userEvent.type(screen.getByLabelText('New password'),'fixture-reset');
    await userEvent.click(within(screen.getByRole('form',{name:/Reset password/})).getByRole('button',{name:'Save password'}));
    expect(axios.post).toHaveBeenCalledWith('/api/users/u1/password',{password:'fixture-reset'},
        {headers:{'Idempotency-Key':expect.any(String)}});
    await userEvent.click(within(row).getByRole('button',{name:'Disable'}));
    expect(await within(row).findByText('Disabled')).toBeVisible();
});

it.each(['access','disabled'])('retries %s with the original intent and uses the server’s current decision',async(action)=>{
    const initial={...staff, edit_version:'b'.repeat(32), disabled:action==='disabled'};
    accounts([recovery,initial]);
    const request=action==='access'?vi.mocked(axios.patch):vi.mocked(axios.post);
    request.mockRejectedValueOnce(new Error('reply lost')).mockResolvedValueOnce({data:{...initial,edit_version:'c'.repeat(32)}});
    renderPage();
    const row=await screen.findByRole('row',{name:/Dana/});
    if(action==='access') {
        await userEvent.click(within(row).getByRole('button',{name:'Edit access'}));
        await userEvent.click(screen.getByLabelText('See call transcripts and full numbers'));
    }
    const actionButton=()=>action==='access'?screen.getByRole('button',{name:'Save access'}):within(row).getByRole('button',{name:'Enable'});
    await userEvent.click(actionButton());
    await vi.waitFor(()=>expect(notify).toHaveBeenCalledWith('error','The change could not be saved.'));
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    await userEvent.click(actionButton());
    const configs=request.mock.calls.map(call=>call[2]);
    expect(configs).toHaveLength(2);
    expect(configs[0]).toEqual({headers:{'Idempotency-Key':expect.any(String),'If-Match':'"'+initial.edit_version+'"'}});
    expect(configs[1]).toEqual(configs[0]);
    if(action==='disabled') expect(within(row).getByText('Disabled')).toBeVisible();
    else expect(within(row).queryByText('See call transcripts and full numbers')).not.toBeInTheDocument();
});

it('shows the shared header with user, administrator and active token counts',async()=>{
    accounts([recovery,staff,{...staff,id:'u2',username:'Lee',disabled:true}],{tokens:[activeToken,revokedToken]});
    const {container}=renderPage();
    expect(await screen.findByRole('heading',{level:1,name:'Users & Roles'})).toBeVisible();
    expect(await screen.findByText('1 API token active')).toBeVisible();
    expect(container.querySelector('[data-readiness]')).toHaveTextContent('3 users·1 administrator·1 API token active');
    const titleRow=container.querySelector('[data-page-title-row]') as HTMLElement;
    expect(within(titleRow).getByRole('button',{name:'Add user'})).toBeVisible();
    const users=screen.getByRole('region',{name:'Users'});
    expect(within(users).getByText('Enabled').previousSibling).toHaveTextContent('2');
    expect(within(users).getByText('Disabled').previousSibling).toHaveTextContent('1');
    const tokens=screen.getByRole('region',{name:'API tokens'});
    expect(within(tokens).getByText('Active').previousSibling).toHaveTextContent('1');
    expect(within(tokens).getByText('Revoked or expired').previousSibling).toHaveTextContent('1');
    expect(screen.getByRole('region',{name:'Administrators'})).toHaveTextContent('1');
    expect(screen.queryByRole('region',{name:'My chat'})).not.toBeInTheDocument();
});
it('shows users in the shared table with tinted status badges',async()=>{
    accounts([recovery,{...staff,disabled:true}]);
    renderPage();
    const table=await screen.findByRole('table',{name:'Users and roles'});
    expect(within(table).getAllByRole('columnheader').map(cell=>cell.textContent)).toEqual(['User','Role','Capabilities','Status','Actions']);
    expect(within(within(table).getByRole('row',{name:/Dana/})).getByText('Disabled').className).toContain('bg-surface-2');
    expect(within(within(table).getByRole('row',{name:/Legacy admin/})).getByText('Enabled').className).toContain('text-success');
});
it('splits users, API tokens and my chat into tabs and loads tokens once',async()=>{
    accounts([recovery,staff],{tokens:[activeToken],links:[{id:'l1',channel:'telegram',external_id:'555-0100'}]});
    renderPage({named:true});
    const tabs=await screen.findByRole('tablist',{name:'Users and roles sections'});
    expect(within(tabs).getAllByRole('tab').map(tab=>tab.textContent)).toEqual(['Users','API tokens','My chat']);
    expect(within(tabs).getByRole('tab',{name:'Users'})).toHaveAttribute('aria-selected','true');
    const chatCard=screen.getByRole('region',{name:'My chat'});
    expect(await within(chatCard).findByRole('link',{name:'Linked'})).toHaveAttribute('href','/users?tab=chat');
    await act(async()=>{await userEvent.click(within(tabs).getByRole('tab',{name:'API tokens'}));});
    expect(screen.getByTestId('location').textContent).toBe('?tab=tokens');
    expect(await screen.findByRole('table',{name:'Issued API tokens'})).toBeVisible();
    expect(screen.queryByRole('table',{name:'Users and roles'})).not.toBeInTheDocument();
    expect(vi.mocked(axios.get).mock.calls.filter(([url])=>url==='/api/users/tokens')).toHaveLength(1);
});
it('opens my chat from the tab parameter and hides it for accounts without a named chat',async()=>{
    accounts();
    renderPage({named:true},'/users?tab=chat');
    expect(await screen.findByRole('tab',{name:'My chat',selected:true})).toBeVisible();
    expect(screen.getByRole('heading',{name:'My saved notes'})).toBeVisible();
    cleanup();
    accounts();
    renderPage({named:false},'/users?tab=chat');
    expect(await screen.findByRole('tab',{name:'Users',selected:true})).toBeVisible();
    expect(screen.queryByRole('tab',{name:'My chat'})).not.toBeInTheDocument();
});
