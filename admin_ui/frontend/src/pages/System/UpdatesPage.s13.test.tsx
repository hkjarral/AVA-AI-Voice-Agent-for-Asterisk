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
let cliReceipts: unknown[] = [];
let rollbackPoint: unknown = { available: false, job_id: null, restores_version: null, restores_ref: null, taken_at: null, covers: null, excludes_note: null };
let impactCalls: number | null = 0;
let followedStatus = 'running';
let optionalImpact: string | undefined;
let statusOverride: Record<string, unknown> | null = null;

function mockApi() {
    vi.mocked(axios.get).mockImplementation(async (url: string, config?: AxiosRequestConfig) => {
        if (url === '/api/system/updates/status' && !config?.params?.check_remote) return { data: { running: { version: 'v8.0.0', head_sha: sha }, local: { describe: 'v8.0.0' }, error: 'Not checked', local_status_available: false } };
        if (url === '/api/system/updates/status' && statusOverride) return { data: statusOverride };
        if (url === '/api/system/updates/status') return { data: { running: { version: 'v8.0.0', head_sha: sha }, local: { branch: 'main', head_sha: '05cf7d6' + '0'.repeat(33), describe: 'v8.0.0', deployed_tag: 'v8.0.0' },
            remote: { latest_tag: 'v8.0.1', latest_tag_sha: 'b'.repeat(40) }, update_available: true, changelog_latest: '## 8.0.1\n- fixes' } };
        if (url === '/api/system/updates/history') return { data: { jobs: history, cli_receipts: cliReceipts } };
        if (url === '/api/system/updates/plan') return { data: { plan: { ref: config?.params?.ref, preparation_required: false, relation: 'behind', dirty: false, active_calls: impactCalls ?? 0, active_calls_reachable: true,
            services_rebuild: ['ai_engine'], services_restart: ['admin_ui'], changed_file_count: 12 } } };
        if (url === '/api/system/updates/updater-image/status') return { data: { status: { status: 'idle' } } };
        if (url === '/api/system/updates/rollback-point') return { data: rollbackPoint };
        if (url === '/api/system/updates/jobs/bad-job/log') return { data: { log: 'full log of bad-job' } };
        const followed = url.match(/^\/api\/system\/updates\/jobs\/([^/]+)$/);
        if (followed) return { data: { job: { job_id: followed[1], status: followedStatus }, log_tail: `tail of ${followed[1]}` } };
        if (url === '/api/system/updates/impact') return { data: { target_version: '8.0.1', target_source: config?.params?.target, target_ref: 'v8.0.1', from_version: '8.0.0',
            from_ref: 'main', from_commit: '05cf7d6', containers_restarting: ['ai_engine', 'admin_ui'], calls_in_progress: impactCalls, calls_in_progress_known: impactCalls !== null,
            optional_services: optionalImpact, rollback_point_taken_first: true, expected_downtime_seconds: 120, preview_available: true } };
        throw new Error(`unmocked ${url}`);
    });
    vi.mocked(axios.post).mockResolvedValue({ data: { job_id: 'new-job' } });
}

const mount = (route = '/') => render(<MemoryRouter initialEntries={[route]}><ConfirmDialogProvider><UpdatesPage/></ConfirmDialogProvider></MemoryRouter>);
const card = (label: string) => screen.getByRole('region', { name: label });
const check = async () => { fireEvent.click(screen.getByRole('button', { name: 'Check updates' })); await screen.findByText('v8.0.1 available'); };

beforeEach(() => {
    vi.clearAllMocks(); localStorage.clear(); statusOverride = null; history = []; cliReceipts = []; optionalImpact = undefined; impactCalls = 0; followedStatus = 'running';
    rollbackPoint = { available: false, job_id: null, restores_version: null, restores_ref: null, taken_at: null, covers: null, excludes_note: null };
    mockApi();
});
afterEach(() => { vi.restoreAllMocks(); });

