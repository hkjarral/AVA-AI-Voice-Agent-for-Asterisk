// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import axios from 'axios';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CallNotesPanel } from './CallNotesPanel';

vi.mock('axios');
const url = '/api/calls/record-1/notes';
const original = {
    id: 'n1', author: 'Alex', text: 'Check opening hours', follow_up: true, done: false,
    created_at: '2026-11-25T01:00:00Z', updated_at: '2026-11-25T01:00:00Z', can_edit: true, version: 1,
};

describe('Call notes for a named operator', () => {
    beforeEach(() => vi.resetAllMocks());

    it('adds a trimmed note and open follow-up, and marks it done or reopens it against the current version', async () => {
        vi.mocked(axios.get).mockResolvedValue({data:{notes:[]}});
        vi.mocked(axios.post).mockResolvedValue({data:{notes:[original]}});
        vi.mocked(axios.patch).mockResolvedValueOnce({data:{notes:[{...original, done:true, done_by:"Morgan", done_at:"2026-11-25T03:00:00Z", version:2}]}})
            .mockResolvedValueOnce({data:{notes:[{...original, version:3}]}});
        render(<CallNotesPanel recordId="record-1"/>);
        await screen.findByText('No notes on this call yet.');
        const input = screen.getByLabelText('New note');
        expect(input).toHaveAttribute('maxlength', '2000');
        fireEvent.change(input, {target:{value:'  '}});
        expect(screen.getByRole('button', {name:'Add note'})).toBeDisabled();
        fireEvent.change(input, {target:{value:'  Check opening hours  '}});
        fireEvent.change(screen.getByLabelText('Entry type'), {target:{value:'follow_up'}});
        fireEvent.click(screen.getByRole('button', {name:'Add note'}));
        expect(await screen.findByText('Open follow-up')).toBeVisible();
        expect(axios.post).toHaveBeenCalledWith(url,{text:original.text, kind:'follow_up', callback_number:null, due_at:null},expect.anything());
        expect(input).toHaveValue('');
        fireEvent.click(screen.getByRole('button', {name:'Mark done'}));
        expect(await screen.findByText('Follow-up complete')).toBeVisible();
        expect(screen.getByText(/Completed by Morgan/)).toBeVisible();
        expect(screen.getByText(/Completed by Morgan/).querySelector('time')).toHaveAttribute('datetime', '2026-11-25T03:00:00Z');
        expect(axios.patch).toHaveBeenCalledWith(url+'/n1',{done:true, expected_version:1},expect.anything());
        fireEvent.click(screen.getByRole('button', {name:'Reopen'}));
        expect(await screen.findByText('Open follow-up')).toBeVisible();
        expect(axios.patch).toHaveBeenCalledWith(url+'/n1',{done:false, expected_version:2},expect.anything());
    });

    it('stores a typed call-back request with an optional number and local due time', async () => {
        vi.mocked(axios.get).mockResolvedValue({data:{notes:[]}});
        const local='2026-11-26T10:30';
        const due = new Date(local).toISOString();
        const row = {...original, kind:'call_back', origin:'operator', callback_number:'+12025550110', due_at:due};
        vi.mocked(axios.post).mockResolvedValue({data:{notes:[row]}});
        render(<CallNotesPanel recordId="record-1"/>);
        await screen.findByText('No notes on this call yet.');
        fireEvent.change(screen.getByLabelText('Entry type'), {target:{value:'call_back'}});
        fireEvent.change(screen.getByLabelText('Callback number (optional)'), {target:{value:'+12025550110'}});
        fireEvent.change(screen.getByLabelText('Due time (optional)'), {target:{value:local}});
        fireEvent.change(screen.getByLabelText('New note'), {target:{value:original.text}});
        fireEvent.click(screen.getByRole('button', {name:'Add note'}));
        expect(await screen.findByText('Open call-back request')).toBeVisible();
        expect(screen.getByText('+12025550110')).toBeVisible();
        expect(screen.queryByRole('link')).toBeNull();
        expect(axios.post).toHaveBeenCalledWith(url,{text:original.text, kind:'call_back', callback_number:'+12025550110', due_at:due},expect.anything());
        fireEvent.click(screen.getByRole('button',{name:'Edit'}));
        expect(screen.getByLabelText('Due time (optional)')).toHaveValue(local);
        expect(screen.getByLabelText('Callback number (optional)')).toHaveValue('+12025550110');
        fireEvent.change(screen.getByLabelText('Entry type'), {target:{value:'note'}});
        expect(screen.queryByLabelText('Callback number (optional)')).toBeNull();
        expect(screen.queryByLabelText('Due time (optional)')).toBeNull();
    });

    it('displays text literally and provides edit controls only when Core permits', async () => {
        const text = '<a href="https://example.invalid">Private note</a>';
        vi.mocked(axios.get).mockResolvedValue({data:{notes:[{...original,text,can_edit:false}]}});
        render(<CallNotesPanel recordId="record-1"/>);
        expect(await screen.findByText(text)).toBeVisible();
        expect(screen.getByText('Alex')).toBeVisible();
        expect(screen.queryByRole('link')).toBeNull();
        expect(screen.queryByRole('button',{name:'Edit'})).toBeNull();
        expect(screen.queryByRole('button',{name:'Mark done'})).toBeNull();
    });

    it('keeps the draft on a stale edit and makes the operator review the refreshed version before saving', async () => {
        const latest = {...original, text:'Updated in chat', version:2};
        vi.mocked(axios.get).mockResolvedValueOnce({data:{notes:[original]}})
            .mockResolvedValueOnce({data:{notes:[latest]}});
        vi.mocked(axios.patch).mockRejectedValueOnce({response:{status:409}})
            .mockResolvedValueOnce({data:{notes:[{...latest,text:'My draft',version:3}]}});
        render(<CallNotesPanel recordId="record-1"/>);
        fireEvent.click(await screen.findByRole('button',{name:'Edit'}));
        const input = screen.getByLabelText('Edit note');
        fireEvent.change(input, {target:{value:'My draft'}});
        fireEvent.click(screen.getByRole('button',{name:'Save changes'}));
        expect(await screen.findByRole('alert')).toHaveTextContent('Refresh notes');
        expect(input).toHaveValue('My draft');
        expect(screen.getByRole('button',{name:'Save changes'})).toBeDisabled();
        fireEvent.click(screen.getByRole('button',{name:'Refresh notes'}));
        expect(await screen.findByText(latest.text)).toBeVisible();
        expect(input).toHaveValue('My draft');
        fireEvent.click(screen.getByRole('button',{name:'Save changes'}));
        expect(await screen.findByText('My draft')).toBeVisible();
        expect(axios.patch).toHaveBeenLastCalledWith(url+'/n1',
            {expected_version:2,text:'My draft',kind:'follow_up',callback_number:null,due_at:null},expect.anything());
    });

    it('distinguishes a full call from an edit conflict and keeps a draft while reloading the current count', async () => {
        const all = Array.from({length:100}, (_, i) => ({...original,id:String(i)}));
        vi.mocked(axios.get).mockResolvedValueOnce({data:{notes:[]}}).mockResolvedValueOnce({data:{notes:all}});
        vi.mocked(axios.post).mockRejectedValue({response:{status:409}});
        render(<CallNotesPanel recordId="record-1"/>);
        await screen.findByText('No notes on this call yet.');
        const input = screen.getByLabelText('New note');
        fireEvent.change(input, {target:{value:'Draft at the limit'}});
        fireEvent.click(screen.getByRole('button',{name:'Add note'}));
        expect(await screen.findByRole('alert')).toHaveTextContent('100 notes');
        fireEvent.click(screen.getByRole('button',{name:'Refresh notes'}));
        expect(await screen.findByText(/edit an existing note/i)).toBeVisible();
        expect(input).toHaveValue('Draft at the limit');
        expect(screen.getByRole('button',{name:'Add note'})).toBeDisabled();
        fireEvent.click(screen.getByRole('button',{name:'Clear draft'}));
        expect(screen.getAllByRole('button',{name:'Edit'})[0]).toBeEnabled();
    });

    it('removes private data and editing controls when the server revokes access', async () => {
        vi.mocked(axios.get).mockResolvedValue({data:{notes:[original]}});
        vi.mocked(axios.patch).mockRejectedValue({response:{status:403,data:{detail:'private diagnostic'}}});
        render(<CallNotesPanel recordId="record-1"/>);
        fireEvent.click(await screen.findByRole('button',{name:'Edit'}));
        fireEvent.change(screen.getByLabelText('Edit note'),{target:{value:'New draft'}});
        fireEvent.click(screen.getByRole('button',{name:'Save changes'}));
        expect(await screen.findByRole('alert')).toHaveTextContent(/permission/);
        expect(screen.queryByText(original.text)).toBeNull();
        expect(screen.queryByDisplayValue('New draft')).toBeNull();
        expect(screen.queryByText(/private diagnostic/)).toBeNull();
    });

    it('keeps errors and retry within the call and cancels the load when its detail closes', async () => {
        vi.mocked(axios.get).mockRejectedValueOnce({response:{status:503}})
            .mockResolvedValueOnce({data:{notes:[original]}});
        const {unmount} = render(<CallNotesPanel recordId="record-1"/>);
        const panel = screen.getByRole('region',{name:'Call notes'});
        expect(await within(panel).findByRole('alert')).toHaveTextContent('shared call history connection');
        fireEvent.click(await within(panel).findByRole('button',{name:'Refresh notes'}));
        expect(await within(panel).findByText(original.text)).toBeVisible();
        const reads = vi.mocked(axios.get).mock.calls;
        const signal = reads[reads.length - 1][1]?.signal;
        unmount();
        await waitFor(()=>expect(signal?.aborted).toBe(true));
    });
});
