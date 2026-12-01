// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { toast } from 'sonner';
import RawYamlPage from './RawYamlPage';

vi.mock('axios', () => ({ default: { post: vi.fn() } }));
vi.mock('sonner', () => ({ toast: {success: vi.fn(), warning: vi.fn()} }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn() }) }));
vi.mock('../../utils/configCache', () => ({
    getCachedConfig: () => ({content: 'providers: {}'}),
    loadConfigYaml: async () => ({content: 'providers: {}'}),
}));

beforeEach(() => vi.clearAllMocks());

it('asks for the current password, shows a rejected entry inline and retries without losing the editor', async () => {
    const temporaryValue = crypto.randomUUID();
    const create = vi.fn(() => 'blob:fixture');
    vi.stubGlobal('URL', Object.assign(class {}, {createObjectURL: create, revokeObjectURL: vi.fn()}));
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
        vi.mocked(axios.post).mockRejectedValueOnce({response:{status:401}})
            .mockResolvedValueOnce({data: new Blob()});
        render(<RawYamlPage />);
        fireEvent.click(screen.getByRole('button', {name: 'Export'}));
        const modal = within(await screen.findByRole('dialog'));
        const input = modal.getByLabelText(/current password/i);
        expect(input.getAttribute('type')).toBe('password');
        expect(axios.post).not.toHaveBeenCalled();
        fireEvent.change(input, {target:{value: temporaryValue}});
        fireEvent.click(modal.getByRole('button', {name:'Download backup'}));
        expect((await modal.findByRole('alert')).textContent).toMatch(/password/i);
        expect(create).not.toHaveBeenCalled();
        fireEvent.change(input, {target:{value: temporaryValue}});
        fireEvent.click(modal.getByLabelText(/include.*env/i));
        fireEvent.click(modal.getByRole('button', {name:'Download backup'}));
        await vi.waitFor(() => expect(download).toHaveBeenCalledOnce());
        expect(axios.post).toHaveBeenLastCalledWith('/api/config/export', {password:temporaryValue},
            {params:{include_secrets:true}, responseType:'blob'});
        expect(screen.queryByRole('dialog')).toBeNull();
    } finally {
        download.mockRestore();
        vi.unstubAllGlobals();
    }
});

it.each(['absent', undefined])('warns rather than claiming Agents were backed up when status is %s', async status => {
    const create = vi.fn(() => 'blob:fixture');
    vi.stubGlobal('URL', Object.assign(class {}, {createObjectURL: create, revokeObjectURL: vi.fn()}));
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
        vi.mocked(axios.post).mockResolvedValueOnce({data: new Blob(), headers: status ? {'x-ava-agents-snapshot': status} : {}});
        render(<RawYamlPage />);
        fireEvent.click(screen.getByRole('button', {name: 'Export'}));
        const modal = within(await screen.findByRole('dialog'));
        fireEvent.change(modal.getByLabelText(/current password/i), {target:{value: crypto.randomUUID()}});
        fireEvent.click(modal.getByRole('button', {name: 'Download backup'}));
        await waitFor(() => {
            expect(download).toHaveBeenCalledOnce();
            expect(screen.queryByRole('dialog')).toBeNull();
            expect(toast.success).not.toHaveBeenCalled();
            expect(toast.warning).toHaveBeenCalledWith(expect.stringMatching(/Agents.*(not included|unavailable)/i));
        });
    } finally {
        download.mockRestore();
        vi.unstubAllGlobals();
    }
});

it('shows the snapshot failure inline without downloading, leaking details or claiming success, and can retry', async () => {
    const create = vi.fn(() => 'blob:fixture');
    vi.stubGlobal('URL', Object.assign(class {}, {createObjectURL: create, revokeObjectURL: vi.fn()}));
    const download = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    try {
        vi.mocked(axios.post).mockRejectedValueOnce({response:{status:503, headers:{'x-ava-agents-snapshot':'failed'}, data:new Blob(['private error fixture'])}})
            .mockResolvedValueOnce({data: new Blob(), headers:{'x-ava-agents-snapshot':'included'}});
        render(<RawYamlPage />);
        fireEvent.click(screen.getByRole('button', {name: 'Export'}));
        const modal = within(await screen.findByRole('dialog'));
        const input = modal.getByLabelText(/current password/i);
        fireEvent.change(input, {target:{value: crypto.randomUUID()}});
        fireEvent.click(modal.getByRole('button', {name: 'Download backup'}));
        expect((await modal.findByRole('alert')).textContent).toMatch(/Agents.*(failed|could not)/i);
        expect(screen.queryByText(/private error fixture/)).toBeNull();
        expect(create).not.toHaveBeenCalled();
        expect(toast.success).not.toHaveBeenCalled();
        expect((input as HTMLInputElement).value).toBe('');
        fireEvent.change(input, {target:{value: crypto.randomUUID()}});
        fireEvent.click(modal.getByRole('button', {name: 'Download backup'}));
        await vi.waitFor(() => expect(download).toHaveBeenCalledOnce());
        expect(toast.success).toHaveBeenCalledOnce();
        expect(screen.queryByRole('dialog')).toBeNull();
    } finally {
        download.mockRestore();
        vi.unstubAllGlobals();
    }
});
