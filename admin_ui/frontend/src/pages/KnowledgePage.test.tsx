// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter, useLocation, createMemoryRouter, RouterProvider, Outlet } from 'react-router-dom';
import axios from 'axios';
import KnowledgePage from './KnowledgePage';
import { getActivity } from '../components/ui/notify';
import SettingsNavigationGuard from '../components/SettingsNavigationGuard';

vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: async () => true }) }));
vi.mock('axios', () => ({
    default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}));
const hash = 'a'.repeat(64);
const note = {
    path: 'Desk/Hours.md',
    title: 'Hours',
    source: 'Counter',
    effective: null,
    sha256: hash,
    warnings: ['Table has no header.'],
    text: '---\nsource: Counter\ncustom: preserve\n---\nOpen Friday.',
    recovered_copies: [],
};
const tree = { folders: ['Desk', 'General'], notes: [{ path: note.path, title: 'Hours', folder: 'Desk' }] };
function LocationProbe(){const location=useLocation();return <output data-testid="location">{location.pathname+location.search}</output>;}
const mount = (isAdmin = true, initial='/knowledge') =>
    render(
        <MemoryRouter initialEntries={[initial]}>
            <LocationProbe/>
            <KnowledgePage isAdmin={isAdmin} />
        </MemoryRouter>
    );
beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(axios.get).mockImplementation(async url => {
        if (url.endsWith('/tree')) return { data: tree };
        if (url.endsWith('/summary')) return {data:{notes:1,folders:2,imported_docs:3,index:{status:'ready',rebuilt_at:null,chunks:4},last_test:null,used_by:{agents:5,folders_in_scope:2}}};
        if (url.endsWith('/import-check')) return { data: { status: 'ready', message: 'Document import is ready.' } };
        if (url.endsWith('/vault-adoption')) return { data: { candidate: null } };
        if (url.endsWith('/api/agents')) return { data: [{ slug: 'desk', display_name: 'Desk agent' }] };
        if (url.includes('/notes/')) return { data: note };
        throw Error('unexpected fixture GET ' + url);
    });
});
describe('Knowledge workspace', () => {
    it('lists notes under each folder without an Open control and marks empty folders', async () => {
        mount();
        const list = within(await screen.findByRole('complementary', { name: 'Folders and notes' }));
        expect(await list.findByRole('button', { name: 'Hours' })).toBeTruthy();
        expect(list.queryByRole('button', { name: /^Open/ })).toBeNull();
        const general = list.getByRole('heading', { name: 'General' }).closest('section')!;
        expect(within(general).getByText('No notes in this folder')).toBeTruthy();
        const desk = list.getByRole('heading', { name: 'Desk' }).closest('section')!;
        expect(within(desk).queryByText('No notes in this folder')).toBeNull();
        expect(list.getByRole('button', { name: 'Move General up' })).toBeTruthy();
    });
    it('uses the shared shell width without a nested page maximum', async () => {
        const view = mount();
        await screen.findByRole('heading', {name:'Knowledge'});
        expect(view.container.querySelector('.max-w-7xl')).toBeNull();
    });
    it('saves a reviewed note through If-Match, preserving unedited front matter', async () => {
        vi.mocked(axios.put).mockResolvedValue({ data: { revision: 7, sha256: hash } });
        mount();
        fireEvent.click(await screen.findByRole('button', { name: 'Hours' }));
        expect(await screen.findByText('Table has no header.')).toBeTruthy();
        fireEvent.change(screen.getByLabelText('Markdown'), { target: { value: 'Open Monday.' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        await waitFor(() =>
            expect(axios.put).toHaveBeenCalledWith(
                '/api/knowledge/notes/Desk/Hours.md',
                { text: '---\nsource: Counter\ncustom: preserve\n---\nOpen Monday.' },
                { headers: { 'If-Match': '"' + hash + '"' } }
            )
        );
    });
    it('retains the draft and displays the competing disk version', async () => {
        vi.mocked(axios.put).mockRejectedValue({
            response: {
                status: 409,
                data: {
                    detail: {
                        code: 'changed_on_disk',
                        current_text: 'Outside edit',
                        current_sha256: 'b'.repeat(64),
                    },
                },
            },
        });
        mount();
        fireEvent.click(await screen.findByRole('button', { name: 'Hours' }));
        fireEvent.change(await screen.findByLabelText('Markdown'), { target: { value: 'My unsaved edit' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        expect(await screen.findByText('Outside edit')).toBeTruthy();
        expect(screen.getByText(/compare it with the saved version below/i)).toBeTruthy();
        expect(screen.getByLabelText('Markdown')).toHaveProperty('value', 'My unsaved edit');
    });
    it('allows viewer inspection and posts only the selected scope', async () => {
        const hit = {
            text: 'Open on Friday',
            source: 'Counter',
            note: note.path,
            section: 'Hours',
            effective: '2026-01-01',
            score: 0.92,
        };
        vi.mocked(axios.post).mockResolvedValue({
            data: {
                status: 'ok',
                match_threshold: 0.55,
                companion_floor: 0.38,
                passages: [hit],
                considered: [
                    {
                        hit: { ...hit, source: 'Closed desk', score: 0.12 },
                        passed: false,
                        reason: 'below_threshold',
                    },
                ],
            },
        });
        mount(false);
        await screen.findByRole('button', { name: 'Hours' });
        expect(screen.queryByRole('button', { name: '+ New note' })).toBeNull();
        expect(screen.queryByLabelText('Upload a file')).toBeNull();
        fireEvent.click(screen.getByRole('tab',{name:'Test a question'}));
        fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'When is the desk open?' } });
        fireEvent.click(screen.getByRole('button', { name: 'Test question' }));
        expect(await screen.findByText('Open on Friday')).toBeTruthy();
        expect(axios.post).toHaveBeenCalledWith('/api/knowledge/test-question', {
            question: 'When is the desk open?',
            folders: ['Desk', 'General'],
        });
        expect(screen.getByText(/below threshold/i)).toBeTruthy();
        expect(vi.mocked(axios.get).mock.calls.some(([p]) => p.endsWith('/vault-adoption'))).toBe(false);
    });
    it('holds an uploaded document in preview until the edited material is accepted', async () => {
        const file = new File(['fixture'], 'prices.pdf', { type: 'application/pdf' });
        vi.mocked(axios.post)
            .mockResolvedValueOnce({
                data: {
                    id: 'abc',
                    filename: 'prices.pdf',
                    status: 'ok',
                    kind: 'pdf',
                    markdown: '## Page 1\nPrice 42',
                    warnings: ['Check page 1.'],
                },
            })
            .mockResolvedValueOnce({ data: { path: 'Desk/Prices.md', revision: 8 } });
        mount();
        fireEvent.click(await screen.findByRole('tab',{name:'Import a document'}));
        fireEvent.click(await screen.findByRole('tab',{name:'Import a document'}));
    fireEvent.change(await screen.findByLabelText('Upload a file'), { target: { files: [file] } });
        fireEvent.click(screen.getByRole('button',{name:'Upload'}));
        const preview = within(await screen.findByRole('region', { name: 'Upload preview' }));
        expect(preview.getByText('Check page 1.')).toBeTruthy();
        expect(screen.queryByRole('button', { name: 'prices' })).toBeNull();
        fireEvent.change(preview.getByLabelText('Title'), { target: { value: 'Prices' } });
        fireEvent.change(preview.getByLabelText('Folder'), { target: { value: 'Desk' } });
        fireEvent.change(preview.getByLabelText('Source label'), { target: { value: 'Counter' } });
        fireEvent.click(preview.getByRole('button', { name: 'Accept note' }));
        await waitFor(() =>
            expect(axios.post).toHaveBeenLastCalledWith('/api/knowledge/uploads/abc/accept', {
                title: 'Prices',
                folder: 'Desk',
                source: 'Counter',
                effective: null,
                text: '## Page 1\nPrice 42',
            })
        );
    });
});

it('posts a new note with the reviewed metadata and retains the scope on folder reorder', async () => {
    vi.mocked(axios.post).mockResolvedValue({ data: { path: 'Desk/New.md', sha256: hash, revision: 9 } });
    vi.mocked(axios.put).mockResolvedValue({ data: {} });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Move Desk down' }));
    await waitFor(() =>
        expect(axios.put).toHaveBeenCalledWith('/api/knowledge/folder-order', {
            folders: ['General', 'Desk'],
        })
    );
    fireEvent.click(screen.getByRole('button', { name: '+ New note' }));
    const editor = within(await screen.findByRole('region', { name: 'Note editor' }));
    fireEvent.change(editor.getByLabelText('Title'), { target: { value: 'New' } });
    fireEvent.change(editor.getByLabelText('Folder'), { target: { value: 'Desk' } });
    fireEvent.change(editor.getByLabelText('Source label'), { target: { value: 'Price guide' } });
    fireEvent.change(editor.getByLabelText('Effective date'), { target: { value: '2026-11-01' } });
    fireEvent.change(editor.getByLabelText('Markdown'), { target: { value: 'price list' } });
    fireEvent.click(editor.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() =>
        expect(axios.post).toHaveBeenCalledWith('/api/knowledge/notes', {
            path: 'Desk/New.md',
            text: '---\nsource: "Price guide"\neffective: "2026-11-01"\n---\nprice list',
        })
    );
});

it('keeps note renames separate from unsaved body edits and preserves the quoted version', async () => {
    vi.mocked(axios.patch).mockResolvedValue({ data: { path: 'Desk/Price.md' } });
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Hours' }));
    const editor = within(await screen.findByRole('region', { name: 'Note editor' }));
    fireEvent.click(editor.getByText('Manage note'));
    fireEvent.change(editor.getByLabelText('New title'), { target: { value: 'Price' } });
    fireEvent.change(editor.getByLabelText('Markdown'), { target: { value: 'unsaved' } });
    expect(editor.getByRole('button', { name: 'Rename note' })).toHaveProperty('disabled', true);
    fireEvent.click(editor.getByRole('button', { name: 'Reset' }));
    fireEvent.click(editor.getByRole('button', { name: 'Rename note' }));
    await waitFor(() =>
        expect(axios.patch).toHaveBeenCalledWith(
            '/api/knowledge/notes/Desk/Hours.md',
            { new_path: 'Desk/Price.md' },
            { headers: { 'If-Match': '"' + hash + '"' } }
        )
    );
});

it('shows the current mounted note count and uses only the confirmed adoption proof', async () => {
    vi.mocked(axios.get).mockImplementation(async url => {
        if (url.endsWith('/tree')) throw Error('unavailable');
        if (url.endsWith('/vault-adoption'))
            return { data: { candidate: { note_count: 2, proof: 'bound-proof' } } };
        throw Error('unexpected');
    });
    vi.mocked(axios.post).mockResolvedValue({ data: { revision: 11, external_revisions: null } });
    mount();
    fireEvent.click(await screen.findByRole('tab',{name:'Recovery (host administrator)'}));
    expect(await screen.findByText(/different folder with 2 notes/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Use this folder as the knowledge vault' }));
    await waitFor(() =>
        expect(axios.post).toHaveBeenCalledWith('/api/knowledge/vault-adoption', { proof: 'bound-proof' })
    );
    // The adoption result is a recorded toast, not a line inserted under the tabs.
    const result = await screen.findByText(/notes are still being prepared for search/);
    expect(result.closest('[role="status"]')?.getAttribute('aria-live')).toBe('polite');
    expect(getActivity().entries[0]?.message).toMatch(/notes are still being prepared for search/);
});

it('shows refusal and discards only the pending upload', async () => {
    vi.mocked(axios.post).mockResolvedValueOnce({
        data: {
            id: 'bad',
            filename: 'scan.pdf',
            status: 'refused',
            markdown: '',
            warnings: [],
            refusal: 'No selectable text.',
        },
    });
    vi.mocked(axios.delete).mockResolvedValue({ data: null });
    mount();
    fireEvent.click(await screen.findByRole('tab',{name:'Import a document'}));
        fireEvent.click(await screen.findByRole('tab',{name:'Import a document'}));
    fireEvent.change(await screen.findByLabelText('Upload a file'), {
        target: { files: [new File(['fixture'], 'scan.pdf')] },
    });
    fireEvent.click(screen.getByRole('button',{name:'Upload'}));
    expect(await screen.findByText(/No selectable text/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Accept note' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    await waitFor(() => expect(axios.delete).toHaveBeenCalledWith('/api/knowledge/uploads/bad'));
});

it('renders summary cards without inventing a measured test score',async()=>{
    mount(false);
    const notes=await screen.findByRole('region',{name:'Notes'});
    await waitFor(()=>expect(notes.textContent).toContain('3Imported docs'));
    expect(screen.getByRole('region',{name:'Used by'}).textContent).toContain('5Agents');
    expect(document.querySelector('[data-readiness]')?.textContent).toContain('Last test not measured yet');
    expect(screen.getByText('Not measured yet')).toBeTruthy();
    expect(screen.queryByText(/87 of 99/)).toBeNull();
    expect(screen.queryByText('Core configuration')).toBeNull();
    expect(screen.queryAllByRole('button',{name:'Show help'})).toHaveLength(0);
});

it('uses an Agent grant without also supplying a folder list', async () => {
    vi.mocked(axios.post).mockResolvedValue({
        data: {
            status: 'no_match',
            match_threshold: 0.55,
            companion_floor: 0.38,
            passages: [],
            considered: [],
        },
    });
    mount(false);
    fireEvent.click(await screen.findByRole('tab',{name:'Test a question'}));
    await screen.findByRole('option', { name: 'Desk agent' });
    fireEvent.change(screen.getByLabelText('Search as'), { target: { value: 'desk' } });
    fireEvent.change(screen.getByLabelText('Question'), { target: { value: 'Policy?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Test question' }));
    expect(await screen.findByText(/add the words callers use to the note’s aliases/i)).toBeTruthy();
    await waitFor(() =>
        expect(axios.post).toHaveBeenCalledWith('/api/knowledge/test-question', {
            question: 'Policy?',
            agent: 'desk',
        })
    );
});

it('keeps recovery concise and links to the restore guide',async()=>{
    mount();
    fireEvent.click(await screen.findByRole('tab',{name:'Recovery (host administrator)'}));
    expect(screen.getByRole('link',{name:'Open the restore guide'}).getAttribute('href')).toContain('docs/knowledge-restore.md');
    expect(screen.getByText('Keep backups and restored notes private.')).toBeTruthy();
    expect(document.querySelector('pre')).toBeNull();
});

it('explains why a hosted Agent cannot answer from assigned notes', async () => {
    vi.mocked(axios.post).mockResolvedValue({data: {
        status: 'inactive', reason: 'hosted_prompt_required', passages: [], considered: [],
    }});
    mount(false);
    fireEvent.click(await screen.findByRole('tab',{name:'Test a question'}));
    await screen.findByRole('option', {name: 'Desk agent'});
    fireEvent.change(screen.getByLabelText('Search as'), {target: {value: 'desk'}});
    fireEvent.change(screen.getByLabelText('Question'), {target: {value: 'Policy?'}});
    fireEvent.click(screen.getByRole('button', {name: 'Test question'}));
    expect(await screen.findByText(/Knowledge is not active for this Agent/i)).toBeTruthy();
    expect(screen.getByText(/local prompt/i)).toBeTruthy();
    expect(screen.queryByText('No matching passages.')).toBeNull();
});
it('syncs all four tabs with the URL',async()=>{
    mount();
    for(const name of ['Import a document','Test a question','Recovery (host administrator)','Notes']) {
        const tab=await screen.findByRole('tab',{name});fireEvent.click(tab);
        expect(tab.getAttribute('aria-selected')).toBe('true');
        const expected={'Notes':'notes','Import a document':'import','Test a question':'test','Recovery (host administrator)':'recovery'}[name];
        expect(screen.getByTestId('location').textContent).toBe('/knowledge?tab='+expected);
    }
});

it('loads a note directly from its folder path and links back to knowledge',async()=>{
    mount(true,'/knowledge/note/Desk/Hours.md');
    expect(await screen.findByLabelText('Markdown')).toHaveProperty('value','Open Friday.');
    expect(screen.getByRole('link',{name:'Back to knowledge'})).toBeTruthy();
    expect(screen.getByText('Saved notes are searchable after the index rebuilds.')).toBeTruthy();
    expect(screen.queryByRole('tab',{name:'Import a document'})).toBeNull();
});
it('keeps a selected import file when switching tabs',async()=>{
    mount();
    fireEvent.click(await screen.findByRole('tab',{name:'Import a document'}));
    const picker=await screen.findByLabelText('Upload a file');
    fireEvent.change(picker,{target:{files:[new File(['sample'],'sample.txt')]}});
    fireEvent.click(screen.getByRole('tab',{name:'Notes'}));
    fireEvent.click(screen.getByRole('tab',{name:'Import a document'}));
    expect(screen.getByRole('button',{name:'Upload'})).toHaveProperty('disabled',false);
    expect(screen.getByLabelText('Upload a file')).toBe(picker);
});

it('finishes a new-note save before navigating through the settings guard',async()=>{
    vi.mocked(axios.post).mockResolvedValue({data:{path:'Desk/New.md',sha256:hash,revision:9}});
    const router=createMemoryRouter([{element:<><SettingsNavigationGuard/><Outlet/></>,children:[{path:'/knowledge/*',element:<KnowledgePage isAdmin/>}]}],{initialEntries:['/knowledge/note/new']});
    render(<RouterProvider router={router}/>);
    fireEvent.change(await screen.findByLabelText('Title'),{target:{value:'New'}});
    fireEvent.change(screen.getByLabelText('Folder'),{target:{value:'Desk'}});
    fireEvent.change(screen.getByLabelText('Markdown'),{target:{value:'Saved body'}});
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await waitFor(()=>expect(router.state.location.pathname).toBe('/knowledge/note/Desk/New.md'));
});


it('rebuilds only on the administrator click, locks the pending action and refreshes counts after success', async () => {
    let complete!: (value: {data: object}) => void;
    vi.mocked(axios.post).mockImplementation(()=>new Promise(resolve=>{complete=resolve;}));
    mount();
    const button=await screen.findByRole('button',{name:'Rebuild index'});
    const summaryBefore=vi.mocked(axios.get).mock.calls.filter(([url])=>url==='/api/knowledge/summary').length;
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(button);
    expect(axios.post).toHaveBeenCalledExactlyOnceWith('/api/knowledge/rebuild');
    expect((button as HTMLButtonElement).disabled).toBe(true);
    expect(screen.getByText('Rebuilding the search index…')).toBeTruthy();
    complete({data:{}});
    expect(await screen.findByText('Index rebuilt.')).toBeTruthy();
    expect(getActivity().entries[0]).toMatchObject({kind:'success',message:'Index rebuilt.'});
    await waitFor(()=>expect(vi.mocked(axios.get).mock.calls.filter(([url])=>url==='/api/knowledge/summary').length).toBeGreaterThan(summaryBefore));
    expect((button as HTMLButtonElement).disabled).toBe(false);
});

it('does not offer index rebuild to a non-administrator', async () => {
    mount(false);
    const notes=await screen.findByRole('region',{name:'Notes'});
    await waitFor(()=>expect(notes.textContent).toContain('3Imported docs'));
    expect(screen.queryByRole('button',{name:'Rebuild index'})).toBeNull();
    expect(axios.post).not.toHaveBeenCalled();
});

it('renders the contracted last knowledge measurement and measured timestamp rather than a hardcoded score', async () => {
    const get=vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async(url,config)=>url.endsWith('/summary')?{data:{notes:1,folders:2,imported_docs:3,index:null,used_by:null,last_test:{measured_at:'2026-11-27T10:30:00Z',provider:'synthetic_llm',answerable:20,found:19,found_pct:95,unanswerable:4,unsupported:1,target_pct:90}}}:get(url,config));
    mount(false);
    const score=screen.getByRole('heading',{name:'Test score'}).closest('section')!;
    await waitFor(()=>expect(score.textContent).toContain('95%Found'));
    expect(score.textContent).toContain('1Unsupported facts');
    expect(score.textContent).toContain('20Answerable');
    expect(score.textContent).toContain('target 90%');
    expect(within(score).getByText('27 Nov 2026').getAttribute('datetime')).toBe('2026-11-27T10:30:00Z');
    expect(score.textContent).toContain('synthetic_llm');
    expect(screen.queryByText(/Not measured yet/)).toBeNull();
});
