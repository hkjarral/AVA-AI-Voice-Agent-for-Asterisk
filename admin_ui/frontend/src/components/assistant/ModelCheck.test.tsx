// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import {render,screen,fireEvent,cleanup} from '@testing-library/react';
import {afterEach,beforeEach,expect,it,vi} from 'vitest';
import axios from 'axios';
import {ModelCheck} from './ModelCheck';
vi.mock('axios');
afterEach(cleanup);
const steps='1. Finish updating Admin UI and AI Engine. 2. Open Providers → Ask AVA. 3. Click Check this model.';
beforeEach(()=>{
    vi.resetAllMocks();
    vi.mocked(axios.get).mockResolvedValue({data:{open:false,provider:'openai_llm',model:'gpt-6-luna',qualification:'a'.repeat(64),last_run:null,instructions:steps}});
});
it('keeps the existing model check controls and shows numbered update steps',async()=>{
    render(<ModelCheck provider="openai_llm"/>);
    expect(await screen.findByText(steps)).toBeVisible();
    expect(screen.getByRole('button',{name:'Check this model'})).toBeEnabled();
    expect(screen.getByRole('checkbox',{name:'Run all cases even if one fails'})).toBeVisible();
});
it('shows only the recognized profile mismatch explanation on refusal',async()=>{
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    vi.mocked(axios.post).mockRejectedValue({response:{status:409,data:{detail:{code:'operator_profile_mismatch',message:steps}}}});
    render(<ModelCheck provider="openai_llm"/>);
    fireEvent.click(await screen.findByRole('button',{name:'Check this model'}));
    expect(await screen.findByRole('alert')).toHaveTextContent(steps);
    expect(screen.getByRole('button',{name:'Refresh status'})).toBeVisible();
});
it('does not display arbitrary upstream detail as a profile error',async()=>{
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    vi.mocked(axios.post).mockRejectedValue({response:{status:409,data:{detail:{code:'unrecognized',message:'raw provider response'}}}});
    render(<ModelCheck provider="openai_llm"/>);
    fireEvent.click(await screen.findByRole('button',{name:'Check this model'}));
    expect(await screen.findByRole('alert')).toHaveTextContent('The saved model selection changed.');
    expect(screen.queryByText('raw provider response')).toBeNull();
});
