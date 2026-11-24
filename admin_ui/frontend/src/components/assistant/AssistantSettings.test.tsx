// @vitest-environment jsdom
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AssistantSettings from './AssistantSettings';
import AskAvaDrawer, { openAskAva } from './AskAvaDrawer';
import { act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';

vi.mock('axios');
beforeEach(() => vi.resetAllMocks());

it('requires an explicit provider choice and explains what the administrator permits', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false,provider:null,providers:['local_llm','other_llm']}});
    const save = vi.fn().mockResolvedValue({});
    render(<MemoryRouter><ConfirmDialogProvider><AssistantSettings onClose={vi.fn()} onSave={save} /></ConfirmDialogProvider></MemoryRouter>);
    const enabled = await screen.findByRole('checkbox', {name:/enable ask ava/i});
    expect(enabled).not.toBeChecked();
    expect(screen.getByText(/questions.*transcripts.*provider/i)).toBeVisible();
    fireEvent.click(enabled);
    fireEvent.change(screen.getByRole('combobox', {name:/text provider/i}), {target:{value:'other_llm'}});
    fireEvent.click(screen.getByRole('button', {name:'Save Changes'}));
    fireEvent.click(await screen.findByRole('button',{name:'Allow provider'}));
    await waitFor(() => expect(save).toHaveBeenCalledWith({enabled:true,provider:'other_llm'}));
});

it('shows how to enable the assistant before a question is sent', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false}});
    render(<AskAvaDrawer />);
    act(() => openAskAva());
    expect(await screen.findByText(/administrator.*Providers/)).toBeVisible();
    expect(screen.getByRole('button', {name:'Send'})).toBeDisabled();
    expect(axios.post).not.toHaveBeenCalled();
});

it('shows recorded stages as the finding and labels accepted model commentary separately', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:true}});
    vi.mocked(axios.post).mockResolvedValue({data:{text:'The failing stage was greeting.',failing_stage:'greeting',
        stages:[{name:'greeting',status:'failed'}],evidence:['Authentication error'],not_observed:[],
        model:{provider:'fixture',model:'small'}, commentary:'Check the account.',disclosure:'Commentary from fixture.'}});
    render(<AskAvaDrawer />);
    act(() => openAskAva('synthetic'));
    expect(await screen.findByRole('heading',{name:'Recorded finding'})).toBeVisible();
    expect(screen.getByText('greeting — failed')).toBeVisible();
    expect(screen.getByRole('heading',{name:'Model commentary'})).toBeVisible();
    expect(screen.getByText('Check the account.')).toBeVisible();
});

it('allows retrying a failed drawer status check without sending a question', async () => {
    vi.mocked(axios.get).mockRejectedValueOnce(new Error()).mockResolvedValueOnce({data:{enabled:false}});
    render(<AskAvaDrawer />);
    act(() => openAskAva());
    fireEvent.click(await screen.findByRole('button', {name:'Retry status'}));
    expect(await screen.findByText(/administrator.*Providers/)).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
});

it('does not send a general Home or palette question when model use is off',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false}});
    render(<AskAvaDrawer/>);
    act(()=>openAskAva({question:'Review activity',submit:true}));
    expect(await screen.findByText(/administrator.*Providers/)).toBeVisible();
    expect(screen.getByRole('textbox',{name:'Question'})).toHaveValue('Review activity');
    expect(axios.post).not.toHaveBeenCalled();
});
it('returns the selected-call local finding and actual disclosure while model use is off',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false}});
    vi.mocked(axios.post).mockResolvedValue({data:{text:'No failure was recorded.',model:null,evidence:[],not_observed:[],disclosure:'No model was used.'}});
    render(<AskAvaDrawer/>);act(()=>openAskAva('fixture-call'));
    expect(await screen.findByText('No failure was recorded.')).toBeVisible();
    expect(screen.getByText('No model was used.')).toBeVisible();expect(axios.post).toHaveBeenCalledTimes(1);
});

it.each([
    ['The built-in explanation was used. Delivery to fixture could not be confirmed.'],
    ['The built-in explanation was used. Call data was sent to fixture.'],
    ['Request limit reached, showing the built-in explanation. No model was used.'],
    [undefined],
])('preserves delivery evidence for a local verdict even when there is no accepted model commentary (%s)', async disclosure=>{
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:true}});
    vi.mocked(axios.post).mockResolvedValue({data:{text:'Recorded greeting failed.',model:null,evidence:[],not_observed:[],disclosure}});
    render(<AskAvaDrawer/>);act(()=>openAskAva('example-call'));
    expect(await screen.findByText(disclosure ?? 'Model use was not reported.')).toBeVisible();
    expect(screen.queryByRole('heading',{name:'Model commentary'})).toBeNull();
});
it('ignores an opted-in status that arrives after a general question drawer was closed',async()=>{
    let resolve!: (value:unknown)=>void;
    vi.mocked(axios.get).mockReturnValue(new Promise(r=>{resolve=r;}));
    render(<AskAvaDrawer/>);act(()=>openAskAva({question:'Review recent activity',submit:true}));
    const signal=vi.mocked(axios.get).mock.calls[0][1]?.signal;
    fireEvent.click(screen.getByRole('button',{name:'Close'}));
    expect(signal?.aborted).toBe(true);
    await act(async()=>resolve({data:{enabled:true}}));expect(axios.post).not.toHaveBeenCalled();
});

it('reports a model rate limit for a general question without inventing a local call finding',async()=>{
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:true}});
    vi.mocked(axios.isAxiosError).mockReturnValue(true);
    vi.mocked(axios.post).mockRejectedValue({response:{status:429}});
    render(<AskAvaDrawer/>);act(()=>openAskAva({question:'Review recent activity',submit:true}));
    expect(await screen.findByRole('alert')).toHaveTextContent('Ask AVA is at its request limit. Try again later.');
    expect(screen.queryByRole('heading',{name:'Recorded finding'})).toBeNull();
});
