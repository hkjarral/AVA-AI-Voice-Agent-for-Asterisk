// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import FrogmanGroups from './FrogmanGroups';

vi.mock('axios');
const ids = ['inventory_counts', 'extension_directory', 'trunk_directory', 'ring_groups', 'modules'];
const settings = { version: 8, enabled: true, origin: 'https://pbx.example.invalid', token_set: true };
function groups(version = 3, connection = 8) {
    return {
        version, connection_version: connection,
        groups: ids.map((id, index) => ({ id, tool_count: index === 0 || index === 3 ? 2 : 1, enabled: false, requires_root: false })),
    };
}
function show(props: Partial<Parameters<typeof FrogmanGroups>[0]> = {}) {
    return render(<MemoryRouter><FrogmanGroups canManage {...props} /></MemoryRouter>);
}
function routes(group = groups(), connection = settings) {
    vi.mocked(axios.get).mockImplementation(async url => ({ data: url === '/api/frogman/groups' ? group : connection }));
}
beforeEach(() => {
    vi.resetAllMocks();
    routes();
});
afterEach(() => {
    cleanup();
    localStorage.clear();
    sessionStorage.clear();
});

it('uses only the advertised groups and server choices, with all fresh choices off', async () => {
    show();
    const controls = await screen.findAllByRole('switch');
    expect(controls).toHaveLength(5);
    controls.forEach(control => expect(control).not.toBeChecked());
    expect(screen.getByText('Configuration counts')).toBeVisible();
    expect(screen.getByText('Phone-line directory')).toBeVisible();
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
    expect(screen.getByText(/Your Frogman token must allow the selected reads/)).toBeVisible();
    expect(axios.put).not.toHaveBeenCalled();
    expect(axios.post).not.toHaveBeenCalled();
});