it('shows not-checked cards, header facts and the Check & target tab by default', async () => {
    mount();
    expect(await screen.findByText('Running v8.0.0')).toBeVisible();
    expect(screen.getByText('Not checked yet')).toBeVisible();
    expect(screen.getByText('Minimum Docker version for web updates is 23')).toBeVisible();
    expect(within(card('Available')).getByText('Not checked')).toBeVisible();
    expect(within(card('Last job')).getByText('Check updates to load jobs.')).toBeVisible();
    expect(within(card('Rollback point')).getByText('No eligible UI rollback point is verified. Private or CLI backups may exist.')).toBeVisible();
    expect(screen.getByRole('tab', { name: 'Check & target' })).toHaveAttribute('aria-selected', 'true');
    for (const name of ['Check updates', 'Force refresh', 'Refresh preview', 'Proceed']) expect(screen.getByRole('button', { name })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Force refresh' })).toHaveAttribute('title', 'Force refresh (ignore cached status)');
    expect(screen.getByRole('link', { name: 'Docker installation guide' })).toBeVisible();
    for (const name of [/Stable/, /Main \(hotfixes\)/, /Advanced/]) expect(screen.getByRole('radio', { name })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Update UI too' })).toBeInTheDocument();
    expect(screen.getByRole('switch', { name: 'Update agent CLI too' })).toBeInTheDocument();
    expect(screen.getByRole('textbox', { name: 'Agent CLI install path' })).toBeInTheDocument();
    const target = screen.getByRole('region', { name: 'Target and preview' });
    expect(within(target).getByRole('button', { name: 'Proceed' })).toBeDisabled();
    expect(within(target).getByRole('button', { name: 'Refresh preview' })).toBeInTheDocument();
    expect(within(target).getByText('Click “Check updates” first.')).toBeVisible();
    expect(screen.queryByRole('region', { name: 'Proceed' })).toBeNull();
});

it('has no help glyphs on the summary cards and keeps target captions (R3)', async () => {
    mount();
    await screen.findByText('Running v8.0.0');
    for (const name of ['Running', 'Available', 'Last job', 'Rollback point']) expect(within(card(name)).queryAllByRole('button', { name: / help$|^About / })).toEqual([]);
    expect(screen.getByText('unknown until checked')).toBeVisible();
    expect(screen.getByText('Allow admin_ui rebuild/restart')).toBeVisible();
    expect(screen.getByText('Best-effort')).toBeVisible();
});

it('fills the cards after a check: running, available with notes link, failed last job, rollback point', async () => {
    history = [failedJob, successJob];
    rollbackPoint = { available: true, job_id: 'good-job', restores_version: '8.0.0', restores_ref: 'aava-pre-update-good', taken_at: successJob.finished_at,
        covers: ['config', 'compose'], excludes_note: 'Call history and recordings are not touched.' };
    mount();
    await check();
    expect(within(card('Running')).getByText('v8.0.0')).toBeVisible();
    expect(within(card('Running')).getByText('Checkout v8.0.0 · main · 05cf7d6')).toBeVisible();
    expect(within(card('Running')).getByText('Verified packaged Admin build. Deployment time is not inferred from job history.')).toBeVisible();
    expect(within(card('Available')).getByRole('link', { name: 'Release notes' })).toHaveAttribute('href', expect.stringContaining('/releases/tag/v8.0.1'));
    expect(within(card('Last job')).getByText('Failed')).toBeVisible();
    expect(within(card('Last job')).getByText('exit 2')).toBeVisible();
    expect(within(card('Last job')).getByText('bad-job')).toBeVisible();
    expect(within(card('Last job')).getByRole('link', { name: 'Open its log' })).toHaveAttribute('href', '/?tab=jobs&job=bad-job');
    const point = card('Rollback point');
    expect(within(point).getByText('8.0.0')).toBeVisible();
    expect(within(point).getByText('config + compose')).toBeVisible();
    expect(within(point).getByText('job good-job')).toBeVisible();
    expect(within(point).getByText('Restores to')).toBeVisible();
    expect(within(point).getByText('Call history and recordings are not touched.')).toBeVisible();
    expect(within(point).getByRole('button', { name: 'Roll back →' })).toBeEnabled();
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
    expect(within(dialog).getByText(/An upgrade never installs optional services\. Installed AVA Bot is rebuilt last/)).toBeVisible();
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
    const job = within(screen.getByRole('list', { name: 'Update jobs' })).getAllByRole('listitem')[0];
    expect(within(job).getByText('Failed')).toBeVisible();
    expect(within(job).getByText(/^Web updater · \d{1,2} [A-Z][a-z]{2} \d{4} · 1 h ago · exit 2 · UI no · Rebuild ai_engine · Restart admin_ui · Files —$/)).toBeVisible();
    expect(within(job).getByRole('button', { name: "Rollback using this job's backup" })).toBeVisible();
    expect(within(job).getByRole('button', { name: 'Copy guarded rollback commands' })).toHaveAttribute('title', 'Copy guarded rollback commands');
    expect(screen.queryByRole('button', { name: 'Proceed' })).toBeNull();
});

it('puts nothing between the summary cards and the tabs, and shows a finished job only on the Last job card', async () => {
    localStorage.setItem('aava_update_job_id', 'bad-job');
    followedStatus = 'failed';
    history = [failedJob];
    mount();
    await check();
    await screen.findByText('Failed');
    expect(card('Rollback point').parentElement?.nextElementSibling).toBe(screen.getByRole('tablist'));
    expect(screen.queryByRole('region', { name: 'Current job' })).toBeNull();
    expect(screen.queryByText('tail of bad-job')).toBeNull();
    fireEvent.click(screen.getByRole('tab', { name: 'Jobs' }));
    expect(screen.queryByRole('region', { name: 'Current job' })).toBeNull();
    expect(screen.queryByText('tail of bad-job')).toBeNull();
});

it('Open its log opens the Jobs tab with that run expanded and its full log loaded', async () => {
    history = [failedJob, successJob];
    mount('/?tab=jobs&job=bad-job');
    await check();
    const runs = within(screen.getByRole('list', { name: 'Update jobs' })).getAllByRole('listitem');
    expect(await within(runs[0]).findByText('full log of bad-job')).toBeVisible();
    expect(within(runs[0]).getByRole('link', { name: 'Hide log' })).toHaveAttribute('href', '/?tab=jobs');
    expect(within(runs[1]).queryByText(/full log/)).toBeNull();
});

it('shows a running job under Proceed on Check & target and pinned on top of Jobs', async () => {
    localStorage.setItem('aava_update_job_id', 'live-job');
    mount();
    await check();
    const live = await screen.findByRole('region', { name: 'Current job' });
    expect(within(live).getByText('tail of live-job')).toBeVisible();
    expect(within(live).getByText('Live output (tail)')).toBeVisible();
    expect(within(live).getByRole('button', { name: 'Load full log' })).toBeVisible();
    const target = screen.getByRole('region', { name: 'Target and preview' });
    expect(target).toContainElement(live);
    expect(screen.getByRole('button', { name: 'Update running…' }).compareDocumentPosition(live) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    fireEvent.click(screen.getByRole('tab', { name: 'Jobs' }));
    const pinned = screen.getByRole('region', { name: 'Current job' });
    expect(pinned.compareDocumentPosition(screen.getByRole('region', { name: 'Recent runs' })) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
});


it('retains server-provided optional-service impact guidance in the confirmation', async () => {
    optionalImpact = 'Synthetic server guidance: AVA Bot is refreshed after Core.';
    mount();
    await check();
    await waitFor(() => expect(screen.getByRole('button', {name:'Proceed'})).toBeEnabled());
    fireEvent.click(screen.getByRole('button', {name:'Proceed'}));
    const dialog = await screen.findByRole('alertdialog');
    expect(dialog).toHaveTextContent(optionalImpact);
});


it('retains packaged identity when a ready updater image cannot start and blocks fresh previews', async () => {
    localStorage.setItem('aava_update_status', JSON.stringify({ local_version: 'v7.7.1' }));
    statusOverride = { running: { version: 'v8.0.2', head_sha: sha },
        local: { describe: 'v8.0.3', head_sha: 'b'.repeat(40), branch: 'main' }, local_status_available: false,
        remote: null, update_available: null, error: 'Local status unavailable: updater container could not start' };
    const original = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async (url, config) => url === '/api/system/updates/updater-image/status'
        ? { data: { status: { status: 'ready', message: 'Image is ready' } } } : original(url, config));
    mount();
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('Release check unavailable');
    expect(screen.getByText('Running v8.0.2')).toBeVisible();
    expect(within(card('Running')).getByText('Checkout v8.0.3 · main · bbbbbbb')).toBeVisible();
    expect(within(card('Available')).getByText('Unavailable')).toBeVisible();
    expect(screen.queryByText('No release found')).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Prepare for 8.0' })).not.toBeInTheDocument();
    for (const name of ['Proceed', 'Refresh preview']) expect(screen.getByRole('button', { name })).toBeDisabled();
    expect(vi.mocked(axios.get).mock.calls.some(([url]) => url === '/api/system/updates/plan')).toBe(false);
    expect(axios.post).not.toHaveBeenCalled();
});

it('shows failed remote lookup separately from an empty successful release lookup', async () => {
    statusOverride = { local: { describe: 'v8.0.2' }, running: { version: 'v8.0.2', head_sha: sha },
        local_status_available: true, remote: null, error: 'Remote release lookup timed out' };
    mount();
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('Release check unavailable');
    expect(screen.getByRole('button', { name: 'Proceed' })).toBeDisabled();
    statusOverride = { ...statusOverride, error: 'No v* tags found on remote' };
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('No release found');
    expect(within(card('Available')).getByText('None')).toBeVisible();
    expect(screen.queryByText('Up to date')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Proceed' })).toBeDisabled();
});

it('keeps a CLI outcome and private backup visible without inventing a deployment time or UI recovery', async () => {
    cliReceipts = [{ ...successJob, job_id: 'cli-' + 'c'.repeat(32), origin: 'cli', private_backup: true }];
    mount(); await check();
    expect(within(card('Last job')).getByText('Host CLI · v8.0.1')).toBeVisible();
    expect(within(card('Last job')).queryByRole('link')).not.toBeInTheDocument();
    expect(within(card('Running')).queryByText(/Updated/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('tab', { name: 'Jobs' }));
    const entry = within(screen.getByRole('list', { name: 'Update jobs' })).getAllByRole('listitem')[0];
    expect(within(entry).getByText(/Private backup recorded/)).toBeVisible();
    expect(within(entry).queryByRole('link')).not.toBeInTheDocument();
    expect(within(entry).queryByRole('button')).not.toBeInTheDocument();
    expect(vi.mocked(axios.get).mock.calls.some(([url]) => url.includes('/jobs/cli-'))).toBe(false);
});

it('reports an unavailable refresh instead of reusing the last successful release check', async () => {
    mount(); await check();
    const original = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async (url, config) => {
        if (url === '/api/system/updates/status') throw new Error('Synthetic transport failure');
        return original(url, config);
    });
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('Release check unavailable');
    expect(screen.queryByText('v8.0.1 available')).not.toBeInTheDocument();
    expect(within(card('Available')).queryByRole('link')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Proceed' })).toBeDisabled();
});


it('preserves legacy CLI recovery jobs that have a normal web job identity', async () => {
    history = [{ ...failedJob, origin: 'cli' }];
    mount(); await check();
    fireEvent.click(screen.getByRole('tab', { name: 'Jobs' }));
    const entry = within(screen.getByRole('list', { name: 'Update jobs' })).getAllByRole('listitem')[0];
    expect(within(entry).getByRole('link', { name: 'Open log' })).toBeVisible();
    expect(within(entry).getByRole('button', { name: "Rollback using this job's backup" })).toBeEnabled();
});

it('does not describe cached or checkout identity as the running build', async () => {
    localStorage.setItem('aava_update_status', JSON.stringify({ local_version: 'v8.0.1' }));
    statusOverride = { local: { describe: 'v8.0.2-1-gaaaaaaa', deployed_tag: 'v8.0.2', head_sha: sha }, running: null,
        remote: { latest_tag: 'v8.0.2' }, update_available: false };
    mount(); fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('Up to date (v8.0.2)');
    expect(screen.getByText('Running build unverified')).toBeVisible();
    expect(within(card('Running')).getByText('Checkout v8.0.2-1-gaaaaaaa · aaaaaaa')).toBeVisible();
    expect(screen.queryByText('Running v8.0.1')).not.toBeInTheDocument();
});


it('previews Main and Advanced after a successful empty tag query while Stable stays disabled', async () => {
    statusOverride = { local: { describe: 'v8.0.2', branch: 'main', head_sha: sha }, running: { version: 'v8.0.2', head_sha: sha },
        local_status_available: true, remote: null, error: 'No v* tags found on remote' };
    const original = vi.mocked(axios.get).getMockImplementation()!;
    vi.mocked(axios.get).mockImplementation(async (url, config) => url === '/api/system/updates/branches'
        ? { data: { branches: ['main', 'feature-test'] } } : original(url, config));
    mount(); fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('No release found');
    expect(screen.getByRole('button', { name: 'Proceed' })).toBeDisabled();
    expect(vi.mocked(axios.get).mock.calls.some(([url]) => url === '/api/system/updates/plan')).toBe(false);
    fireEvent.click(screen.getByRole('radio', { name: /Main \(hotfixes\)/ }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Proceed' })).toBeEnabled());
    expect(axios.get).toHaveBeenCalledWith('/api/system/updates/plan', expect.objectContaining({ params: expect.objectContaining({ ref: 'main' }) }));
    fireEvent.click(screen.getByRole('radio', { name: /Advanced/ }));
    const branch = await screen.findByRole('combobox', { name: 'Target branch' });
    await waitFor(() => expect(branch).toBeEnabled());
    fireEvent.change(branch, { target: { value: 'feature-test' } });
    await waitFor(() => expect(screen.getByRole('button', { name: 'Proceed' })).toBeEnabled());
    expect(axios.get).toHaveBeenCalledWith('/api/system/updates/plan', expect.objectContaining({ params: expect.objectContaining({ ref: 'feature-test' }) }));
    fireEvent.click(screen.getByRole('radio', { name: /Stable/ }));
    expect(screen.getByRole('button', { name: 'Proceed' })).toBeDisabled();
});

it('retains an eligible web rollback point when ten newer CLI receipts lead the display', async () => {
    history = [successJob];
    cliReceipts = Array.from({ length: 10 }, (_, n) => ({ job_id: 'cli-' + n.toString(16).padStart(32, '0'),
        origin: 'cli', status: 'success', ref: 'v8.0.1', finished_at: new Date(Date.now() - n * 60000).toISOString() }));
    rollbackPoint = { available: true, job_id: successJob.job_id, restores_version: '8.0.0', restores_ref: successJob.pre_update_branch,
        taken_at: successJob.finished_at, covers: [], excludes_note: null };
    mount(); await check();
    await waitFor(() => expect(within(card('Rollback point')).getByRole('button', { name: 'Roll back →' })).toBeEnabled());
    expect(within(card('Last job')).getByText('Host CLI · v8.0.1')).toBeVisible();
    fireEvent.click(within(card('Rollback point')).getByRole('button', { name: 'Roll back →' }));
    const dialog = await screen.findByRole('alertdialog');
    expect(within(dialog).getByText('Roll back to 8.0.0?')).toBeVisible();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Roll back' }));
    const guard = await screen.findByText('Active-Call Safety');
    fireEvent.click(within(guard.closest('[role="alertdialog"]') as HTMLElement).getByRole('button', { name: 'Keep Guard' }));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/updates/rollback', { from_job_id: successJob.job_id, force_active_calls: false }));
});

it('requires an independent branch preview after a diverged stable comparison', async () => {
    statusOverride = { local: { describe: 'v8.0.2', branch: 'main', head_sha: sha },
        local_status_available: true, stable_diverged: true, remote: { latest_tag: 'v8.0.3' },
        error: 'Local branch diverged from latest release (run plan for details)' };
    mount(); fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('Checkout diverged from v8.0.3');
    expect(screen.getByRole('button', { name: 'Proceed' })).toBeDisabled();
    expect(vi.mocked(axios.get).mock.calls.some(([url]) => url === '/api/system/updates/plan')).toBe(false);
    fireEvent.click(screen.getByRole('radio', { name: /Main \(hotfixes\)/ }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Proceed' })).toBeEnabled());
    expect(axios.get).toHaveBeenCalledWith('/api/system/updates/plan', expect.objectContaining({ params: expect.objectContaining({ ref: 'main' }) }));
    expect(axios.post).not.toHaveBeenCalled();
});

it('keeps verified web recovery independent of an unavailable release helper', async () => {
    history = [successJob];
    rollbackPoint = { available: true, job_id: successJob.job_id, restores_version: '8.0.0', restores_ref: successJob.pre_update_branch,
        taken_at: successJob.finished_at, covers: [], excludes_note: null };
    statusOverride = { local: { describe: 'v8.0.2', head_sha: sha }, local_status_available: false, error: 'Updater unavailable' };
    mount(); fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('Release check unavailable');
    expect(screen.getByRole('button', { name: 'Proceed' })).toBeDisabled();
    await waitFor(() => expect(within(card('Rollback point')).getByRole('button', { name: 'Roll back →' })).toBeEnabled());
    expect(axios.post).not.toHaveBeenCalled();
});
