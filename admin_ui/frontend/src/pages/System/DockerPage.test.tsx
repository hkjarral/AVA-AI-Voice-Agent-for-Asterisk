// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import axios from 'axios';
import { MemoryRouter } from 'react-router-dom';
import DockerPage from './DockerPage';

vi.mock('axios');
vi.mock('../../hooks/useConfirmDialog', () => ({
    useConfirmDialog: () => ({ confirm: vi.fn() }),
}));

const usage = Object.fromEntries(['images', 'containers', 'volumes', 'build_cache'].map(resource => [resource, {
    total: 6, active: 6, size: '1GB', reclaimable: '0B',
}]));

beforeEach(() => { vi.resetAllMocks(); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('preserves the stale-usage warning until a current refresh succeeds', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    let diskCalls = 0;
    let finish!: (value: { data: typeof usage }) => void;
    vi.mocked(axios.get).mockImplementation(async url => {
        if (url === '/api/system/docker/disk-usage') {
            diskCalls += 1;
            if (diskCalls === 1) return { data: usage };
            if (diskCalls === 2) throw new Error('fixture unavailable');
            return new Promise(resolve => { finish = resolve; });
        }
        return { data: url === '/api/system/docker/prune' ? { job: null } : [] };
    });
    render(<MemoryRouter><DockerPage /></MemoryRouter>);
    await screen.findAllByText('Build cache');
    const refresh = screen.getByRole('button', { name: 'Refresh disk usage' });
    fireEvent.click(refresh);
    const warning = await screen.findByText('Disk usage refresh failed. Displayed values may be outdated.');
    await waitFor(() => expect(refresh).toBeEnabled());
    fireEvent.click(refresh);
    await waitFor(() => expect(diskCalls).toBe(3));
    expect(warning).toBeVisible();
    await act(async () => { finish({ data: usage }); });
    await waitFor(() => expect(warning).not.toBeInTheDocument());
});

it('keeps cleanup actions available if initial usage cannot be measured', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {});
    vi.mocked(axios.get).mockImplementation(async url => {
        if (url === '/api/system/docker/disk-usage') throw new Error('fixture unavailable');
        return { data: url === '/api/system/docker/prune' ? { job: null } : [] };
    });
    render(<MemoryRouter><DockerPage /></MemoryRouter>);
    await screen.findByText('Unable to load Docker disk usage');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Clean unused images' })).toBeEnabled());
    expect(screen.getByRole('button', { name: 'Clean build cache' })).toBeEnabled();
});

it('shows one AVA Bot service with separate channel and agent lane states, keeping its restart control', async () => {
    vi.mocked(axios.get).mockImplementation(async url => ({data:
        url === '/api/system/containers' ? [{id:'package',name:'ava_bot',image:'synthetic',state:'running',status:'running'}]
        : url === '/api/ava-bot/summary' ? {connection:{status:'online'},agent:{status:'offline'}}
        : url === '/api/system/docker/prune' ? {job:null} : []}));
    render(<MemoryRouter><DockerPage/></MemoryRouter>);
    expect(await screen.findByText('AVA Bot')).toBeVisible();
    expect(await screen.findByText('Channels: online')).toBeVisible();
    expect(await screen.findByText('Agent: offline')).toBeVisible();
    expect(screen.getByRole('button', {name:'Restart container ava_bot'})).toBeVisible();
    expect(screen.queryByText('ava_agent')).toBeNull();
});