it('saves a complete version-bound map and preserves other enabled choices', async () => {
    const initial = groups();
    initial.groups[1].enabled = true;
    routes(initial);
    const changed = groups(4);
    changed.groups[0].enabled = changed.groups[1].enabled = true;
    vi.mocked(axios.put).mockResolvedValue({ data: changed });
    const revision = vi.fn();
    show({ onRevision: revision });
    expect(await screen.findByRole('switch', { name: 'Enable Extension directory' })).toBeChecked();
    fireEvent.click(screen.getByRole('switch', { name: 'Enable Configuration counts' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await screen.findByText(/^Saved( ·|$)/);
    expect(axios.put).toHaveBeenCalledTimes(1);
    expect(axios.put).toHaveBeenCalledWith('/api/frogman/groups', {
        expected: 3, connection_version: 8,
        enabled: { inventory_counts: true, extension_directory: true, trunk_directory: false, ring_groups: false, modules: false },
    }, expect.objectContaining({ timeout: 10000 }));
    expect(revision).toHaveBeenLastCalledWith(4, 8, false);
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
});

it('withholds controls and requests when current named administrator scope is absent', async () => {
    show({ canManage: false });
    expect(screen.getByText(/current named administrator/)).toBeVisible();
    await Promise.resolve();
    expect(axios.get).not.toHaveBeenCalled();
    expect(screen.queryByRole('switch')).toBeNull();
});

it('requires an enabled configured connection before any group can be enabled', async () => {
    routes(groups(), { ...settings, enabled: false });
    show();
    (await screen.findAllByRole('switch')).forEach(control => expect(control).toBeDisabled());
    expect(screen.getByText(/Enable and save a complete Frogman connection/)).toBeVisible();
    expect(axios.put).not.toHaveBeenCalled();
});

it.each([400, 403, 409, 503, undefined])('holds uncertain or refused save %s until an explicit reload', async status => {
    vi.mocked(axios.put).mockRejectedValue({ response: { status, data: { detail: 'PRIVATE_SERVER_TOKEN' } } });
    show();
    fireEvent.click(await screen.findByRole('switch', { name: 'Enable Ring groups' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await screen.findByRole('alert');
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
    expect(document.body).not.toHaveTextContent('PRIVATE_SERVER_TOKEN');
    expect(axios.put).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Reload groups' }));
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Enable Ring groups' })).not.toBeChecked());
    expect(axios.put).toHaveBeenCalledTimes(1);
});

it.each(['missing', 'duplicate', 'unknown', 'root', 'count', 'connection'])('fails closed on unverified %s metadata', async issue => {
    const value = groups();
    if (issue === 'missing') value.groups.pop();
    if (issue === 'duplicate') value.groups[1] = value.groups[0];
    if (issue === 'unknown') value.groups[0].id = 'execute_arbitrary_command';
    if (issue === 'root') value.groups[0].requires_root = true;
    if (issue === 'count') value.groups[0].tool_count = -1;
    if (issue === 'connection') value.connection_version = 7;
    routes(value);
    show();
    await screen.findByRole('alert');
    expect(screen.queryByRole('switch')).toBeNull();
    expect(axios.put).not.toHaveBeenCalled();
    expect(document.body).not.toHaveTextContent('execute_arbitrary_command');
});

it('does not retain an old connection response after the connection revision changes', async () => {
    let resolveGroups!: (value: unknown) => void;
    let resolveSettings!: (value: unknown) => void;
    vi.mocked(axios.get).mockImplementation(url => new Promise(resolve => {
        if (url === '/api/frogman/groups') resolveGroups = resolve;
        else resolveSettings = resolve;
    }));
    const view = show({ connectionVersion: 8 });
    await waitFor(() => expect(axios.get).toHaveBeenCalledTimes(2));
    const next = groups(4, 9);
    routes(next, { ...settings, version: 9 });
    view.rerender(<MemoryRouter><FrogmanGroups canManage connectionVersion={9} /></MemoryRouter>);
    await screen.findAllByRole('switch');
    const old = groups(); old.groups[0].enabled = true;
    resolveGroups({ data: old }); resolveSettings({ data: settings });
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Enable Configuration counts' })).not.toBeChecked());
    expect(axios.put).not.toHaveBeenCalled();
});

it('does not trust a mismatched save acknowledgement or repeat the PUT', async () => {
    vi.mocked(axios.put).mockResolvedValue({ data: groups(4, 7) });
    show();
    fireEvent.click(await screen.findByRole('switch', { name: 'Enable FreePBX modules' }));
    fireEvent.click(screen.getByRole('button', { name: 'Save Changes' }));
    await screen.findByRole('alert');
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
    expect(screen.queryByText(/^Saved( ·|$)/)).toBeNull();
    expect(axios.put).toHaveBeenCalledTimes(1);
});

it('preserves a group draft but makes no load or write while the connection is being edited', async () => {
    const view = show({ connectionVersion: 8 });
    fireEvent.click(await screen.findByRole('switch', { name: 'Enable Ring groups' }));
    const reads = vi.mocked(axios.get).mock.calls.length;
    view.rerender(<MemoryRouter><FrogmanGroups canManage connectionVersion={8} blocked /></MemoryRouter>);
    expect(screen.getByRole('switch', { name: 'Enable Ring groups' })).toBeChecked();
    expect(screen.getByRole('switch', { name: 'Enable Ring groups' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeDisabled();
    expect(vi.mocked(axios.get).mock.calls.length).toBe(reads);
    view.rerender(<MemoryRouter><FrogmanGroups canManage connectionVersion={8} /></MemoryRouter>);
    expect(screen.getByRole('switch', { name: 'Enable Ring groups' })).toBeChecked();
    expect(screen.getByRole('button', { name: 'Save Changes' })).toBeEnabled();
    expect(axios.put).not.toHaveBeenCalled();
});

it('holds initial loading while the connection is not stable', async () => {
    const view = show({ blocked: true });
    await Promise.resolve();
    expect(axios.get).not.toHaveBeenCalled();
    view.rerender(<MemoryRouter><FrogmanGroups canManage blocked={false} /></MemoryRouter>);
    await screen.findAllByRole('switch');
});


it('offers no invented switches on an older Core without the groups endpoint', async () => {
    vi.mocked(axios.get).mockRejectedValue({ response: { status: 404 } });
    show();
    expect(await screen.findByRole('alert')).toHaveTextContent('does not advertise reviewed Frogman groups');
    expect(screen.queryByRole('switch')).toBeNull();
});

it('withholds old choices when reloading cannot establish current settings', async () => {
    show();
    await screen.findAllByRole('switch');
    vi.mocked(axios.get).mockRejectedValue({ response: { status: 503 } });
    fireEvent.click(screen.getByRole('button', { name: 'Reload groups' }));
    await screen.findByRole('alert');
    expect(screen.queryByRole('switch')).toBeNull();
    expect(axios.put).not.toHaveBeenCalled();
});

it('loads the newly saved connection once a blocked edit is released', async () => {
    const view = show({ connectionVersion: 8 });
    await screen.findAllByRole('switch');
    view.rerender(<MemoryRouter><FrogmanGroups canManage connectionVersion={8} blocked /></MemoryRouter>);
    routes(groups(3, 9), { ...settings, version: 9 });
    view.rerender(<MemoryRouter><FrogmanGroups canManage connectionVersion={9} blocked /></MemoryRouter>);
    expect(screen.queryByRole('switch')).toBeNull();
    view.rerender(<MemoryRouter><FrogmanGroups canManage connectionVersion={9} /></MemoryRouter>);
    (await screen.findAllByRole('switch')).forEach(control => expect(control).not.toBeChecked());
    expect(axios.get).toHaveBeenCalledTimes(4);
});

it('discards an in-flight response when administrator scope is revoked', async () => {
    let finish!: (value: unknown) => void;
    vi.mocked(axios.get).mockImplementation(url => url === '/api/frogman/groups'
        ? new Promise(resolve => { finish = resolve; }) : Promise.resolve({ data: settings }));
    const revision = vi.fn();
    const view = show({ onRevision: revision });
    await waitFor(() => expect(axios.get).toHaveBeenCalledTimes(2));
    view.rerender(<MemoryRouter><FrogmanGroups canManage={false} onRevision={revision} /></MemoryRouter>);
    finish({ data: groups() });
    await Promise.resolve();
    expect(screen.queryByRole('switch')).toBeNull();
    expect(revision).not.toHaveBeenCalled();
    expect(axios.put).not.toHaveBeenCalled();
});

it('reports only the accepted current ring-group choice with its exact revisions', async () => {
    const initial=groups();initial.groups[3].enabled=true;routes(initial);
    const revision=vi.fn();show({onRevision:revision});
    await screen.findAllByRole('switch');
    expect(revision).toHaveBeenLastCalledWith(3,8,true);
    vi.mocked(axios.put).mockResolvedValue({data:groups(4)});
    fireEvent.click(screen.getByRole('switch',{name:'Enable Ring groups'}));
    fireEvent.click(screen.getByRole('button',{name:'Save Changes'}));
    await screen.findByText(/^Saved( ·|$)/);
    expect(revision).toHaveBeenLastCalledWith(4,8,false);
});
