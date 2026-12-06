// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {cleanup,fireEvent,render,screen,waitFor} from '@testing-library/react';
import axios from 'axios';
import {afterEach,expect,it,vi} from 'vitest';
import CallingAttempts from './CallingAttempts';
vi.mock('axios');
afterEach(()=>{cleanup();vi.resetAllMocks();});
it('shows actual unknown outcomes, private expiry, and authorized call links without dial actions',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{attempts:[{job_id:'a'.repeat(32),state:'dispatch_unknown',outcome:'unknown',created:1800000000,
        result:{kind:'card',card:{fields:[['Recorded outcome','Unknown'],['Privacy','Private call details expired after seven days.']]}}},
        {job_id:'b'.repeat(32),state:'finished',outcome:'completed',created:1800000001,result:{kind:'card',card:{fields:[['Delivery','Update delivered'],['Call details','/history?id=11111111-2222-4333-8444-555555555555']]}}}]}});
    render(<CallingAttempts/>);
    expect(await screen.findByText('Unknown',{exact:true})).toBeVisible();
    expect(screen.getByText('Private call details expired after seven days.')).toBeVisible();
    expect(screen.getByRole('link',{name:'Open authorized call details'})).toHaveAttribute('href','/history?id=11111111-2222-4333-8444-555555555555');
    fireEvent.click(screen.getByRole('button',{name:'Refresh attempts'}));
    await waitFor(()=>expect(axios.get).toHaveBeenCalledTimes(2));
    expect(axios.post).not.toHaveBeenCalled();
    expect(axios.put).not.toHaveBeenCalled();
});
