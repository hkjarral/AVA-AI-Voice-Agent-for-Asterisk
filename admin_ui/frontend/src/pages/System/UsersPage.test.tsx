// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup, render, screen, within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import {afterEach, beforeEach, expect, it, vi} from 'vitest';
import UsersPage from './UsersPage';

vi.mock('axios', () => ({default:{get:vi.fn(), post:vi.fn(), patch:vi.fn(), delete:vi.fn()}}));
const capabilities=['calls.read','calls.content','config.read','config.approve','outbound.call'];
const roles={viewer:['calls.read','config.read'],admin:capabilities.slice(0,-1)};
const recovery={id:'recovery',username:'Legacy admin',role:'admin',disabled:false,is_recovery:true,
    extra_capabilities:[],capabilities:roles.admin};
const staff={id:'u1',username:'Dana',role:'viewer',disabled:false,is_recovery:false,extra_capabilities:[],
    capabilities:roles.viewer};
beforeEach(() => {vi.clearAllMocks();});
afterEach(cleanup);
function accounts(users=[recovery,staff]) {
    vi.mocked(axios.get).mockImplementation(async url => url==='/api/users' ?
        {data:{users,capabilities,roles}} : {data:{tokens:[]}});
}
it('lists effective access and explains the immutable recovery account',async()=>{
    accounts();
    render(<UsersPage/>);
    const row=await screen.findByRole('row',{name:/Legacy admin/});
    expect(within(row).getByText(/cannot link to chat or place calls/i)).toBeVisible();
    expect(within(row).queryByRole('button')).not.toBeInTheDocument();
    expect(await screen.findByRole('row',{name:/Dana.*viewer/i})).toBeVisible();
});
it('creates a named user with only the selected additional grants',async()=>{
    accounts([recovery]);
    vi.mocked(axios.post).mockResolvedValue({data:{...staff,extra_capabilities:['outbound.call'],
        capabilities:[...roles.viewer,'outbound.call']}});
    render(<UsersPage/>);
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
    render(<UsersPage/>);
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
    render(<UsersPage/>);
    const row=await screen.findByRole('row',{name:/Dana/});
    if(action==='access') {
        await userEvent.click(within(row).getByRole('button',{name:'Edit access'}));
        await userEvent.click(screen.getByLabelText('See call transcripts and full numbers'));
    }
    const actionButton=()=>action==='access'?screen.getByRole('button',{name:'Save access'}):within(row).getByRole('button',{name:'Enable'});
    await userEvent.click(actionButton());
    await screen.findByText('The change could not be saved.');
    await userEvent.click(actionButton());
    const configs=request.mock.calls.map(call=>call[2]);
    expect(configs).toHaveLength(2);
    expect(configs[0]).toEqual({headers:{'Idempotency-Key':expect.any(String),'If-Match':'"'+initial.edit_version+'"'}});
    expect(configs[1]).toEqual(configs[0]);
    if(action==='disabled') expect(within(row).getByText('Disabled')).toBeVisible();
    else expect(within(row).queryByText('See call transcripts and full numbers')).not.toBeInTheDocument();
});
