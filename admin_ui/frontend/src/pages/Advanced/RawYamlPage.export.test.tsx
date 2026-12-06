// @vitest-environment jsdom
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { toast } from 'sonner';
import RawYamlPage from './RawYamlPage';

vi.mock('axios', () => ({ default: { post: vi.fn(), get:vi.fn(async()=>({data:{present:false,note_count:0,total_bytes:0,max_bytes:67108864,max_notes:5000,over_limit:false}})) } }));
vi.mock('sonner', () => ({ toast: {success: vi.fn(), warning: vi.fn(), error: vi.fn()} }));
vi.mock('@monaco-editor/react', () => ({ default: () => null }));
vi.mock('../../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: vi.fn(async()=>true) }) }));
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

it('puts the backup and restore procedure next to the archive controls', async()=>{
    render(<RawYamlPage/>);
    const guide=screen.getByText('Back up or restore configuration',{selector:'summary'}).closest('details')!;
    expect(guide.querySelectorAll('ol > li').length).toBeGreaterThanOrEqual(7);
    for(const term of ['Download backup','offline','Restore accounts','Change History','host recovery login'])
        expect(guide.textContent).toContain(term);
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

it('shows the vault size before download and allows explicit omission above the limit',async()=>{
    vi.mocked(axios.get).mockResolvedValueOnce({data:{present:true,note_count:5,total_bytes:75*1024*1024,
        max_bytes:64*1024*1024,max_notes:5000,over_limit:true}});
    vi.mocked(axios.post).mockRejectedValueOnce({response:{status:401}});
    render(<RawYamlPage/>);
    fireEvent.click(screen.getByRole('button',{name:'Export'}));
    const modal=within(await screen.findByRole('dialog'));
    expect(await modal.findByText(/5 Markdown files.*75 MiB/i)).toBeTruthy();
    fireEvent.change(modal.getByLabelText(/current password/i),{target:{value:'synthetic'}});
    expect(modal.getByRole('button',{name:'Download backup'})).toHaveProperty('disabled',true);
    fireEvent.click(modal.getByLabelText('Include knowledge notes and folder order'));
    fireEvent.click(modal.getByRole('button',{name:'Download backup'}));
    await vi.waitFor(()=>expect(axios.post).toHaveBeenCalledWith('/api/config/export',{password:'synthetic'},
        {params:{include_secrets:false,include_knowledge:false},responseType:'blob'}));
});

it('shows the knowledge recovery handoff after configuration import',async()=>{
    vi.mocked(axios.post).mockResolvedValueOnce({data:{success:true,message:'Installed vault preserved.',knowledge_recovery:'/knowledge#restore'}});
    const {container}=render(<RawYamlPage/>);
    fireEvent.change(container.querySelector('input[type=file]')!,{target:{files:[new File(['fixture'],'conf.zip')]}});
    const link=await screen.findByRole('link',{name:'Knowledge recovery steps'});
    expect(link.getAttribute('href')).toBe('/knowledge#restore');
    expect(screen.getByText(/existing knowledge vault was preserved/i)).toBeTruthy();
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
