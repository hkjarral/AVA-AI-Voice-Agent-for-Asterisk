// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios from 'axios';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import DockerPage from './DockerPage';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';

vi.mock('axios');

const now = Date.now();
const iso = (secondsAgo: number) => new Date(now - secondsAgo * 1000).toISOString();

const overview = (calls: number | null = 0) => ({
    sampled_at: iso(4),
    host: {
        cpu_percent: 23, cpu_count: 4,
        memory_total_bytes: 16 * 1024 ** 3, memory_used_bytes: 9 * 1024 ** 3, memory_percent: 57,
        disk_total_bytes: 100 * 1024 ** 3, disk_used_bytes: 62 * 1024 ** 3, disk_free_bytes: 38 * 1024 ** 3, disk_percent: 62,
    },
    calls_in_progress: calls,
    calls_in_progress_known: calls !== null,
    running_release: { version: '8.0.0', updated_at: iso(86400) },
    containers: [
        {
            id: 'a1', name: 'ai_engine', image: 'ava-engine:latest', image_created_at: iso(3 * 86400),
            image_older_than_release: true, state: 'running', health: 'healthy', started_at: '2026-11-27T01:00:00.123456789Z',
            uptime_seconds: 81360, restart_count: 3, last_exit: { code: 137, oom_killed: true, finished_at: iso(6 * 3600) },
            cpu_percent: 4, memory_bytes: 612 * 1024 ** 2, memory_limit_bytes: 16 * 1024 ** 3, stats_available: true,
        },
        {
            id: 'b2', name: 'admin_ui', image: 'ava-admin:latest', image_created_at: iso(3600),
            image_older_than_release: false, state: 'running', health: null, started_at: iso(7200),
            uptime_seconds: 7200, restart_count: 0, last_exit: null,
            cpu_percent: 1, memory_bytes: 120 * 1024 ** 2, memory_limit_bytes: 16 * 1024 ** 3, stats_available: true,
        },
        {
            id: 'c3', name: 'old_job', image: 'busybox', image_created_at: null,
            image_older_than_release: false, state: 'removing', health: null, started_at: null,
            uptime_seconds: null, restart_count: 0, last_exit: null,
            cpu_percent: null, memory_bytes: null, memory_limit_bytes: null, stats_available: false,
        },
    ],
});

const containers = [
    { id: 'a1', name: 'ai_engine', image: 'ava-engine:latest', status: 'running', state: 'running', mounts: [
        { type: 'bind', source: '/srv/ava/data', destination: '/app/data', rw: true },
        { type: 'bind', source: '/srv/ava/config', destination: '/app/config', rw: true },
        { type: 'bind', source: '/srv/ava/models', destination: '/app/models', rw: false },
        { type: 'volume', name: 'asterisk-ai-voice-agent_engine_private', source: '/var/lib/docker/volumes/x/_data', destination: '/var/lib/engine-private', rw: true },
        { type: 'volume', name: 'asterisk-ai-voice-agent-engine_trust', source: '/var/lib/docker/volumes/y/_data', destination: '/var/lib/engine-trust', rw: false },
    ] },
    { id: 'b2', name: 'admin_ui', image: 'ava-admin:latest', status: 'running', state: 'running', mounts: [] },
    { id: 'c3', name: 'old_job', image: 'busybox', status: 'removing', state: 'removing', mounts: [] },
];

const usage = {
    build_cache: { total: 40, active: 0, size: '7.1GB', reclaimable: '7.1GB' },
    images: { total: 9, active: 3, size: '5.7GB', reclaimable: '2.4GB (42%)' },
    containers: { total: 3, active: 2, size: '288.3kB', reclaimable: '0B' },
    volumes: { total: 2, active: 2, size: '1.3MB', reclaimable: '0B' },
};

const lastCleanup = { job_id: 'j1', status: 'success', elapsed_seconds: 42, timeout_seconds: 600, error: null,
    steps: [{ resource: 'build_cache', status: 'success', reclaimed: '1.2GB', error: null }] };

function mockApi(calls: number | null = 0, overviewFails = false) {
    vi.mocked(axios.get).mockImplementation(async (url: string) => {
        if (url === '/api/system/docker/overview') {
            if (overviewFails) throw Object.assign(new Error('down'), { response: { status: 503, data: { detail: 'Docker is not reachable from the Admin UI' } } });
            return { data: overview(calls) };
        }
        if (url === '/api/system/containers') return { data: containers };
        if (url === '/api/system/docker/disk-usage') return { data: usage };
        if (url === '/api/system/docker/prune') return { data: { job: lastCleanup } };
        if (url === '/api/system/engine-pairing') return { data: { status: 'paired', mounts: 'verified' } };
        throw new Error(`unmocked ${url}`);
    });
    vi.mocked(axios.post).mockResolvedValue({ data: {} });
}

