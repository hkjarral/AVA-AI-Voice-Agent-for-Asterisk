// @vitest-environment jsdom
import '@testing-library/jest-dom/vitest';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import axios, { type AxiosRequestConfig } from 'axios';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import UpdatesPage from './UpdatesPage';
import { ConfirmDialogProvider } from '../../hooks/useConfirmDialog';

vi.mock('axios', async importActual => {
    const actual = await importActual<typeof import('axios')>();
    return { default: { ...actual.default, get: vi.fn(), post: vi.fn(), isAxiosError: actual.default.isAxiosError } };
});

const sha = 'a'.repeat(40);
const successJob = { job_id: 'good-job', status: 'success', ref: 'v8.0.1', finished_at: new Date(Date.now() - 2 * 86400e3).toISOString(), exit_code: 0,
    pre_update_branch: 'aava-pre-update-good', pre_update_sha: sha, backup_dir_rel: '.agent/update-backups/good', rollback_source: { available: true },
    plan: { services_rebuild: ['ai_engine'], services_restart: ['admin_ui'] } };
const failedJob = { ...successJob, job_id: 'bad-job', status: 'failed', exit_code: 2, finished_at: new Date(Date.now() - 3600e3).toISOString() };

let history: unknown[] = [];
let rollbackPoint: unknown = { available: false, job_id: null, restores_version: null, restores_ref: null, taken_at: null, covers: null, excludes_note: null };
let impactCalls: number | null = 0;

function mockApi() {
    vi.mocked(axios.get).mockImplementation(async (url: string, config?: AxiosRequestConfig) => {
        if (url === '/api/system/updates/status') return { data: { local: { branch: 'main', head_sha: '05cf7d6' + '0'.repeat(33), describe: 'v8.0.0', deployed_tag: 'v8.0.0' },
            remote: { latest_tag: 'v8.0.1', latest_tag_sha: 'b'.repeat(40) }, update_available: true, changelog_latest: '## 8.0.1\n- fixes' } };
        if (url === '/api/system/updates/history') return { data: { jobs: history } };
        if (url === '/api/system/updates/plan') return { data: { plan: { ref: config?.params?.ref, relation: 'behind', dirty: false, active_calls: impactCalls ?? 0, active_calls_reachable: true,
            services_rebuild: ['ai_engine'], services_restart: ['admin_ui'], changed_file_count: 12 } } };
        if (url === '/api/system/updates/updater-image/status') return { data: { status: { status: 'idle' } } };
        if (url === '/api/system/updates/rollback-point') return { data: rollbackPoint };
        if (url === '/api/system/updates/impact') return { data: { target_version: '8.0.1', target_source: config?.params?.target, target_ref: 'v8.0.1', from_version: '8.0.0',
            from_ref: 'main', from_commit: '05cf7d6', containers_restarting: ['ai_engine', 'admin_ui'], calls_in_progress: impactCalls, calls_in_progress_known: impactCalls !== null,
            rollback_point_taken_first: true, expected_downtime_seconds: 120, preview_available: true } };
        throw new Error(`unmocked ${url}`);
    });
    vi.mocked(axios.post).mockResolvedValue({ data: { job_id: 'new-job' } });
}

const mount = () => render(<MemoryRouter><ConfirmDialogProvider><UpdatesPage/></ConfirmDialogProvider></MemoryRouter>);
const card = (label: string) => screen.getAllByRole('article').find(a => a.textContent?.startsWith(label))!;
const check = async () => { fireEvent.click(screen.getByRole('button', { name: 'Check updates' })); await screen.findByText('v8.0.1 available'); };

beforeEach(() => {
    vi.clearAllMocks(); localStorage.clear(); history = []; impactCalls = 0;
    rollbackPoint = { available: false, job_id: null, restores_version: null, restores_ref: null, taken_at: null, covers: null, excludes_note: null };
    mockApi();
});
afterEach(() => { vi.restoreAllMocks(); });

it('shows not-checked cards, header facts and the Check & target tab by default', async () => {
    mount();
    expect(await screen.findByText('Running unknown version')).toBeVisible();
    expect(screen.getByText('Not checked yet')).toBeVisible();
    expect(screen.getByText('Web updates need Docker 23+')).toBeVisible();
    expect(within(card('Available')).getByText('Not checked')).toBeVisible();
    expect(within(card('Last job')).getByText('Check updates to load jobs.')).toBeVisible();
    expect(within(card('Rollback point')).getByText('No successful update has saved a backup yet.')).toBeVisible();
    expect(screen.getByRole('tab', { name: 'Check & target' })).toHaveAttribute('aria-selected', 'true');
    for (const name of ['Check updates', 'Force refresh', 'Refresh preview', 'Proceed']) expect(screen.getByRole('button', { name })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Force refresh' })).toHaveAttribute('title', 'Force refresh (ignore cached status)');
    expect(screen.getByRole('link', { name: 'Docker installation guide' })).toBeVisible();
    for (const name of [/Stable/, /Main \(hotfixes\)/, /Advanced/]) expect(screen.getByRole('radio', { name })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: /Update UI too/ })).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: /Update agent CLI too/ })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Agent CLI install path' })).toBeInTheDocument();
});

