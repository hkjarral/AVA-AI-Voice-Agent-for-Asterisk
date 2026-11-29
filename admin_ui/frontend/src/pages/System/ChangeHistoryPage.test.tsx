// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import ChangeHistoryPage from './ChangeHistoryPage';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn() } }));
const get = vi.mocked(axios.get);
const row = {
    rev: 18, ts: '2026-03-11T12:15:00Z', actor_id: 'operator', actor_type: 'user',
    approved_by: null, target: 'agent:reception', summary: 'Updated the reception greeting',
    state: 'committed', has_secret_change: false, undo_of: null,
};
const open = (path = '/changes') => render(<MemoryRouter initialEntries={[path]}><ChangeHistoryPage /></MemoryRouter>);
const page = (revisions = [row], next_before: number | null = null) => ({ data: { revisions, next_before } });

beforeEach(() => { get.mockReset(); vi.mocked(axios.post).mockReset(); });
afterEach(cleanup);

describe('Change History', () => {
    it('shows the time, actor, target and summary and opens a redacted field diff', async () => {
        get.mockImplementation(async url => url === '/api/changes/18' ? { data: {
            ...row, has_secret_change: true, changes: [
                { path: 'greeting', before: 'Good morning', after: 'Hello' },
                { path: 'api_key', before: { secret: true }, after: 'hidden-opposite-value' },
                { path: 'language', before: { missing: true }, after: 'English' },
            ],
        } } : page());
        open();
        const entry = await screen.findByRole('row', { name: /Updated the reception greeting/ });
        expect(within(entry).getByText('operator')).toBeVisible();
        expect(within(entry).getByText('agent:reception')).toBeVisible();
        expect(entry.querySelector('time')).toHaveAttribute('datetime', row.ts);
        await userEvent.click(within(entry).getByRole('link', { name: 'View revision 18' }));
        const detail = await screen.findByRole('region', { name: 'Revision 18' });
        expect(within(detail).getByText('Good morning')).toBeVisible();
        expect(within(detail).getByText('Hello')).toBeVisible();
        expect(within(detail).getByText('Changed', { exact: true })).toBeVisible();
        expect(within(detail).getByText('Not set')).toBeVisible();
        expect(within(detail).getByText(/previous secret value/i)).toBeVisible();
        expect(screen.queryByText('hidden-opposite-value')).not.toBeInTheDocument();
        expect(screen.queryByRole('button', { name: /undo/i })).not.toBeInTheDocument();
    });

    it.each([
        [{ state: 'pending' }, /still pending/i],
        [{ state: 'failed' }, /failed before it was committed/i],
        [{ actor_type: 'external' }, /changed outside AVA/i],
    ])('opens a linked revision outside the current list and explains undo eligibility', async (overrides, reason) => {
        get.mockImplementation(async url => url === '/api/changes/9'
            ? { data: { ...row, rev: 9, ...overrides, changes: [] } } : page([]));
        open('/changes?rev=9');
        expect(await screen.findByText(reason)).toBeVisible();
        expect(screen.getByRole('region', { name: 'Revision 9' })).toBeVisible();
    });

    it('uses the returned cursor and resets pagination when the status changes', async () => {
        get.mockResolvedValueOnce(page([row], 18)).mockResolvedValueOnce(page([{ ...row, rev: 15 }]))
            .mockResolvedValueOnce(page([]));
        open();
        await userEvent.click(await screen.findByRole('button', { name: 'Older revisions' }));
        expect(await screen.findByRole('link', { name: 'View revision 15' })).toBeVisible();
        expect(get.mock.calls[1][0]).toBe('/api/changes?limit=25&before=18');
        await userEvent.selectOptions(screen.getByRole('combobox', { name: 'Status' }), 'failed');
        expect(await screen.findByRole('heading', { name: 'No failed revisions' })).toBeVisible();
        expect(get.mock.calls[2][0]).toBe('/api/changes?limit=25&state=failed');
        expect(screen.queryByRole('button', { name: 'Newer revisions' })).not.toBeInTheDocument();
    });

    it('announces list loading and errors and retries the same read', async () => {
        let fail!: () => void;
        get.mockImplementationOnce(() => new Promise((_, reject) => { fail = () => reject(new Error()); }))
            .mockResolvedValueOnce(page([]));
        open();
        expect(screen.getByRole('status')).toHaveTextContent('Loading revisions');
        await waitFor(() => expect(fail).toBeDefined());
        fail();
        expect(await screen.findByRole('alert')).toHaveTextContent('Could not load change history');
        await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
        expect(await screen.findByRole('heading', { name: 'No revisions yet' })).toBeVisible();
    });
});