const rowOf = (name: string) => screen.getAllByText(name).map(el => el.closest('tr')).find(Boolean) as HTMLElement;
const mount = () => render(<MemoryRouter><ConfirmDialogProvider><DockerPage /></ConfirmDialogProvider></MemoryRouter>);

beforeEach(() => { vi.resetAllMocks(); vi.spyOn(console, 'error').mockImplementation(() => {}); });
afterEach(() => { vi.restoreAllMocks(); });

it('renders the header readiness line and the four cards in mock order', async () => {
    mockApi();
    mount();
    expect(await screen.findByRole('heading', { name: 'Docker services' })).toBeVisible();
    expect(await screen.findByText('2 containers running')).toBeVisible();
    expect(screen.getByText('1 removing')).toBeVisible();
    expect(screen.getByText('9.5 GB reclaimable')).toBeVisible();
    expect(screen.getByText('host disk 38 GB free')).toBeVisible();
    expect(screen.getByText('Host CPU 23%')).toBeVisible();
    expect(screen.getByText('RAM 57%')).toBeVisible();
    expect(screen.queryByRole('tablist')).toBeNull();
    const cards = ['Containers', 'Docker disk', 'Engine pairing', 'Host'].map(name => screen.getByRole('region', { name }));
    const order = cards.map(card => screen.getAllByRole('region').indexOf(card));
    expect([...order].sort((a, b) => a - b)).toEqual(order);
    const [containersCard, disk, pairingCard, host] = cards;
    expect(within(containersCard).getByText('ai_engine · restarted 3×')).toBeVisible();
    expect(within(containersCard).getByText('admin_ui 2 h')).toBeVisible();
    expect(within(disk).getByText('Build cache')).toBeVisible();
    expect(within(disk).getByText('Images · 9 total, 3 active')).toBeVisible();
    expect(within(disk).getByText('Last cleanup · 42 s')).toBeVisible();
    expect(within(disk).getByText('1.2GB reclaimed')).toBeVisible();
    expect(within(host).getByText('This server · 4 cores · 16 GB')).toBeVisible();
    expect(within(host).getByText('RAM · 9.0 GB of 16 GB')).toBeVisible();
    expect(within(host).getByRole('img', { name: 'Host disk use' })).toBeVisible();
    expect(within(pairingCard).getByText('Re-pair if the engine was recreated outside the Admin UI.')).toBeVisible();
    expect(within(pairingCard).getByText('Checked just now')).toBeVisible();
});

it('keeps every V1 control on the page', async () => {
    mockApi();
    mount();
    await screen.findByRole('button', { name: 'Restart container ai_engine' });
    for (const name of ['Refresh', 'Re-pair engine', 'Clean build cache', 'Clean unused images', 'Refresh disk usage', 'Restart container ai_engine', 'Show mounts']) {
        expect(await screen.findByRole('button', { name })).toBeVisible();
    }
    expect(screen.getAllByText('Check or restore engine pairing')[0]).toBeInTheDocument();
});

it('has no help glyphs on cards, column headers or row notes (R3)', async () => {
    mockApi();
    mount();
    await screen.findByRole('button', { name: 'Restart container ai_engine' });
    expect(screen.queryAllByRole('button', { name: / help$/ })).toEqual([]);
    expect(screen.getAllByRole('columnheader').map(th => th.textContent)).toEqual(['Container', 'Mounts', 'State', 'Uptime', 'CPU · memory', 'Actions']);
});

it('shows OOM restart line, health only where defined, image-older note and the Logs target', async () => {
    mockApi();
    mount();
    await screen.findByRole('button', { name: 'Restart container ai_engine' });
    const engine = rowOf('ai_engine');
    expect(within(engine).getByText('Restarted 3 times · last exit: out of memory (OOM) 6 h ago')).toBeVisible();
    expect(within(engine).getByText('Healthy')).toBeVisible();
    expect(within(engine).getByText(/Image is older than the running release/)).toBeVisible();
    expect(within(engine).getByRole('link', { name: 'Logs for ai_engine' })).toHaveAttribute('href', '/logs?container=ai_engine');
    expect(within(engine).getByText('22 h 36 min')).toBeVisible();
    expect(within(engine).getByText(/· built 3 d ago · \d{1,2} [A-Z][a-z]{2} \d{4}$/)).toBeVisible();
    const admin = rowOf('admin_ui');
    expect(within(admin).queryByText(/Healthy|Unhealthy/)).toBeNull();
    expect(within(admin).queryByText(/Image is older/)).toBeNull();
    expect(within(admin).queryByText(/Restarted/)).toBeNull();
});

