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
it.each([{enabled:false},{enabled:true,model_unavailable:'loopback_required'}])('returns the selected-call local finding when model use is unavailable',async(status)=>{
    vi.mocked(axios.get).mockResolvedValue({data:status});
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

it('explains which provider will receive the synthetic evaluation and requires an explicit click', async () => {
    const status = {enabled:true, provider:'office_llm', providers:['office_llm']};
    const gate = {open:false, provider:'office_llm', model:'text-v1', qualification:'a'.repeat(64), last_run:null};
    vi.mocked(axios.get).mockImplementation(async path => ({data:path === '/api/assistant/gate' ? gate : status}));
    vi.mocked(axios.post).mockResolvedValue({data:{...gate, open:true,
        last_run:{passed:36,total:36,per_fixture:[]}}});
    render(<MemoryRouter><ConfirmDialogProvider><AssistantSettings onClose={vi.fn()} onSave={vi.fn()}/></ConfirmDialogProvider></MemoryRouter>);
    const check = await screen.findByRole('button', {name:'Check this model'});
    expect(screen.getByText(/up to 72 .*requests to office_llm/i)).toBeVisible();
    expect(screen.getByText(/36 synthetic/i)).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(check);
    await waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/assistant/gate/check',
        {provider:'office_llm',model:'text-v1',qualification:'a'.repeat(64),run_all:false}, expect.anything()));
    expect(await screen.findByText(/can propose changes/i)).toBeVisible();
});

it('prevents checking a provider selection that still needs saving', async () => {
    vi.mocked(axios.get).mockImplementation(async path => ({data:path === '/api/assistant/gate'
        ? {open:false,provider:'primary_llm',model:'test-v1',qualification:'d'.repeat(64),last_run:null}
        : {enabled:true,provider:'primary_llm',providers:['primary_llm','backup_llm']}}));
    render(<MemoryRouter><ConfirmDialogProvider><AssistantSettings onClose={vi.fn()} onSave={vi.fn()}/></ConfirmDialogProvider></MemoryRouter>);
    const select = await screen.findByRole('combobox',{name:/text provider/i});
    await screen.findByRole('button',{name:'Check this model'});
    fireEvent.change(select, {target:{value:'backup_llm'}});
    expect(screen.queryByRole('button',{name:'Check this model'})).toBeNull();
    expect(axios.post).not.toHaveBeenCalled();
});

it('opens a fresh setting review using only the call identifier and fixed intent', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:true}});
    vi.mocked(axios.post).mockResolvedValueOnce({data:{text:'Explain result',review_available:true, evidence:[],not_observed:[]}})
        .mockResolvedValueOnce({data:{text:'Review result',evidence:[],not_observed:[]}});
    render(<AskAvaDrawer canApprove/>);
    act(()=>openAskAva('record-one'));
    fireEvent.click(await screen.findByRole('button', {name:'Review this setting'}));
    expect(await screen.findByText('Review result')).toBeVisible();
    expect(vi.mocked(axios.post).mock.calls[1][1]).toEqual({
        question:'Review this setting',call_id:'record-one',intent:'review_setting',
    });
});

it('explains the loopback requirement before sending a question on a split-host install', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:true,model_unavailable:'loopback_required'}});
    render(<AskAvaDrawer/>);
    act(()=>openAskAva({question:'Describe the system',submit:true}));
    expect(await screen.findByText(/same host.*loopback/i)).toBeVisible();
    expect(axios.post).not.toHaveBeenCalled();
});

it('offers the provider’s models and saves the choice through the selection route', async () => {
    vi.mocked(axios.get).mockImplementation(async path => ({data: path === '/api/assistant/models'
        ? {provider:'office_llm',source:'vendor',error:null,models:[{id:'gpt-6-luna',note:'Good default.',tools:true},{id:'text-only',tools:false}]}
        : path === '/api/assistant/gate' ? {open:false,provider:'office_llm',model:'gpt-5',qualification:'b'.repeat(64),last_run:null}
        : {enabled:true,provider:'office_llm',providers:['office_llm'],model:'gpt-5',model_override:false}}));
    vi.mocked(axios.put).mockResolvedValue({data:{enabled:true,provider:'office_llm',model:'gpt-6-luna',apply:{hot_reload:true,restart_required:false}}});
    const save = vi.fn();
    render(<MemoryRouter><ConfirmDialogProvider><AssistantSettings onClose={vi.fn()} onSave={save}/></ConfirmDialogProvider></MemoryRouter>);
    const select = await screen.findByRole('combobox', {name: /^model/i});
    expect(screen.getByRole('option', {name: 'Provider default (gpt-5)'})).toBeVisible();
    expect(await screen.findByRole('option', {name: 'gpt-6-luna · Good default.'})).toBeEnabled();
    expect(screen.getByRole('option', {name: 'text-only · cannot use tools'})).toBeDisabled();
    fireEvent.change(select, {target: {value: 'gpt-6-luna'}});
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    fireEvent.click(await screen.findByRole('button', {name: 'Allow provider'}));
    await waitFor(() => expect(axios.put).toHaveBeenCalledWith('/api/assistant/selection', {enabled:true,provider:'office_llm',model:'gpt-6-luna'}));
    expect(save).not.toHaveBeenCalled();
});

it('keeps the model field hidden on a server without model selection', async () => {
    vi.mocked(axios.get).mockResolvedValue({data:{enabled:false,provider:null,providers:['office_llm']}});
    render(<MemoryRouter><ConfirmDialogProvider><AssistantSettings onClose={vi.fn()} onSave={vi.fn()}/></ConfirmDialogProvider></MemoryRouter>);
    await screen.findByRole('combobox', {name: /text provider/i});
    expect(screen.queryByRole('combobox', {name: /^model/i})).toBeNull();
});

it('says when the saved model needs an engine restart that waits for calls', async () => {
    vi.mocked(axios.get).mockImplementation(async path => ({data: path === '/api/assistant/models'
        ? {provider:'groq_llm',source:'vendor',error:null,models:[{id:'llama-4',tools:true}]}
        : path === '/api/assistant/gate' ? {open:false,provider:'groq_llm',model:'x',qualification:'c'.repeat(64),last_run:null}
        : {enabled:true,provider:'groq_llm',providers:['groq_llm'],model:'x',model_override:false}}));
    vi.mocked(axios.put).mockResolvedValue({data:{enabled:true,provider:'groq_llm',model:'llama-4',apply:{hot_reload:false,restart_required:true},
        restart:{required:true,started:false,waiting_for_calls:1}}});
    render(<MemoryRouter><ConfirmDialogProvider><AssistantSettings onClose={vi.fn()} onSave={vi.fn()}/></ConfirmDialogProvider></MemoryRouter>);
    await screen.findByRole('option', {name: 'llama-4'});
    fireEvent.change(screen.getByRole('combobox', {name: /^model/i}), {target: {value: 'llama-4'}});
    fireEvent.click(screen.getByRole('button', {name: 'Save Changes'}));
    fireEvent.click(await screen.findByRole('button', {name: 'Allow provider'}));
    expect(await screen.findByText('Waiting for 1 call to finish')).toBeVisible();
    expect(screen.getByRole('button', {name: 'Retry'})).toBeVisible();
});
