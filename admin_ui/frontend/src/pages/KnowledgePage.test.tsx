// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import KnowledgePage from './KnowledgePage';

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
const mount = (isAdmin = true) =>
    render(
        <MemoryRouter>
            <KnowledgePage isAdmin={isAdmin} />
        </MemoryRouter>
    );
beforeEach(() => {
    vi.resetAllMocks();
    vi.mocked(axios.get).mockImplementation(async url => {
        if (url.endsWith('/tree')) return { data: tree };
        if (url.endsWith('/import-check')) return { data: { status: 'ready', message: 'Document import is ready.' } };
        if (url.endsWith('/vault-adoption')) return { data: { candidate: null } };
        if (url.endsWith('/api/agents')) return { data: [{ slug: 'desk', display_name: 'Desk agent' }] };
        if (url.includes('/notes/')) return { data: note };
        throw Error('unexpected fixture GET ' + url);
    });
});
describe('Knowledge workspace', () => {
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
        expect(screen.queryByRole('button', { name: 'New note' })).toBeNull();
        expect(screen.queryByLabelText('Upload a file')).toBeNull();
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
        fireEvent.change(await screen.findByLabelText('Upload a file'), { target: { files: [file] } });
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
    fireEvent.click(screen.getByRole('button', { name: 'New note' }));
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
    expect(await screen.findByText(/different folder with 2 notes/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Use this folder as the knowledge vault' }));
    await waitFor(() =>
        expect(axios.post).toHaveBeenCalledWith('/api/knowledge/vault-adoption', { proof: 'bound-proof' })
    );
    expect(await screen.findByText(/notes are still being prepared for search/, {selector:'p[role="status"]'})).toBeTruthy();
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
    fireEvent.change(await screen.findByLabelText('Upload a file'), {
        target: { files: [new File(['fixture'], 'scan.pdf')] },
    });
    expect(await screen.findByText(/No selectable text/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Accept note' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Discard upload' }));
    await waitFor(() => expect(axios.delete).toHaveBeenCalledWith('/api/knowledge/uploads/bad'));
});

it('shows the measured limits and a way to check local wording', async () => {
    mount(false);
    const inspector = await screen.findByRole('region', { name: 'Test a question' });
    const help = within(inspector).getByText(/87 of 99/);
    expect(help.closest('details:not([open])')).toBe(null);
    expect(help.textContent).toMatch(/below the 90% target/);
    expect(help.textContent).toMatch(/only provider measured/);
    expect(help.textContent).toMatch(/0 of 23/);
    expect(help.textContent).toMatch(/OpenAI/);
    expect(help.textContent).toMatch(/aliases/);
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

it('opens the bundled recovery instructions from the import result link',async()=>{
  window.location.hash='#restore';
  try {
    mount();
    expect(await screen.findByRole('heading',{name:'Restore knowledge from a configuration backup'})).toBeTruthy();
    expect(document.getElementById('restore')).toHaveProperty('open',true);
  } finally { window.location.hash=''; }
});

it('explains why a hosted Agent cannot answer from assigned notes', async () => {
    vi.mocked(axios.post).mockResolvedValue({data: {
        status: 'inactive', reason: 'hosted_prompt_required', passages: [], considered: [],
    }});
    mount(false);
    await screen.findByRole('option', {name: 'Desk agent'});
    fireEvent.change(screen.getByLabelText('Search as'), {target: {value: 'desk'}});
    fireEvent.change(screen.getByLabelText('Question'), {target: {value: 'Policy?'}});
    fireEvent.click(screen.getByRole('button', {name: 'Test question'}));
    expect(await screen.findByText(/Knowledge is not active for this Agent/i)).toBeTruthy();
    expect(screen.getByText(/local prompt/i)).toBeTruthy();
    expect(screen.queryByText('No matching passages.')).toBeNull();
});
it('displays numbered upload and restore instructions at each Knowledge entry',async()=>{
    mount();
    await screen.findByRole('button',{name:'Hours'});
    const upload=screen.getByText('How to import a document',{selector:'summary'}).closest('details')!;
    expect(upload.querySelectorAll('ol li').length).toBeGreaterThan(5);
    expect(upload.textContent).toContain('Accept note');
    const restore=document.querySelector('details#restore')!;
    expect(restore.querySelectorAll('ol li').length).toBeGreaterThan(5);
    expect(restore.textContent).toContain('Checked on');
});