it('summarises mounts on one line and expands them into a full-width detail row', async () => {
    mockApi();
    mount();
    await screen.findByRole('button', { name: 'Restart container ai_engine' });
    const engine = rowOf('ai_engine');
    expect(within(engine).getByText('5 mounts · 2 volumes')).toBeVisible();
    expect(within(engine).queryByText('/app/data')).toBeNull();
    expect(within(engine).queryByRole('button', { name: 'Show all mounts' })).toBeNull();
    const toggle = within(engine).getByRole('button', { name: 'Show mounts' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    // The actions cell holds Restart and Logs only and never wraps.
    const actions = within(engine).getByRole('button', { name: 'Restart container ai_engine' }).closest('td') as HTMLElement;
    expect(actions).toHaveClass('whitespace-nowrap');
    expect(within(actions).getAllByRole('button').length + within(actions).getAllByRole('link').length).toBe(2);

    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute('aria-expanded', 'true');
    expect(toggle).toHaveTextContent('Hide mounts');
    const detail = document.getElementById(toggle.getAttribute('aria-controls') as string) as HTMLElement;
    expect(detail.tagName).toBe('TR');
    expect(engine.nextElementSibling).toBe(detail);
    expect(detail.querySelector('td')).toHaveAttribute('colspan', '6');
    expect(within(detail).getByText('Bind mounts')).toBeVisible();
    expect(within(detail).getByText('under /srv/ava')).toBeVisible();
    expect(within(detail).getByText('config → /app/config')).toBeVisible();
    expect(within(detail).getByText('models → /app/models')).toBeVisible();
    expect(within(detail).getByText('Volumes')).toBeVisible();
    expect(within(detail).getByText('engine_private → /var/lib/engine-private')).toBeVisible();
    expect(within(detail).getByText('engine_trust → /var/lib/engine-trust')).toBeVisible();
    expect(within(detail).getAllByText('ro')).toHaveLength(2);
    expect(within(detail).queryByText('rw')).toBeNull();
    expect(within(detail).queryByText(/asterisk-ai-voice-agent/)).toBeNull();

    fireEvent.click(toggle);
    expect(toggle).toHaveTextContent('Show mounts');
    expect(document.getElementById(toggle.getAttribute('aria-controls') as string)).toBeNull();
});

it('shows a dash and no mounts toggle for containers without mounts', async () => {
    mockApi();
    mount();
    await screen.findByRole('button', { name: 'Restart container ai_engine' });
    const admin = rowOf('admin_ui');
    expect(within(admin).queryByRole('button', { name: /mounts/ })).toBeNull();
});

it('restart confirm shows no calls in progress and restarts only after confirmation', async () => {
    mockApi(0);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Restart container ai_engine' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Restart ai_engine?')).toBeVisible();
    expect(within(dialog).getByText('Calls in progress')).toBeVisible();
    expect(within(dialog).getByText('0')).not.toHaveClass('text-destructive');
    expect(axios.post).not.toHaveBeenCalled();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Restart now' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/containers/ai_engine/restart', {}, { timeout: 30000 }));
});

it('restart confirm warns in danger colour when calls are in progress', async () => {
    mockApi(2);
    mount();
    fireEvent.click(await screen.findByRole('button', { name: 'Restart container ai_engine' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('2 calls in progress will be dropped.', { exact: false })).toBeVisible();
    expect(within(dialog).getByText('2')).toHaveClass('text-destructive');
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    expect(axios.post).not.toHaveBeenCalled();
});

it('clean confirm names the size it will reclaim', async () => {
    mockApi();
    mount();
    await screen.findByText('9.5 GB reclaimable');
    await waitFor(() => expect(screen.getByRole('button', { name: 'Clean unused images' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Clean unused images' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText(/Frees about 2.4GB/)).toBeVisible();
    expect(within(dialog).getByText('Calls in progress')).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Clean' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/docker/prune', expect.objectContaining({ prune_images: true }), expect.anything()));
});

it('lists AVA services first', async () => {
    mockApi();
    mount();
    await screen.findByRole('button', { name: 'Restart container ai_engine' });
    const names = screen.getAllByRole('row').slice(1).map(row => row.querySelector('td div')?.textContent);
    expect(names).toEqual(['ai_engine', 'admin_ui', 'old_job']);
});

it('keeps the container list and actions when the overview is unavailable', async () => {
    mockApi(0, true);
    mount();
    expect(await screen.findByRole('button', { name: 'Restart container ai_engine' })).toBeVisible();
    expect(screen.getByText(/Live figures unavailable/)).toBeVisible();
    expect(screen.queryByRole('region', { name: 'Host' })).toBeNull();
    expect(screen.getByRole('button', { name: 'Restart container ai_engine' })).toBeVisible();
});
