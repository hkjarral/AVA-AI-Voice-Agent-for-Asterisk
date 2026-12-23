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
});
