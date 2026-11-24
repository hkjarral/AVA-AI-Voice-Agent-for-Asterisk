// @vitest-environment jsdom
import { fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import axios from 'axios';
import RawYamlPage from './RawYamlPage';

vi.mock('axios', () => ({ default: { post: vi.fn() } }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn(async()=>true) }) }));
vi.mock('../../utils/configCache', () => ({
    getCachedConfig: () => ({content: 'providers: {}'}),
    loadConfigYaml: async () => ({content: 'providers: {}'}),
}));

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

it('asks for account restore reauthentication only after a protected ZIP challenge',async()=>{
    const reauth={response:{status:401,headers:{'x-ava-reauthentication':'required'}}};
    const post=vi.mocked(axios.post);post.mockReset();post.mockRejectedValueOnce(reauth).mockRejectedValueOnce(reauth).mockResolvedValueOnce({data:{success:true}});
    const {container}=render(<RawYamlPage/>);const file=new File(['fixture'],'protected.zip',{type:'application/zip'});
    fireEvent.change(container.querySelector('input[type=file]')!,{target:{files:[file]}});
    const dialog=within(await screen.findByRole('dialog',{name:'Restore operator accounts'}));
    expect((post.mock.calls[0][1] as FormData).has('password')).toBe(false);
    for (const value of ['incorrect-fixture','correct-fixture']) {
        fireEvent.change(dialog.getByLabelText('Current password'),{target:{value}});fireEvent.click(dialog.getByRole('button',{name:'Restore accounts'}));
        if(value.startsWith('incorrect'))expect((await dialog.findByRole('alert')).textContent).toMatch(/incorrect/i);
    }
    await vi.waitFor(()=>expect(screen.queryByRole('dialog',{name:'Restore operator accounts'})).toBeNull());
    expect((post.mock.calls[post.mock.calls.length - 1][1] as FormData).get('password')).toBe('correct-fixture');
});

it('discloses confidential knowledge and distinguishes unavailable vault backups', async () => {
    const post = vi.mocked(axios.post);
    post.mockReset();
    post.mockRejectedValueOnce({response:{status:409, headers:{'x-ava-backup-error':'knowledge_unavailable'}}});
    render(<RawYamlPage/>);
    fireEvent.click(screen.getByRole('button',{name:'Export'}));
    const modal = within(await screen.findByRole('dialog'));
    expect(modal.getByText(/confidential business notes and folder order/i)).toBeTruthy();
    fireEvent.change(modal.getByLabelText(/current password/i),{target:{value:'synthetic-password'}});
    fireEvent.click(modal.getByRole('button',{name:'Download backup'}));
    expect((await modal.findByRole('alert')).textContent).toMatch(/knowledge vault/i);
});