it('keeps a readable error on a malformed history response', async () => {
    get.mockResolvedValue({ data: '<html>synthetic fallback</html>' });
    open();
    expect(await screen.findByRole('alert')).toHaveTextContent('Could not load change history.');
});


it('undoes a grouped edit and navigates to the committed reversal', async () => {
    const change = {path:'greeting',before:'Hi',after:'Hello'};
    get.mockImplementation(async url => {
        if (url === '/api/changes/18') return {data:{...row,changes:[change],group:[{rev:18,target:'agent:reception'},{rev:19,target:'yaml'}]}};
        if (url === '/api/changes/20') return {data:{...row,rev:20,summary:'Undo of revision 18',undo_of:18,changes:[change]}};
        return page();
    });
    vi.mocked(axios.post).mockResolvedValue({data:{ok:true,new_rev:20,conflicts:[],reason:null}});
    open('/changes?rev=18');
    expect(await screen.findByText(/19.*yaml/)).toBeVisible();
    await userEvent.click(screen.getByRole('button',{name:'Undo 2 revisions'}));
    expect(axios.post).toHaveBeenCalledWith('/api/changes/18/undo');
    expect(await screen.findByRole('heading',{name:'Revision 20'})).toBeVisible();
    expect(screen.getByRole('status', {name:'Undo result'})).toHaveTextContent(/revision 20/i);
});

it('keeps the revision open and identifies conflicting fields, who and when',async () => {
    get.mockImplementation(async url => url === '/api/changes/18' ? {data:{...row,changes:[{path:'voice',before:'a',after:'b'}]}} : page());
    vi.mocked(axios.post).mockRejectedValue({response:{status:409,data:{reason:'One or more fields changed after this revision.',
        conflicts:[{path:'voice',target:'agent:reception',current:'new voice',expected:'b',actor_id:'Bob',ts:row.ts,rev:21}]}}});
    open('/changes?rev=18');
    await userEvent.click(await screen.findByRole('button',{name:'Undo revision'}));
    const alert=await screen.findByRole('alert');
    expect(within(alert).getByText('voice')).toBeVisible();
    expect(within(alert).getByText('Bob')).toBeVisible();
    expect(alert.querySelector('time')).toHaveAttribute('datetime',row.ts);
    expect(within(alert).getByText('new voice')).toBeVisible();
    expect(screen.getByRole('region',{name:'Revision 18'})).toBeVisible();
});

it('wraps uninterrupted conflict paths and values without cutting off the information',async()=>{
    const path='providers.'+'desk'.repeat(60)+'.model';
    const expected='original_'.repeat(35), current='replacement_'.repeat(35);
    get.mockImplementation(async url => url === '/api/changes/18' ? {data:{...row,changes:[{path:'voice',before:'a',after:'b'}]}} : page());
    vi.mocked(axios.post).mockRejectedValue({response:{status:409,data:{reason:'Field changed',
        conflicts:[{path,target:'yaml',expected,current}]}}});
    open('/changes?rev=18');
    await userEvent.click(await screen.findByRole('button',{name:'Undo revision'}));
    const conflict=await screen.findByRole('alert');
    expect(conflict).toHaveClass('[overflow-wrap:anywhere]');
    expect(within(conflict).getByText(path)).toBeVisible();
    expect(within(conflict).getByText(expected).closest('dl')).toHaveClass('grid-cols-[auto_minmax(0,1fr)]');
    expect(within(conflict).getByText(current)).toBeVisible();
});

it('explains formatting-only revisions without submitting an undo',async()=>{
    get.mockImplementation(async url => url === '/api/changes/18' ? {data:{...row,changes:[],undo_blocked_reason:'No field changes are available to undo.'}} : page());
    open('/changes?rev=18');
    expect(await screen.findByText('No field changes are available to undo.')).toBeVisible();
    expect(screen.queryByRole('button',{name:/undo/i})).not.toBeInTheDocument();
});

