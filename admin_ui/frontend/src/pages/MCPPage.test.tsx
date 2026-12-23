// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import axios from 'axios';
import yaml from 'js-yaml';
import MCPPage from './MCPPage';

const mocks = vi.hoisted(() => ({ load: vi.fn(), confirm: vi.fn() }));
vi.mock('../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: mocks.confirm }) }));
vi.mock('../utils/configCache', () => ({ getCachedConfig: () => null, loadConfigYaml: mocks.load }));
vi.mock('axios', () => ({ default: { get: vi.fn(), post: vi.fn(), isCancel: () => false } }));

beforeEach(() => {
    vi.clearAllMocks();
    mocks.load.mockResolvedValue({
        config: { mcp: { enabled: true, servers: { crm: { enabled: true, command: ['old-crm'], send_call_context: true, speak_field: 'say' } } } },
        yamlError: null,
    });
    mocks.confirm.mockResolvedValue(true);
    vi.mocked(axios.get).mockResolvedValue({ data: { enabled: true, servers: {} } });
    vi.mocked(axios.post).mockResolvedValue({ data: {} });
});

async function saveAndReadServer() {
    fireEvent.click(screen.getByRole('button', { name: 'Save Server' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/config/yaml', expect.anything()));
    const call = vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml');
    expect(call?.[1]).toMatchObject({ form_save: true });  // lets the server drop a stale send_call_context
    return (yaml.load((call?.[1] as { content: string }).content) as any).mcp.servers.crm;
}

describe('MCP server form', () => {
    it('keeps hidden fields when editing the same server', async () => {
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        const crm = await saveAndReadServer();
        expect(crm).toMatchObject({ command: ['old-crm'], send_call_context: true, speak_field: 'say' });
    });

    it('clears send_call_context and speak_field when the command changes', async () => {
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Command Executable'), { target: { value: 'new-crm' } });
        const crm = await saveAndReadServer();
        expect(crm).toMatchObject({ command: ['new-crm'] });
        expect(crm).not.toHaveProperty('send_call_context');
        expect(crm).not.toHaveProperty('speak_field');
    });

    it('clears send_call_context and speak_field when only the working directory changes', async () => {
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Working Directory (optional)'), { target: { value: '/srv/other' } });
        const crm = await saveAndReadServer();
        expect(crm).toMatchObject({ command: ['old-crm'], cwd: '/srv/other' });
        expect(crm).not.toHaveProperty('send_call_context');
        expect(crm).not.toHaveProperty('speak_field');
    });

    function useStoredServer(extra: Record<string, unknown>) {
        mocks.load.mockResolvedValue({
            config: { mcp: { enabled: true, servers: { crm: { enabled: true, command: ['old-crm'], send_call_context: true, speak_field: 'say', ...extra } } } },
            yamlError: null,
        });
    }

    it('clears send_call_context and speak_field when the launch environment changes', async () => {
        useStoredServer({ env: { PATH: '${OLD_PATH}' } });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Environment variable value 1'), { target: { value: '${NEW_PATH}' } });
        const crm = await saveAndReadServer();
        expect(crm).toMatchObject({ command: ['old-crm'], env: { PATH: '${NEW_PATH}' } });
        expect(crm).not.toHaveProperty('send_call_context');
        expect(crm).not.toHaveProperty('speak_field');
    });

    it('clears send_call_context and speak_field when an environment variable is added', async () => {
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.click(screen.getByRole('button', { name: /Add Env Var/ }));
        fireEvent.change(screen.getByLabelText('Environment variable name 1'), { target: { value: 'PATH' } });
        fireEvent.change(screen.getByLabelText('Environment variable value 1'), { target: { value: '${NEW_PATH}' } });
        const crm = await saveAndReadServer();
        expect(crm).toMatchObject({ env: { PATH: '${NEW_PATH}' } });
        expect(crm).not.toHaveProperty('send_call_context');
        expect(crm).not.toHaveProperty('speak_field');
    });

    it('clears send_call_context and speak_field when the stored working directory differs only by spaces', async () => {
        useStoredServer({ cwd: '/srv/crm ' });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        const crm = await saveAndReadServer();
        expect(crm).toMatchObject({ command: ['old-crm'], cwd: '/srv/crm' });
        expect(crm).not.toHaveProperty('send_call_context');
        expect(crm).not.toHaveProperty('speak_field');
    });

    it('keeps send_call_context when command, working directory and environment are unchanged', async () => {
        useStoredServer({ cwd: '/srv/crm', env: { PATH: '${CRM_PATH}', CRM_HOME: '${CRM_HOME}' } });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        const crm = await saveAndReadServer();
        expect(crm).toMatchObject({ cwd: '/srv/crm', env: { PATH: '${CRM_PATH}', CRM_HOME: '${CRM_HOME}' }, send_call_context: true });
    });

    it('does not carry hidden fields into a new server that reuses an ID', async () => {
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: /Add server/ }));
        fireEvent.change(screen.getByLabelText('Server ID'), { target: { value: 'crm' } });
        fireEvent.change(screen.getByLabelText('Command Executable'), { target: { value: 'new-crm' } });
        const crm = await saveAndReadServer();
        expect(crm.command).toEqual(['new-crm']);
        expect(crm).not.toHaveProperty('send_call_context');
        expect(crm).not.toHaveProperty('speak_field');
    });

    function savedBody() {
        return vi.mocked(axios.post).mock.calls.find(([url]) => url === '/api/config/yaml')?.[1];
    }

    it('names a server the operator switches on', async () => {
        useStoredServer({ enabled: false });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Enable server' }));
        expect((await saveAndReadServer()).enabled).toBe(true);
        expect(savedBody()).toMatchObject({ mcp_servers_switched_on: ['crm'] });
    });

    it('does not name a server that was already on when the form loaded', async () => {
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        await saveAndReadServer();
        expect(savedBody()).not.toHaveProperty('mcp_servers_switched_on');
        expect(savedBody()).not.toHaveProperty('mcp_switched_on');
    });

    async function postCount(count: number) {
        await waitFor(() => expect(vi.mocked(axios.post).mock.calls.filter(([url]) => url === '/api/config/yaml')).toHaveLength(count));
        const [, body] = vi.mocked(axios.post).mock.calls.filter(([url]) => url === '/api/config/yaml')[count - 1];
        return { ...(body as any), mcp: (yaml.load((body as any).content) as any).mcp };
    }
    const stored = (enabled: unknown) => ({
        config: { mcp: { enabled: true, servers: { crm: { enabled, command: ['old-crm'] } } } }, yamlError: null,
    });

    it('shows what the backend kept after a stale save, so switching the server on works', async () => {
        mocks.load.mockResolvedValueOnce(stored(true)).mockResolvedValue(stored(false));
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        expect((await saveAndReadServer()).enabled).toBe(true);
        expect(await screen.findByText('Disabled')).toBeInTheDocument();
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Enable server' }));
        fireEvent.click(screen.getByRole('button', { name: 'Save Server' }));
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        expect(await postCount(2)).toMatchObject({ mcp_servers_switched_on: ['crm'], mcp: { servers: { crm: { enabled: true } } } });
    });

    it('keeps an edit made during a stale save without switching the server on', async () => {
        mocks.load.mockResolvedValueOnce(stored(true)).mockResolvedValue(stored(false));
        let finish = (_: unknown) => {};
        vi.mocked(axios.post).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        await saveAndReadServer();
        const master = screen.getByRole('switch', { name: 'Enable MCP' });
        fireEvent.click(master);
        finish({ data: {} });
        await waitFor(() => expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled());
        expect(master).not.toBeChecked();
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        const body = await postCount(2);
        expect(body.mcp.enabled).toBe(false);
        expect(body).not.toHaveProperty('mcp_servers_switched_on');
    });

    it.each(['false', '${CRM_ENABLED:-false}'])('names a server saved as %s that is switched off and on', async enabled => {
        useStoredServer({ enabled });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Enable server' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Enable server' }));
        expect((await saveAndReadServer()).enabled).toBe(true);
        expect(savedBody()).toMatchObject({ mcp_servers_switched_on: ['crm'] });
    });

    it.each(['true', 'false', '${CRM_ENABLED:-false}'])('leaves an untouched switch saved as %s alone', async enabled => {
        mocks.load.mockResolvedValue({ config: { mcp: { enabled, servers: { crm: { enabled, command: ['old-crm'] } } } }, yamlError: null });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        expect((await saveAndReadServer()).enabled).toBe(enabled);
        expect(savedBody()).not.toHaveProperty('mcp_servers_switched_on');
        expect(savedBody()).not.toHaveProperty('mcp_switched_on');
    });

    it('says MCP was switched on when it was saved as the text false', async () => {
        mocks.load.mockResolvedValue({ config: { mcp: { enabled: 'false' } }, yamlError: null });
        render(<MCPPage />);
        const master = await screen.findByRole('switch', { name: 'Enable MCP' });
        fireEvent.click(master);
        fireEvent.click(master);
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        expect(await postCount(1)).toMatchObject({ mcp_switched_on: true, mcp: { enabled: true } });
    });

    it('names a new server called constructor', async () => {
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: /Add server/ }));
        fireEvent.change(screen.getByLabelText('Server ID'), { target: { value: 'constructor' } });
        fireEvent.change(screen.getByLabelText('Command Executable'), { target: { value: 'new-crm' } });
        await saveAndReadServer();
        expect(savedBody()).toMatchObject({ mcp_servers_switched_on: ['constructor'] });
    });

    it.each(['Command Executable', 'Working Directory (optional)', 'Environment variable value 1'])(
        'clears share_error_text when %s changes', async label => {
            useStoredServer({ env: { PATH: '${OLD_PATH}' }, share_error_text: true });
            render(<MCPPage />);
            fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
            fireEvent.change(screen.getByLabelText(label), { target: { value: '${NEW}' } });
            expect(await saveAndReadServer()).not.toHaveProperty('share_error_text');
        });

    it('keeps share_error_text when the program is unchanged', async () => {
        useStoredServer({ share_error_text: true });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        expect((await saveAndReadServer()).share_error_text).toBe(true);
    });

    it('keeps a disabled server off when its ID changes', async () => {
        useStoredServer({ enabled: false });
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Server ID'), { target: { value: 'crm2' } });
        await saveAndReadServer();
        expect((await postCount(1)).mcp.servers.crm2.enabled).toBe(false);
    });

    it.each([
        ['disabled', stored(false), 'Disabled'],
        ['deleted', { config: { mcp: { enabled: true, servers: {} } }, yamlError: null }, /No MCP servers configured/],
    ])('does not switch on a server found %s while its form is open', async (_, after, notice) => {
        mocks.load.mockResolvedValueOnce(stored(true)).mockResolvedValue(after);
        let finish = (_: unknown) => {};
        vi.mocked(axios.post).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        await saveAndReadServer();
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        finish({ data: {} });
        await screen.findByText(notice);
        expect(screen.getByRole('checkbox', { name: 'Enable server' })).not.toBeChecked();
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '6000' } });
        fireEvent.click(screen.getByRole('button', { name: 'Save Server' }));
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        const body = await postCount(2);
        expect(body.mcp.servers.crm.enabled).toBe(false);
        expect(body).not.toHaveProperty('mcp_servers_switched_on');
    });

    it('keeps a deleted server named constructor off while its form is open', async () => {
        const named = { config: { mcp: { enabled: true, servers: { constructor: { enabled: true, command: ['old-crm'] } } } }, yamlError: null };
        mocks.load.mockResolvedValueOnce(named).mockResolvedValue({ config: { mcp: { enabled: true, servers: {} } }, yamlError: null });
        let finish = (_: unknown) => {};
        vi.mocked(axios.post).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        await saveAndReadServer();
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        finish({ data: {} });
        await screen.findByText(/No MCP servers configured/);
        expect(screen.getByRole('checkbox', { name: 'Enable server' })).not.toBeChecked();
    });

    it.each(['delete', 'environment'])('keeps a server off when a save finishes behind the %s question', async question => {
        const two = (enabled: boolean) => ({ config: { mcp: { enabled: true, servers: {
            crm: { enabled, command: ['old-crm'] }, tmp: { enabled: true, command: ['tmp'] },
        } } }, yamlError: null });
        mocks.load.mockResolvedValueOnce(two(true)).mockResolvedValue(two(false));
        let finish = (_: unknown) => {}, answer = (_: boolean) => {};
        vi.mocked(axios.post).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
        mocks.confirm.mockReturnValueOnce(new Promise(resolve => { answer = resolve; }));
        render(<MCPPage />);
        fireEvent.click((await screen.findAllByRole('button', { name: 'Edit' }))[0]);
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        await saveAndReadServer();
        if (question === 'delete') {
            fireEvent.click(screen.getAllByRole('button', { name: /Delete/ })[1]);
        } else {
            fireEvent.click(screen.getAllByRole('button', { name: 'Edit' })[1]);
            fireEvent.click(screen.getByRole('button', { name: /Add (env|variable)/i }));
            fireEvent.change(screen.getByLabelText('Environment variable name 1'), { target: { value: 'MODE' } });
            fireEvent.change(screen.getByLabelText('Environment variable value 1'), { target: { value: 'plain' } });
            fireEvent.click(screen.getByRole('button', { name: 'Save Server' }));
        }
        await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
        finish({ data: {} });
        await screen.findByText('Disabled');
        answer(true);
        await waitFor(() => expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled());
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        const body = await postCount(2);
        expect(body.mcp.servers.crm.enabled).toBe(false);
        expect(body.mcp.servers.tmp?.env).toEqual(question === 'delete' ? undefined : { MODE: 'plain' });
        expect(body).not.toHaveProperty('mcp_servers_switched_on');
    });

    it('shows a server kept off when something else was edited during the save, and can switch it on again', async () => {
        mocks.load.mockResolvedValueOnce(stored(true)).mockResolvedValue(stored(false));
        let finish = (_: unknown) => {};
        vi.mocked(axios.post).mockReturnValueOnce(new Promise(resolve => { finish = resolve; }));
        render(<MCPPage />);
        fireEvent.click(await screen.findByRole('button', { name: 'Edit' }));
        fireEvent.change(screen.getByLabelText('Timeout (ms)'), { target: { value: '5000' } });
        await saveAndReadServer();
        fireEvent.click(screen.getByRole('switch', { name: 'Enable MCP' }));
        finish({ data: {} });
        await screen.findByText('Disabled');
        expect(screen.getByRole('switch', { name: 'Enable MCP' })).not.toBeChecked();
        fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
        fireEvent.click(screen.getByRole('checkbox', { name: 'Enable server' }));
        fireEvent.click(screen.getByRole('button', { name: 'Save Server' }));
        fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
        expect(await postCount(2)).toMatchObject({
            mcp_servers_switched_on: ['crm'], mcp: { enabled: false, servers: { crm: { enabled: true, defaults: { timeout_ms: 5000 } } } },
        });
    });
});
