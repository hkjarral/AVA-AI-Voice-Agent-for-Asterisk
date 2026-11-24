// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup,render,screen,within} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import {afterEach,expect,it,vi} from 'vitest';
import ApiTokensCard from './ApiTokensCard';

vi.mock('axios',()=>({default:{get:vi.fn(),post:vi.fn(),delete:vi.fn()}}));
afterEach(()=>{cleanup();vi.clearAllMocks();});
it('issues and copies the token once, dismisses it, and revokes the credential',async()=>{
    const user=userEvent.setup();
    const item={id:'t1',name:'Reporter',scopes:['calls.read'],created_at:'2030-01-01T00:00:00Z',
        last_used_at:null,revoked_at:null,expires_at:null};
    const secret='ava_'+'x'.repeat(43);
    vi.mocked(axios.get).mockResolvedValue({data:{tokens:[],scopes:['calls.read','calls.content','config.read']}});
    vi.mocked(axios.post).mockResolvedValue({data:{...item,token:secret}});
    vi.mocked(axios.delete).mockResolvedValue({status:204});
    render(<ApiTokensCard/>);
    await user.click(await screen.findByRole('button',{name:'Create token'}));
    const form=screen.getByRole('form',{name:'Create API token'});
    await user.type(within(form).getByLabelText('Token name'),'Reporter');
    await user.click(within(form).getByLabelText('Read call history'));
    await user.click(within(form).getByRole('button',{name:'Issue token'}));
    expect(axios.post).toHaveBeenCalledWith('/api/users/tokens',{name:'Reporter',scopes:['calls.read'],expires_at:null},
        {headers:{'Idempotency-Key':expect.any(String)}});
    const issued=await screen.findByLabelText('New API token');
    expect(issued).toHaveValue(secret);
    await user.click(screen.getByRole('button',{name:'Copy token'}));
    expect(await navigator.clipboard.readText()).toBe(secret);
    await user.click(screen.getByRole('button',{name:'Dismiss token'}));
    expect(screen.queryByDisplayValue(secret)).not.toBeInTheDocument();
    const row=await screen.findByRole('row',{name:/Reporter/});
    await user.click(within(row).getByRole('button',{name:'Revoke'}));
    expect(axios.delete).toHaveBeenCalledWith('/api/users/tokens/t1');
    expect(await within(row).findByText('Revoked')).toBeVisible();
});

it('explains suspended tokens separately from revoked and expired tokens',async()=>{
    const token={id:'id',name:'Reporting',scopes:['calls.content'],created_at:'2030-01-01T00:00:00Z',last_used_at:null,revoked_at:null,expires_at:null,suspended_reason:'creator no longer has calls.content'};
    vi.mocked(axios.get).mockResolvedValue({data:{tokens:[token],scopes:['calls.content']}});
    render(<ApiTokensCard/>);expect(await screen.findByText('Suspended: creator no longer has calls.content')).toBeVisible();
});