it('submits once, and a response for a closed detail cannot navigate back into it', async () => {
    let finish!: (value: unknown) => void;
    vi.mocked(axios.post).mockImplementation(() => new Promise(resolve => { finish = resolve; }));
    get.mockImplementation(async url => url === '/api/changes/18' ? {data:{...row,changes:[{path:'voice',before:'a',after:'b'}]}} : page());
    open('/changes?rev=18');
    const button = await screen.findByRole('button',{name:'Undo revision'});
    await userEvent.dblClick(button);
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('button',{name:'Undoing…'})).toBeDisabled();
    await userEvent.click(screen.getByRole('link',{name:'Close details'}));
    finish({data:{ok:true,new_rev:20}});
    await new Promise(resolve => setTimeout(resolve,0));
    expect(screen.queryByRole('region',{name:'Revision 20'})).not.toBeInTheDocument();
});

it('shows the save-time recommendation without querying current service state', async () => {
    get.mockImplementation(async url => url === '/api/changes/18' ? {data: {
        ...row, target: 'yaml', changes: [{path: 'barge_in.enabled', before: false, after: true}],
        apply_steps: [{service: 'ai_engine', method: 'hot_reload', endpoint: '/api/system/containers/ai_engine/reload'}],
    }} : page());
    open('/changes?rev=18');
    const recommendation = await screen.findByRole('region', {name: 'Recommended when saved'});
    expect(within(recommendation).getByRole('listitem')).toHaveTextContent('ai_engine (hot_reload)');
    expect(get.mock.calls.map(([url]) => url).every(url => url.startsWith('/api/changes'))).toBe(true);
    expect(axios.post).not.toHaveBeenCalled();
});

it('keeps recent revisions visible while a background refresh fails and retries in place', async()=>{
    const {QueryContext, QueryStore} = await import('../../lib/query');
    const store = new QueryStore();
    get.mockResolvedValueOnce(page([row])).mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce(page([row]));
    const mount=()=>render(<QueryContext.Provider value={store}><MemoryRouter><ChangeHistoryPage/></MemoryRouter></QueryContext.Provider>);
    const first=mount();
    await screen.findByRole('link',{name:`View revision ${row.rev}`});
    first.unmount();
    mount();
    expect(screen.getByRole('link',{name:`View revision ${row.rev}`})).toBeVisible();
    const retry=await screen.findByRole('button',{name:'Retry'});
    expect(screen.getByRole('link',{name:`View revision ${row.rev}`})).toBeVisible();
    await userEvent.click(retry);
    await waitFor(()=>expect(screen.queryByRole('alert')).toBeNull());
});

it('badges verified recovery identity only, including historical identical display names',async()=>{
    get.mockResolvedValue({data:{next_before:null,revisions:[{...row,actor_id:'admin',actor_principal_id:'recovery'}, {...row,rev:19,actor_id:'admin',actor_principal_id:'1234'}, {...row,rev:20,actor_id:'admin'}]}});
    open();expect(await screen.findAllByText('admin')).toHaveLength(3);expect(screen.getAllByText('Recovery administrator')).toHaveLength(1);
});

it('opens Asterisk setup for a PBX revision without offering a field undo', async () => {
    const pbxRow = { ...row, target: 'pbx_setup', summary: 'Asterisk setup applied' };
    get.mockImplementation(async url => url === '/api/changes/18' ? { data: {
        ...pbxRow, changes: [], undo_link: '/asterisk#pbx-setup', undo_blocked_reason: 'Review this change in Asterisk setup.',
    } } : page([pbxRow]));
    open('/changes?rev=18');
    expect(await screen.findByRole('link', {name:'Review Asterisk setup'})).toHaveAttribute('href','/asterisk#pbx-setup');
    expect(screen.queryByRole('button', {name:'Undo revision'})).not.toBeInTheDocument();
});

it('renders the page header with the last change, revision count and status filter', async () => {
    get.mockResolvedValue(page());
    open();
    expect(screen.getByRole('heading', { level: 1, name: 'Change history' })).toBeVisible();
    const readiness = await waitFor(() => {
        const node = document.querySelector('[data-readiness]');
        expect(node).toHaveTextContent('1 revision');
        return node!;
    });
    expect(readiness).toHaveTextContent('Last change 11 Mar 2026');
    expect(readiness.textContent).not.toMatch(/\d{4}-\d{2}-\d{2}T/);
    expect(within(document.querySelector('[data-page-title-row]') as HTMLElement).getByRole('combobox', { name: 'Status' })).toBeVisible();
});
