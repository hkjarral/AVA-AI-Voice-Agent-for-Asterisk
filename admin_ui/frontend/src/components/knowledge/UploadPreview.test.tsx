// @vitest-environment jsdom
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import { beforeEach, expect, it, vi } from 'vitest';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';
import { UploadPreview } from './UploadPreview';

vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }));
beforeEach(() => vi.resetAllMocks());
const show = (onAccepted = vi.fn()) => render(
    <ConfirmDialogProvider><UploadPreview folders={['General']} onAccepted={onAccepted}/></ConfirmDialogProvider>
);
const file = () => new File(['Synthetic note text'], 'Synthetic.txt', { type: 'text/plain' });

it('keeps uploads disabled until isolation is ready and explains the manual path', async () => {
    vi.mocked(axios.get)
        .mockResolvedValueOnce({ data: { status: 'unavailable', message: 'This host cannot safely import files. Choose New note and paste the text.' } })
        .mockResolvedValueOnce({ data: { status: 'ready', message: 'Document import is ready.' } });
    show();
    const picker = screen.getByLabelText('Upload a file');
    const upload = screen.getByRole('button', { name: 'Upload' });
    expect(picker).toBeVisible();
    expect(upload).toBeDisabled();
    fireEvent.change(picker, { target: { files: [file()] } });
    expect(await screen.findByText(/This host cannot safely/)).toBeVisible();
    expect(upload).toBeDisabled();
    fireEvent.click(upload);
    expect(axios.post).not.toHaveBeenCalled();
    expect(screen.getByRole('link', { name: 'Import guide' })).toHaveAttribute('href', expect.stringContaining('knowledge-upload.md'));
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }));
    expect(upload).toBeDisabled();
    await screen.findByText('Document import is ready.');
    expect(upload).toBeEnabled();
    expect(axios.post).not.toHaveBeenCalled();
});

it('requires explicit Upload and labels editable converted content as Note text', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { status: 'ready', message: 'Document import is ready.' } });
    vi.mocked(axios.post).mockResolvedValue({ data: { id: 'fixture', filename: 'Synthetic.txt', status: 'ready', kind: 'text', markdown: 'Synthetic note text', warnings: [], refusal: null } });
    const accepted = vi.fn();
    show(accepted);
    await screen.findByText('Document import is ready.');
    fireEvent.change(screen.getByLabelText('Upload a file'), { target: { files: [file()] } });
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));
    const text = await screen.findByLabelText('Note text');
    expect(text).toHaveValue('Synthetic note text');
    fireEvent.change(text, { target: { value: 'Reviewed synthetic note' } });
    expect(text).toHaveValue('Reviewed synthetic note');
    expect(screen.queryByLabelText('Converted Markdown')).toBeNull();
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(accepted).not.toHaveBeenCalled();
});

it('keeps refused imports unaccepted and preserves the preview when discard is canceled', async () => {
    vi.mocked(axios.get).mockResolvedValue({ data: { status: 'ready', message: 'Document import is ready.' } });
    vi.mocked(axios.post).mockResolvedValue({ data: { id: 'refused-fixture', filename: 'Synthetic.txt', status: 'refused', kind: 'text', markdown: '', warnings: [], refusal: 'Use a document with selectable text.' } });
    const accepted = vi.fn();
    show(accepted);
    await screen.findByText('Document import is ready.');
    fireEvent.change(screen.getByLabelText('Upload a file'), { target: { files: [file()] } });
    fireEvent.click(screen.getByRole('button', { name: 'Upload' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('Use a document with selectable text.');
    expect(screen.queryByRole('button', { name: 'Accept note' })).toBeNull();
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }));
    const dialog = screen.getByRole('alertdialog');
    expect(dialog).toHaveTextContent('Nothing has been saved.');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('alertdialog')).toBeNull());
    expect(screen.getByRole('alert')).toHaveTextContent('Use a document with selectable text.');
    expect(axios.delete).not.toHaveBeenCalled();
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(accepted).not.toHaveBeenCalled();
});