it('has help on every card figure and every target option', async () => {
    mount();
    await screen.findByText('Running unknown version');
    for (const label of ['Stable target help', 'Main target help', 'Advanced target help', 'Update UI help', 'Update agent CLI help', 'Agent CLI install path help']) {
        expect(screen.getAllByRole('button', { name: label }).length).toBeGreaterThan(0);
    }
    // Shared card titles and figures carry no help glyph (R3).
    for (const label of ['About Running', 'About Available', 'About Last job', 'About Rollback point', 'Version help', 'Restores help']) {
        expect(screen.queryByRole('button', { name: label })).toBeNull();
    }
});

it('fills the cards after a check: running, available with notes link, failed last job, rollback point', async () => {
    history = [failedJob, successJob];
    rollbackPoint = { available: true, job_id: 'good-job', restores_version: '8.0.0', restores_ref: 'aava-pre-update-good', taken_at: successJob.finished_at,
        covers: ['config', 'compose'], excludes_note: 'Call history and recordings are not touched.' };
    mount();
    await check();
    expect(within(card('Running')).getByText('v8.0.0')).toBeVisible();
    expect(within(card('Running')).getByText('main · 05cf7d6')).toBeVisible();
    expect(within(card('Running')).getByText('Updated 2 d ago')).toBeVisible();
    expect(within(card('Available')).getByRole('link', { name: 'Release notes' })).toHaveAttribute('href', expect.stringContaining('/releases/tag/v8.0.1'));
    expect(within(card('Last job')).getByText('Failed')).toBeVisible();
    expect(within(card('Last job')).getByText(/Exit code 2/)).toBeVisible();
    expect(within(card('Last job')).getByRole('link', { name: 'Open its log' })).toHaveAttribute('href', '/?tab=jobs');
    const point = card('Rollback point');
    expect(within(point).getByText('8.0.0')).toBeVisible();
    expect(within(point).getByText(/covers config \+ compose/)).toBeVisible();
    expect(within(point).getByText('Call history and recordings are not touched.')).toBeVisible();
    expect(within(point).getByRole('button', { name: 'Roll back →' })).toBeEnabled();
    expect(within(point).getByRole('button', { name: 'Roll back help' })).toBeInTheDocument();
    expect(screen.getByText('Last job failed')).toBeVisible();
});

it('Proceed opens the impact confirm with calls in progress and starts the update on the existing run endpoint', async () => {
    impactCalls = 2;
    mount();
    await check();
    fireEvent.click(screen.getByRole('radio', { name: /Main \(hotfixes\)/ }));
    fireEvent.click(screen.getByRole('radio', { name: /Stable/ }));
    await screen.findByText('ai_engine');
    fireEvent.click(screen.getByRole('checkbox', { name: /Allow update to restart/ }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Proceed' })).toBeEnabled());
    fireEvent.click(screen.getByRole('button', { name: 'Proceed' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Update to 8.0.1 (stable)?')).toBeVisible();
    expect(within(dialog).getByText(/From 8\.0\.0 on main · 05cf7d6\./)).toBeVisible();
    expect(within(dialog).getByText(/Rollback point taken first \(config \+ compose\)\./)).toBeVisible();
    expect(within(dialog).getByText(/Wait for the calls to finish, or start now\./)).toBeVisible();
    expect(within(dialog).getByText('2')).toHaveClass('text-destructive');
    expect(within(dialog).getByText('ai_engine, admin_ui')).toBeVisible();
    expect(within(dialog).getByText('About 2 min (estimate)')).toBeVisible();
    expect(axios.get).toHaveBeenCalledWith('/api/system/updates/impact', expect.objectContaining({ params: expect.objectContaining({ target: 'stable', ref: 'v8.0.1' }) }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Start update' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/updates/run', expect.objectContaining({ ref: 'v8.0.1', force_active_calls: true })));
});

it('Roll back uses the existing rollback endpoint with the B3 job id after both confirmations', async () => {
    history = [successJob];
    rollbackPoint = { available: true, job_id: 'good-job', restores_version: '8.0.0', restores_ref: 'aava-pre-update-good', taken_at: successJob.finished_at,
        covers: ['config', 'compose'], excludes_note: 'Call history and recordings are not touched.' };
    mount();
    await check();
    fireEvent.click(within(card('Rollback point')).getByRole('button', { name: 'Roll back →' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Roll back to 8.0.0?')).toBeVisible();
    expect(within(dialog).getByText('Calls in progress')).toBeVisible();
    expect(within(dialog).getByText('ai_engine, admin_ui')).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Roll back' }));
    const guard = await screen.findByText('Active-Call Safety');
    fireEvent.click(within(guard.closest('[role="alertdialog"]') as HTMLElement).getByRole('button', { name: 'Keep Guard' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/updates/rollback', { from_job_id: 'good-job', force_active_calls: false }));
});

it('keeps Roll back off until the backup is verified by a check', async () => {
    rollbackPoint = { available: true, job_id: 'good-job', restores_version: '8.0.0', restores_ref: 'b', taken_at: null, covers: ['config', 'compose'], excludes_note: null };
    mount();
    const button = await within(await waitFor(() => card('Rollback point'))).findByRole('button', { name: 'Roll back →' });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('title', 'Check updates first to verify this backup.');
});

it('Jobs tab holds the run history controls', async () => {
    history = [failedJob];
    mount();
    await check();
    fireEvent.click(screen.getByRole('tab', { name: 'Jobs' }));
    expect(screen.getByRole('button', { name: 'Refresh history' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Rollback' })).toBeVisible();
    expect(screen.getByRole('button', { name: 'Copy' })).toHaveAttribute('title', 'Copy guarded rollback commands');
    expect(screen.queryByRole('button', { name: 'Proceed' })).toBeNull();
});
