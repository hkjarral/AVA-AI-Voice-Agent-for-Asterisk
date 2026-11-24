// @vitest-environment jsdom
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import AssistantSettings from './AssistantSettings';
import AskAvaDrawer, { openAskAva } from './AskAvaDrawer';
import { act } from '@testing-library/react';

vi.mock('axios');
beforeEach(() => vi.resetAllMocks());

it('requires an explicit provider choice and explains what the administrator permits', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false,provider:null,providers:['local_llm','other_llm']}});
    const save = vi.fn().mockResolvedValue(true);
    render(<AssistantSettings onSave={save} />);
    const enabled = await screen.findByRole('checkbox', {name:/enable ask ava/i});
    expect(enabled).not.toBeChecked();
    expect(screen.getByText(/questions.*transcripts.*provider/i)).toBeVisible();
    fireEvent.click(enabled);
    fireEvent.change(screen.getByRole('combobox', {name:/text provider/i}), {target:{value:'other_llm'}});
    fireEvent.click(screen.getByRole('button', {name:/save assistant/i}));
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
