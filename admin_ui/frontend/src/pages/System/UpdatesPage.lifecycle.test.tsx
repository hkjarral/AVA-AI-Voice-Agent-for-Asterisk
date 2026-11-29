// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import axios, { type AxiosError, type AxiosRequestConfig } from 'axios';
import { MemoryRouter } from 'react-router-dom';
import UpdatesPage from './UpdatesPage';
import { getActivity } from '../../components/ui/notify';

const mocks = vi.hoisted(() => ({ confirm: vi.fn() }));
vi.mock('axios');
vi.mock('../../hooks/useConfirmDialog', () => ({ useConfirmDialog: () => ({ confirm: mocks.confirm }) }));
type Reply = { data: unknown };
const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
};
const plan = (ref: string): Reply => ({ data: { plan: {
  ref, relation: 'behind', dirty: false, active_calls: 0, active_calls_reachable: true,
  services_rebuild: [`synthetic-${ref}`], services_restart: [], changed_file_count: 1,
} } });
const failedJob = { pre_update_sha: 'a'.repeat(40), rollback_source: { available: true, expected_sha: 'a'.repeat(40), actual_sha: 'a'.repeat(40) }, job_id: 'old-job', status: 'failed', pre_update_branch: 'synthetic-backup', backup_dir_rel: 'synthetic-backup-dir' };
let loadPlan: (config?: AxiosRequestConfig) => Promise<Reply>;
let loadJob: (id: string) => Promise<Reply>;
let loadFullLog: () => Promise<Reply>;
let loadHistory: () => Promise<Reply>;
let loadBranches: () => Promise<Reply>;
let loadStatus: () => Promise<Reply>;
let poll: (() => Promise<unknown>) | null;

beforeEach(() => {
  vi.resetAllMocks();
  localStorage.clear();
  mocks.confirm.mockResolvedValue(true);
  vi.mocked(axios.isAxiosError).mockImplementation((error): error is AxiosError => Boolean(error?.isAxiosError));
  poll = null;
  for (const method of ['setInterval', 'setTimeout'] as const) {
    const original = window[method];
    vi.spyOn(window, method).mockImplementation(((handler: TimerHandler, delay?: number, ...args: unknown[]) => {
      if (delay === 2000) {
        poll = handler as () => Promise<unknown>;
        return 1;
      }
      return original(handler, delay, ...args);
    }) as typeof window[typeof method]);
  }
  loadPlan = async config => plan(config?.params.ref || 'v-fixture');
  loadJob = async id => ({ data: { job: { ...failedJob, job_id: id }, log_tail: `synthetic log ${id}` } });
  loadFullLog = async () => ({ data: { log: 'synthetic full old log' } });
  loadHistory = async () => ({ data: { jobs: [failedJob] } });
  loadBranches = async () => ({ data: { branches: ['main', 'fixture-branch'] } });
  loadStatus = async () => ({ data: { local: { branch: 'main', head_sha: 'synthetic-old', describe: 'fixture' }, remote: { latest_tag: 'v-fixture' } } });
  vi.mocked(axios.get).mockImplementation(async (url, config) => {
    if (url === '/api/system/updates/status') return loadStatus();
    if (url === '/api/system/updates/plan') return loadPlan(config);
    if (url === '/api/system/updates/history') return loadHistory();
    if (url === '/api/system/updates/branches') return loadBranches();
    if (url === '/api/system/updates/updater-image/status') return { data: { status: { status: 'idle' } } };
    if (url.endsWith('/log')) return loadFullLog();
    const match = url.match(/^\/api\/system\/updates\/jobs\/([^/]+)$/);
    if (match) return loadJob(match[1]);
    throw new Error(`Unexpected fixture GET: ${url}`);
  });
  vi.mocked(axios.post).mockResolvedValue({ data: { job_id: 'new-job' } });
});
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });
const main = () => onCheck() ?? fireEvent.click(screen.getByRole('radio', { name: /Main \(hotfixes\)/ }));
const stable = () => onCheck() ?? fireEvent.click(screen.getByRole('radio', { name: /Stable/ }));
const proceed = () => onCheck() ?? screen.getByRole('button', { name: 'Proceed' });
// A finished job's log opens from the Last job card: Jobs tab with that run expanded.
const openRun = (id = 'old-job') => render(<MemoryRouter initialEntries={[`/?tab=jobs&job=${id}`]}><UpdatesPage /></MemoryRouter>);
const check = async () => {
  onCheck();
  fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
  await screen.findByText('synthetic-v-fixture', {}, { timeout: 5000 });
};
// Jobs live on their own tab (S13); switching keeps page state.
const showTab = (name: string) => {
  const tab = screen.queryByRole('tab', { name });
  if (tab && tab.getAttribute('aria-selected') !== 'true') fireEvent.click(tab);
};
const onJobs = () => showTab('Jobs');
const onCheck = () => showTab('Check & target');
const flush = async (work: () => void) => act(async () => { work(); });
const jobReads = (id: string) => vi.mocked(axios.get).mock.calls.filter(([url]) => url === `/api/system/updates/jobs/${id}`);
const tick = async () => act(async () => { await poll?.(); });
const readFailure = (status: number) => Object.assign(new Error(`Synthetic HTTP ${status}`), { isAxiosError: true, response: { status, data: {} } });

describe('ownership refusal recovery notice', () => {
  const refusal = (kind: string) => `ERR: checkout owner UID 1000 differs from ${kind} owner UID 0 at /synthetic/install/.git/index; use host CLI recovery`;
  const guide = 'https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/UPGRADE_8.md#update-file-ownership';
  const previewFailure = (message: string) => {
    const error = readFailure(500);
    error.response.data = {detail: `Failed to compute update plan.\n\nUpdater error:\n${message}\n\nRecovery (run these commands in a host SSH shell):\necho legacy-recovery\n\nUse --local-changes=overwrite only after preserving any local source edits.`};
    return error;
  };

  it.each(['Git metadata', 'updater state'])('explains a %s preview refusal in the existing recovery card', async kind => {
    loadPlan = async () => { throw previewFailure(refusal(kind)); };
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', {name:'Check updates'}));
    const notice = await screen.findByRole('note', {name:'Update file ownership recovery'});
    expect(within(notice).getByRole('heading', {name:'Update file permissions need attention'})).toBeInTheDocument();
    expect(within(notice).getByRole('list').children).toHaveLength(3);
    expect(within(notice).getByRole('link', {name:'Follow the update ownership recovery steps'})).toHaveAttribute('href', guide);
    expect(screen.queryByRole('button', {name:'Copy recovery commands'})).not.toBeInTheDocument();
    expect(screen.getByText('Technical details')).toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
    expect(proceed()).toBeDisabled();
  });

  it.each(['Git metadata', 'updater state'])('recognises the %s refusal when it is present in selected failed-job output', async kind => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const output = kind === 'Git metadata' ? 'Synthetic runner output' : refusal(kind);
    loadJob = async () => ({data:{job:{...failedJob, failure_reason:kind === 'Git metadata' ? refusal(kind) : 'Runner stopped'}, log_tail:output}});
    loadFullLog = async () => ({data:{log:output}});
    openRun();
    const notice = await screen.findByRole('note', {name:'Update file ownership recovery'});
    expect(within(notice).getByRole('link')).toHaveAttribute('href', guide);
    expect(screen.getAllByRole('note', {name:'Update file ownership recovery'})).toHaveLength(1);
    expect(screen.queryByRole('region', {name:'Update failure'})).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('recognises an ownership refusal revealed only by the full job log opened from Last job', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const full = deferred<Reply>();
    loadFullLog = async () => full.promise;
    openRun();
    await screen.findByText('synthetic log old-job');
    expect(screen.queryByRole('note', {name:'Update file ownership recovery'})).not.toBeInTheDocument();
    await flush(() => full.resolve({data:{log:refusal('updater state')}}));
    await screen.findByRole('note', {name:'Update file ownership recovery'});
    expect(axios.post).not.toHaveBeenCalled();
  });

  it.each([
    'ERR: checkout owner UID 1000 differs from tracked path owner UID 0 at /synthetic/file; use host CLI recovery',
    'ERR: cannot inspect Git metadata ownership; use host CLI recovery',
    'Git metadata owner differs',
    'Permission denied',
  ])('keeps unrelated preview errors on their existing recovery path: %s', async message => {
    loadPlan = async () => { throw previewFailure(message); };
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', {name:'Check updates'}));
    await screen.findByText('Update preview failed');
    expect(screen.queryByRole('note', {name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(screen.getByRole('button', {name:'Copy recovery commands'})).toBeInTheDocument();
  });

  it('copies a qualified template instead of server-provided legacy commands', async () => {
    vi.stubGlobal('isSecureContext', true);
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', {configurable:true, value:{writeText}});
    loadPlan = async () => { throw previewFailure(refusal('Git metadata')); };
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', {name:'Check updates'}));
    const notice = await screen.findByRole('note', {name:'Update file ownership recovery'});
    fireEvent.click(within(notice).getByRole('button', {name:'Copy recovery command template'}));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const copied = writeText.mock.calls[0][0] as string;
    expect(copied).toContain('REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG');
    expect(copied).toContain('/REPLACE_WITH_CONFIRMED_INSTALLATION_PATH');
    expect(copied).toContain('scripts/update-recover.sh');
    expect(copied).not.toContain('legacy-recovery');
    expect(within(notice).getByText(/Replace both placeholders/)).toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('offers the same template in a manual-copy prompt when clipboard copying fails', async () => {
    vi.stubGlobal('isSecureContext', false);
    const prompt = vi.spyOn(window, 'prompt').mockReturnValue(null);
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({data:{job:failedJob,log_tail:refusal('updater state')}});
    loadFullLog = async () => ({data:{log:refusal('updater state')}});
    openRun();
    const notice = await screen.findByRole('note', {name:'Update file ownership recovery'});
    fireEvent.click(within(notice).getByRole('button', {name:'Copy recovery command template'}));
    await waitFor(() => expect(prompt).toHaveBeenCalledWith('Copy recovery command template:', expect.stringContaining('REPLACE_WITH_VERIFIED_8_X_RELEASE_OR_RC_TAG')));
    expect(axios.post).not.toHaveBeenCalled();
  });

  it.each(['success', 'running', 'cancelled'])('does not turn a %s job historical refusal into a recovery notice', async status => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({data:{job:{...failedJob,status},log_tail:refusal('Git metadata')}});
    loadFullLog = async () => ({data:{log:refusal('Git metadata')}});
    openRun();
    await screen.findByText(refusal('Git metadata'));
    expect(screen.queryByRole('note', {name:'Update file ownership recovery'})).not.toBeInTheDocument();
  });

  it.each(['starting', 'stale'])('does not invent an ownership diagnosis for a guard exit exposed only as %s with no durable output', async status => {
    // The runner ownership guard precedes JOB_LOG_PATH and tee. A detached
    // guard exit may leave only the API reservation, then its stale read view.
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({data:{job:{job_id:'old-job',status,recorded_status:'starting',
      ...(status === 'stale' ? {stale:true,failure_reason:'job heartbeat/log output stopped before completion'} : {})},log_tail:null}});
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await screen.findByText('No output yet.');
    expect(screen.queryByRole('note', {name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('keeps ordinary failed-build evidence and actions despite an earlier ownership log line', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({data:{job:{...failedJob, failed_stage:'docker_failure', failure_reason:'An image build failed',
      build_failure:{old_services_healthy:true,settings_match:true,target_on_disk:true},
      build_retry:{available:true,binding:{source_job_id:'old-job'}}},log_tail:refusal('Git metadata')}});
    openRun();
    await screen.findByRole('region', {name:'Update failure'});
    expect((onJobs(), screen.getByRole('button', { name: 'Retry the build' }))).toBeInTheDocument();
    expect(screen.queryByRole('note', {name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('ignores an earlier ownership line when a failed job ends with another error', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({data:{job:{...failedJob,failure_reason:'Another failure'},log_tail:refusal('Git metadata')+'\nERR: another failure'}});
    openRun();
    await screen.findByRole('region', {name:'Update failure'});
    expect(screen.queryByRole('note', {name:'Update file ownership recovery'})).not.toBeInTheDocument();
  });

  it('clears the notice when a fresh preview succeeds', async () => {
    loadPlan = async () => { throw previewFailure(refusal('Git metadata')); };
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', {name:'Check updates'}));
    await screen.findByRole('note', {name:'Update file ownership recovery'});
    loadPlan = async () => plan('v-fixture');
    fireEvent.click(screen.getByRole('button', {name:'Refresh preview'}));
    await screen.findByText('synthetic-v-fixture');
    expect(screen.queryByRole('note', {name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('shows one notice when both preview and job report ownership refusals', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({data:{job:failedJob, log_tail:refusal('updater state')}});
    loadFullLog = async () => ({data:{log:refusal('updater state')}});
    loadPlan = async () => { throw previewFailure(refusal('Git metadata')); };
    openRun();
    await screen.findByRole('note', {name:'Update file ownership recovery'});
    onCheck();
    fireEvent.click(screen.getByRole('button', {name:'Check updates'}));
    await screen.findByText('Technical details');
    expect(screen.getAllByRole('note', {name:'Update file ownership recovery'})).toHaveLength(1);
    onJobs();
    expect(screen.queryAllByRole('note', {name:'Update file ownership recovery'})).toHaveLength(0);
    expect(axios.post).not.toHaveBeenCalled();
  });
});

describe('update preview ownership', () => {
  it('ignores a late release preview after the main preview is ready', async () => {
    const old = deferred<Reply>();
    loadPlan = async config => config?.params.ref === 'v-fixture' ? old.promise : plan('main');
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/system/updates/plan', expect.anything()));
    main();
    await screen.findByText('synthetic-main');
    await flush(() => old.resolve(plan('v-fixture')));
    expect(screen.queryByText('synthetic-v-fixture')).not.toBeInTheDocument();
    expect(screen.getByText('synthetic-main')).toBeInTheDocument();
  });

  it('hides a previous preview and blocks Proceed while the next preview is pending', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const pending = deferred<Reply>();
    loadPlan = async () => pending.promise;
    main();
    expect(screen.queryByText('synthetic-v-fixture')).not.toBeInTheDocument();
    expect(proceed()).toBeDisabled();
    await flush(() => pending.resolve(plan('main')));
    await screen.findByText('synthetic-main');
    expect(proceed()).toBeEnabled();
  });

  it('invalidates confirmation if the target changes before acceptance', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const confirmation = deferred<boolean>();
    mocks.confirm.mockReturnValue(confirmation.promise);
    fireEvent.click(proceed());
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
    main();
    await screen.findByText('synthetic-main');
    await flush(() => confirmation.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('rejects an obsolete preview after a release to main to release round trip', async () => {
    const old = deferred<Reply>();
    let releases = 0;
    loadPlan = async config => config?.params.ref === 'v-fixture' && ++releases === 1 ? old.promise : plan(config?.params.ref);
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await waitFor(() => expect(releases).toBe(1));
    main(); await screen.findByText('synthetic-main');
    stable(); await screen.findByText('synthetic-v-fixture');
    await flush(() => old.reject(new Error('Obsolete release failure')));
    expect(screen.queryByText('Obsolete release failure')).not.toBeInTheDocument();
    expect(proceed()).toBeEnabled();
  });

  it('clears a failed manual preview and recovers with a read-only retry', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadPlan = async () => { throw new Error('Synthetic preview failure'); };
    fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
    await screen.findByText('Synthetic preview failure');
    expect(screen.queryByText('synthetic-v-fixture')).not.toBeInTheDocument();
    expect(proceed()).toBeDisabled();
    loadPlan = async () => plan('v-fixture');
    fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
    await screen.findByText('synthetic-v-fixture');
    expect(proceed()).toBeEnabled();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it.each(['ui', 'cli', 'cli path', 'preview refresh', 'status refresh'] as const)('invalidates confirmation after changing %s', async setting => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const confirmation = deferred<boolean>();
    mocks.confirm.mockReturnValue(confirmation.promise);
    fireEvent.click(proceed());
    if (setting === 'ui') fireEvent.click(screen.getByRole('switch', { name: 'Update UI too' }));
    else if (setting === 'cli') fireEvent.click(screen.getByRole('switch', { name: 'Update agent CLI too' }));
    else if (setting === 'cli path') fireEvent.change(screen.getByLabelText('Agent CLI install path'), { target: { value: '/synthetic/agent' } });
    else if (setting === 'preview refresh') fireEvent.click(screen.getByRole('button', { name: 'Refresh preview' }));
    else fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await flush(() => confirmation.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('invalidates a confirmation even after returning to the original target', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const confirmation = deferred<boolean>();
    mocks.confirm.mockReturnValue(confirmation.promise);
    fireEvent.click(proceed());
    main(); await screen.findByText('synthetic-main');
    stable(); await screen.findByText('synthetic-v-fixture');
    await flush(() => confirmation.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('uses the same captured options for confirmation and the accepted write', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    main(); await screen.findByText('synthetic-main');
    fireEvent.click(screen.getByRole('switch', { name: 'Update UI too' }));
    await waitFor(() => expect(proceed()).toBeEnabled());
    fireEvent.change(screen.getByLabelText('Agent CLI install path'), { target: { value: ' /synthetic/agent ' } });
    fireEvent.click(proceed());
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/updates/run', {
      include_ui: false, ref: 'main', checkout: true, local_changes: 'abort', update_cli_host: true,
      cli_install_path: '/synthetic/agent', force_active_calls: false,
    }));
    expect(mocks.confirm.mock.calls[0][0].description).toContain('Update UI: no');
    expect(localStorage.getItem('aava_update_job_id')).toBe('new-job');
  });

  it.each([2, null])('preserves dirty-tree and active-call guards with %s active calls', async activeCalls => {
    const guarded = plan('v-fixture').data as { plan: Record<string, unknown> };
    Object.assign(guarded.plan, { dirty: true, active_calls: activeCalls, active_calls_reachable: activeCalls !== null });
    loadPlan = async () => ({ data: guarded });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    expect(proceed()).toBeDisabled();
    fireEvent.click(screen.getByRole('radio', { name: /Retain local changes/ }));
    await screen.findByText('synthetic-v-fixture');
    expect(proceed()).toBeDisabled();
    fireEvent.click(screen.getByRole('checkbox', { name: /Allow update to restart/ }));
    expect(proceed()).toBeEnabled();
    fireEvent.click(proceed());
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/updates/run', expect.objectContaining({ local_changes: 'retain', force_active_calls: true })));
  });
});

describe('updater action and job lifecycle', () => {
  it('locks repeated update clicks while confirmation is pending', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const confirmation = deferred<boolean>();
    mocks.confirm.mockReturnValue(confirmation.promise);
    fireEvent.click(proceed());
    fireEvent.click(proceed());
    // The impact summary is read before the dialog opens; the lock holds meanwhile.
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
    await flush(() => confirmation.resolve(false));
  });

  it('does not submit an update accepted after unmount', async () => {
    const view = render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const confirmation = deferred<boolean>();
    mocks.confirm.mockReturnValue(confirmation.promise);
    fireEvent.click(proceed());
    view.unmount();
    await flush(() => confirmation.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('rejects a full log from the previous job after a rollback starts', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const oldLog = deferred<Reply>();
    loadFullLog = async () => oldLog.promise;
    loadJob = async id => ({ data: { job: id === 'old-job' ? failedJob : { job_id: id, status: 'running' }, log_tail: `synthetic log ${id}` } });
    openRun();
    await screen.findByText('synthetic log old-job');
    await check();
    fireEvent.click((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await screen.findByText('synthetic log new-job');
    await flush(() => oldLog.resolve({ data: { log: 'obsolete full log' } }));
    const live = screen.getByRole('region', { name: 'Current job' });
    expect(within(live).queryByText('obsolete full log')).not.toBeInTheDocument();
    expect(within(live).getByText('synthetic log new-job')).toBeInTheDocument();
  });

  it('blocks a new action until a restored job state is known', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const pending = deferred<Reply>();
    loadJob = async () => pending.promise;
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
    expect((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" }))).toBeDisabled();
    await flush(() => pending.resolve({ data: { job: failedJob, log_tail: 'restored terminal job' } }));
    await waitFor(() => expect(proceed()).toBeEnabled());
  });

  it('does not overlap slow job reads, and stops polling at a terminal result', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const pending = deferred<Reply>();
    loadJob = async () => pending.promise;
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await waitFor(() => expect(jobReads('old-job')).toHaveLength(1));
    await act(async () => { void poll?.(); void poll?.(); });
    expect(jobReads('old-job')).toHaveLength(1);
    await flush(() => pending.resolve({ data: { job: { job_id: 'old-job', status: 'running' }, log_tail: 'working' } }));
    await screen.findByText('working');
    const timers = vi.mocked(window.setTimeout).mock.calls.filter(([, delay]) => delay === 2000).length;
    loadJob = async () => ({ data: { job: { ...failedJob, status: 'success' }, log_tail: 'finished' } });
    await tick();
    // The live tail goes away once the job finishes; its log opens from the Last job card.
    await waitFor(() => expect(screen.queryByText('working')).not.toBeInTheDocument());
    expect(screen.queryByText('finished')).not.toBeInTheDocument();
    expect(vi.mocked(window.setTimeout).mock.calls.filter(([, delay]) => delay === 2000)).toHaveLength(timers);
  });

  it('keeps unknown job state locked during failure and recovers without resubmission', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => { throw readFailure(503); };
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    await screen.findByText(/Waiting for Admin UI\/update job/);
    expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
    loadJob = async () => ({ data: { job: failedJob, log_tail: 'reconnected' } });
    await tick();
    await waitFor(() => expect(proceed()).toBeEnabled());
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('keeps transient 404s locked, then forgets a repeatedly missing job', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => { throw readFailure(404); };
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    expect(localStorage.getItem('aava_update_job_id')).toBe('old-job');
    expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
    for (let i = 0; i < 9; i++) await tick();
    const missing = await screen.findByText('Update job not found (may be stale or pruned).');
    // A run result is a recorded toast; nothing is inserted above the tabs.
    expect(missing.closest('[role="alert"]')).toHaveAttribute('aria-live', 'assertive');
    expect(screen.getByRole('tablist').parentElement).not.toHaveTextContent('Update job not found');
    expect(getActivity().entries[0]?.message).toBe('Update job not found (may be stale or pruned).');
    expect(localStorage.getItem('aava_update_job_id')).toBeNull();
    expect(proceed()).toBeEnabled();
  });

  it('aborts reads and stops scheduling polls on unmount', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const pending = deferred<Reply>();
    loadJob = async () => pending.promise;
    const view = render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await waitFor(() => expect(jobReads('old-job')).toHaveLength(1));
    const signal = jobReads('old-job')[0][1]?.signal;
    view.unmount();
    expect(signal?.aborted).toBe(true);
    const timers = vi.mocked(window.setTimeout).mock.calls.length;
    await flush(() => pending.resolve({ data: { job: failedJob } }));
    expect(vi.mocked(window.setTimeout).mock.calls).toHaveLength(timers);
  });

  it('retains a server-accepted job ID when the write finishes after unmount', async () => {
    const receipt = deferred<Reply>();
    vi.mocked(axios.post).mockReturnValue(receipt.promise);
    const view = render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    fireEvent.click(proceed());
    await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
    view.unmount();
    await flush(() => receipt.resolve({ data: { job_id: 'accepted-after-unmount' } }));
    expect(localStorage.getItem('aava_update_job_id')).toBe('accepted-after-unmount');
  });

  it('follows an accepted job even if browser recovery storage is full', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const setItem = localStorage.setItem;
    vi.spyOn(localStorage, 'setItem').mockImplementation(function (this: Storage, key, value) {
      if (key === 'aava_update_job_id') throw new DOMException('Synthetic storage quota', 'QuotaExceededError');
      setItem.call(this, key, value);
    });
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    loadJob = async id => ({ data: { job: { job_id: id, status: 'running' }, log_tail: 'accepted with storage unavailable' } });
    fireEvent.click(proceed());
    await screen.findByText('accepted with storage unavailable');
    expect(localStorage.getItem('aava_update_job_id')).toBeNull();
    expect(console.warn).toHaveBeenCalled();
    expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(screen.queryByText('Synthetic storage quota')).not.toBeInTheDocument();
  });

  it('shares the action lock between update and rollback confirmations', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const confirmation = deferred<boolean>();
    mocks.confirm.mockReturnValue(confirmation.promise);
    fireEvent.click(proceed());
    expect((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" }))).toBeDisabled();
    fireEvent.click((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
    await flush(() => confirmation.resolve(false));
    expect(proceed()).toBeEnabled();
  });

  it('keeps rollback active-call protection when the override is declined', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    mocks.confirm.mockResolvedValueOnce(true).mockResolvedValueOnce(false);
    fireEvent.click((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/updates/rollback', { from_job_id: 'old-job', force_active_calls: false }));
  });

  it('releases the action lock on submission failure and retries only on another explicit acceptance', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    vi.mocked(axios.post).mockRejectedValueOnce(readFailure(503));
    fireEvent.click(proceed());
    await screen.findByText(/Synthetic HTTP 503/);
    expect(proceed()).toBeEnabled();
    expect(axios.post).toHaveBeenCalledTimes(1);
    fireEvent.click(proceed());
    await waitFor(() => expect(localStorage.getItem('aava_update_job_id')).toBe('new-job'));
    expect(axios.post).toHaveBeenCalledTimes(2);
    expect(mocks.confirm).toHaveBeenCalledTimes(2);
  });

  it('cancels rollback before the active-call dialog when its first confirmation is declined', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    mocks.confirm.mockResolvedValueOnce(false);
    fireEvent.click((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await waitFor(() => expect(proceed()).toBeEnabled());
    expect(mocks.confirm).toHaveBeenCalledTimes(1);
    expect(axios.post).not.toHaveBeenCalled();
  });

  it.each(['target', 'ui', 'cli path'] as const)('reports a submitted update failure after changing %s', async change => {
    const submission = deferred<Reply>();
    vi.mocked(axios.post).mockReturnValue(submission.promise);
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    fireEvent.click(proceed());
    await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
    if (change === 'target') main();
    else if (change === 'ui') fireEvent.click(screen.getByRole('switch', { name: 'Update UI too' }));
    else fireEvent.change(screen.getByLabelText('Agent CLI install path'), { target: { value: '/synthetic/changed-agent' } });
    await flush(() => submission.reject(readFailure(503)));
    await screen.findByText('Update to v-fixture failed: Synthetic HTTP 503');
    expect(proceed()).toBeEnabled();
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it.each(['unmount', 'removed backup'] as const)('invalidates a rollback confirmation after %s', async change => {
    const view = render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const confirmation = deferred<boolean>();
    mocks.confirm.mockResolvedValueOnce(true).mockReturnValueOnce(confirmation.promise);
    fireEvent.click((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(2));
    if (change === 'unmount') view.unmount();
    else {
      loadHistory = async () => ({ data: { jobs: [] } });
      fireEvent.click((onJobs(), screen.getByRole('button', { name: 'Refresh history' })));
      await screen.findByText('No recent runs yet.');
    }
    await flush(() => confirmation.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
  });
});

describe('updater metadata ownership', () => {
  it('preserves the operator branch selection when a slow branch refresh finishes', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    fireEvent.click(screen.getByRole('radio', { name: /Advanced/ }));
    const branch = await screen.findByRole('combobox', { name: 'Target branch' });
    await waitFor(() => expect(branch).toBeEnabled());
    const pending = deferred<Reply>();
    loadBranches = async () => pending.promise;
    fireEvent.click(screen.getByRole('button', { name: 'Refresh branches' }));
    fireEvent.change(branch, { target: { value: 'fixture-branch' } });
    await screen.findByText('synthetic-fixture-branch');
    await flush(() => pending.resolve({ data: { branches: ['main', 'fixture-branch'] } }));
    expect(branch).toHaveValue('fixture-branch');
    expect(screen.getByText('synthetic-fixture-branch')).toBeInTheDocument();
  });

  it('aborts an older branch read and ignores its late failure', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    fireEvent.click(screen.getByRole('radio', { name: /Advanced/ }));
    await waitFor(() => expect(screen.getByRole('combobox', { name: 'Target branch' })).toBeEnabled());
    const old = deferred<Reply>();
    loadBranches = async () => old.promise;
    fireEvent.click(screen.getByRole('button', { name: 'Refresh branches' }));
    const signal = vi.mocked(axios.get).mock.calls.filter(([url]) => url.endsWith('/branches')).slice(-1)[0][1]?.signal;
    loadBranches = async () => ({ data: { branches: ['main', 'new-fixture-branch'] } });
    fireEvent.click(screen.getByRole('button', { name: 'Refresh branches' }));
    await screen.findByRole('option', { name: 'new-fixture-branch' });
    expect(signal?.aborted).toBe(true);
    await flush(() => old.reject(new Error('obsolete branch failure')));
    expect(screen.queryByText('obsolete branch failure')).not.toBeInTheDocument();
  });

  it('ignores an obsolete history read after a new check refreshed history', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const oldHistory = deferred<Reply>();
    loadHistory = async () => oldHistory.promise;
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await waitFor(() => expect(jobReads('old-job')).toHaveLength(1));
    loadHistory = async () => ({ data: { jobs: [{ ...failedJob, ref: 'new-history-ref' }] } });
    await check();
    onJobs();
    await screen.findAllByText('new-history-ref');
    await flush(() => oldHistory.resolve({ data: { jobs: [{ ...failedJob, ref: 'obsolete-history-ref' }] } }));
    expect(screen.queryByText('obsolete-history-ref')).not.toBeInTheDocument();
    expect(screen.getAllByText('new-history-ref').length).toBeGreaterThan(0);
  });

  it('aborts an unfinished status check without persisting its late result after unmount', async () => {
    const pending = deferred<Reply>();
    loadStatus = async () => pending.promise;
    const view = render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    const signal = vi.mocked(axios.get).mock.calls.find(([url]) => url.endsWith('/status'))?.[1]?.signal;
    view.unmount();
    expect(signal?.aborted).toBe(true);
    await flush(() => pending.resolve({ data: { local: {}, remote: { latest_tag: 'obsolete' } } }));
    expect(localStorage.getItem('aava_update_status')).toBeNull();
    expect(axios.get).not.toHaveBeenCalledWith('/api/system/updates/plan', expect.anything());
  });
});

describe('uncertain submission recovery', () => {
  it.each(['update', 'rollback'] as const)('follows the unique active server job after a lost %s response', async action => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadHistory = async () => ({ data: { jobs: [{ job_id: 'reserved-job', status: 'starting' }, failedJob] } });
    loadJob = async id => ({ data: { job: { job_id: id, status: 'running' }, log_tail: 'reserved server job' } });
    vi.mocked(axios.post).mockRejectedValueOnce(readFailure(503));
    fireEvent.click(action === 'update' ? proceed() : (onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await screen.findByText('reserved server job');
    expect(localStorage.getItem('aava_update_job_id')).toBe('reserved-job');
    expect(screen.getByText(/Following job reserved-job from Recent Runs/)).toBeInTheDocument();
    expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it.each(['update', 'rollback'] as const)('keeps the %s rejection visible while following the confirmed active job after a conflict', async action => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadHistory = async () => ({ data: { jobs: [{ job_id: 'other-operator-job', status: 'running' }] } });
    loadJob = async id => ({ data: { job: { job_id: id, status: 'running' }, log_tail: 'other operator progress' } });
    const rejection = readFailure(409);
    rejection.response.data = { detail: 'Another update job is already running: other-operator-job' };
    vi.mocked(axios.post).mockRejectedValueOnce(rejection);
    fireEvent.click(action === 'update' ? proceed() : (onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await screen.findByText('other operator progress');
    expect(screen.getByText(/Following job other-operator-job from Recent Runs. No action was repeated./)).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('Another update job is already running: other-operator-job');
    await tick();
    expect(screen.getByRole('alert')).toHaveTextContent('Another update job is already running: other-operator-job');
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it.each([400, 401, 403, 404, 422])('does not mask a definitive HTTP %s rejection with another active job', async status => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadHistory = async () => ({ data: { jobs: [{ job_id: 'unrelated-job', status: 'running' }] } });
    vi.mocked(axios.post).mockRejectedValueOnce(readFailure(status));
    fireEvent.click(proceed());
    await screen.findByText(`Update to v-fixture failed: Synthetic HTTP ${status}`);
    expect(axios.get).not.toHaveBeenCalledWith('/api/system/updates/history', expect.objectContaining({ params: { limit: 25 } }));
    expect(localStorage.getItem('aava_update_job_id')).toBeNull();
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it('keeps a deleted rollback source rejection visible instead of following an unrelated job', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadHistory = async () => ({ data: { jobs: [{ job_id: 'unrelated-job', status: 'running' }] } });
    vi.mocked(axios.post).mockRejectedValueOnce(readFailure(404));
    fireEvent.click((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await screen.findByText(/Synthetic HTTP 404/);
    expect(axios.get).not.toHaveBeenCalledWith('/api/system/updates/history', expect.objectContaining({ params: { limit: 25 } }));
    expect(localStorage.getItem('aava_update_job_id')).toBeNull();
  });

  it.each(['update', 'rollback'] as const)('reconciles a %s connection failure without an HTTP response', async action => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadHistory = async () => ({ data: { jobs: [{ job_id: 'reserved-before-disconnect', status: 'starting' }] } });
    loadJob = async id => ({ data: { job: { job_id: id, status: 'running' }, log_tail: 'reconnected after lost response' } });
    vi.mocked(axios.post).mockRejectedValueOnce(Object.assign(new Error('Synthetic connection lost'), { isAxiosError: true }));
    fireEvent.click(action === 'update' ? proceed() : (onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await screen.findByText('reconnected after lost response');
    expect(localStorage.getItem('aava_update_job_id')).toBe('reserved-before-disconnect');
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it.each(['ambiguous', 'stale', 'unknown', 'unavailable'] as const)('retains the submission error when recovery history is %s', async history => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadHistory = async () => {
      if (history === 'unavailable') throw readFailure(503);
      return { data: { jobs: history === 'ambiguous'
        ? [{ job_id: 'one', status: 'running' }, { job_id: 'two', status: 'starting' }]
        : [{ job_id: 'one', status: history === 'unknown' ? 'unrecognized' : 'running', stale: history === 'stale' }] } };
    };
    vi.mocked(axios.post).mockRejectedValueOnce(readFailure(503));
    fireEvent.click(proceed());
    await screen.findByText('Update to v-fixture failed: Synthetic HTTP 503');
    expect(localStorage.getItem('aava_update_job_id')).toBeNull();
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(proceed()).toBeEnabled();
  });

  it('keeps the submission lock until read-only reconciliation finishes', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const history = deferred<Reply>();
    loadHistory = async () => history.promise;
    vi.mocked(axios.post).mockRejectedValueOnce(readFailure(503));
    fireEvent.click(proceed());
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/system/updates/history', expect.objectContaining({ params: { limit: 25 } })));
    expect(proceed()).toBeDisabled();
    expect((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" }))).toBeDisabled();
    fireEvent.click(proceed());
    expect(axios.post).toHaveBeenCalledTimes(1);
    await flush(() => history.resolve({ data: { jobs: [] } }));
    await screen.findByText(/Update to v-fixture failed/);
  });

  it('aborts reconciliation and ignores a late history reply after unmount', async () => {
    const view = render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const history = deferred<Reply>();
    loadHistory = async () => history.promise;
    vi.mocked(axios.post).mockRejectedValueOnce(readFailure(503));
    fireEvent.click(proceed());
    await waitFor(() => expect(axios.get).toHaveBeenCalledWith('/api/system/updates/history', expect.objectContaining({ params: { limit: 25 } })));
    const signal = vi.mocked(axios.get).mock.calls.filter(([url]) => url.endsWith('/history')).slice(-1)[0][1]?.signal;
    view.unmount();
    expect(signal?.aborted).toBe(true);
    await flush(() => history.resolve({ data: { jobs: [{ job_id: 'late-reservation', status: 'starting' }] } }));
    expect(localStorage.getItem('aava_update_job_id')).toBeNull();
  });

  it.each(['update', 'rollback'] as const)('can follow a late %s receipt from Recent Runs on a page reopened before the receipt', async action => {
    const receipt = deferred<Reply>();
    vi.mocked(axios.post).mockReturnValue(receipt.promise);
    const firstPage = render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    fireEvent.click(action === 'update' ? proceed() : (onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" })));
    await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
    firstPage.unmount();
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await flush(() => receipt.resolve({ data: { job_id: 'late-accepted-job' } }));
    expect(jobReads('late-accepted-job')).toHaveLength(0);
    loadHistory = async () => ({ data: { jobs: [{ job_id: 'late-accepted-job', status: 'running' }] } });
    loadJob = async id => ({ data: { job: { job_id: id, status: 'running' }, log_tail: 'manually recovered job' } });
    await check();
    fireEvent.click(await (onJobs(), screen.findByRole('button', { name: 'Follow job' })));
    await screen.findByText('manually recovered job');
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
  });

  it('provides a manual read-only recovery path when browser job storage is full', async () => {
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    loadHistory = async () => ({ data: { jobs: [{ job_id: 'stored-on-server', status: 'running' }] } });
    fireEvent.click((onJobs(), screen.getByRole('button', { name: 'Refresh history' })));
    const follow = await (onJobs(), screen.findByRole('button', { name: 'Follow job' }));
    vi.spyOn(localStorage, 'setItem').mockImplementation(() => { throw new DOMException('Synthetic full storage'); });
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    loadJob = async id => ({ data: { job: { job_id: id, status: 'running' }, log_tail: 'following server-only job' } });
    fireEvent.click(follow);
    await screen.findByText('following server-only job');
    expect(screen.getByText(/Following job stored-on-server, but browser recovery storage is unavailable/)).toBeInTheDocument();
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('keeps a successful status check, history and branch loading usable when browser cache writes fail', async () => {
    vi.spyOn(localStorage, 'setItem').mockImplementation(() => { throw new DOMException('Synthetic full browser cache'); });
    vi.spyOn(console, 'warn').mockImplementation(() => {});
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(screen.getByRole('radio', { name: /Advanced/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Check updates' }));
    await screen.findByText('synthetic-main');
    expect(screen.getByRole('combobox', { name: 'Target branch' })).toBeEnabled();
    expect((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" }))).toBeEnabled();
    expect(screen.queryByText('Synthetic full browser cache')).not.toBeInTheDocument();
    expect(proceed()).toBeEnabled();
  });
});


describe('immutable rollback source', () => {
  it.each(['moved', 'missing provenance'])('keeps the %s backup visible with manual verification instead of Rollback', async kind => {
    const reason = kind === 'moved' ? 'This backup is from before a later update, so AVA will not restore it on top of the newer version. 1. Open Updates and use Rollback on the newest update (2026-11-25 08:00 UTC; job ID newest-job) if offered. 2. Contact support with job ID old-job.' : 'AVA cannot verify which version this backup belongs to. 1. Open Updates and inspect the newest update. 2. Keep this backup and contact support with job ID old-job.';
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    loadHistory = async () => ({ data: { jobs: [{ ...failedJob, rollback_source: { available: false, reason } }] } });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    expect((onJobs(), screen.queryByRole('button', { name: 'Rollback' }))).not.toBeInTheDocument();
    expect(screen.getByText(reason)).toBeInTheDocument();
    expect((onJobs(), screen.getByRole('button', { name: 'Copy verification' }))).toBeInTheDocument();
    fireEvent.click((onJobs(), screen.getByRole('button', { name: 'Copy verification' })));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    const text = writeText.mock.calls[0][0] as string;
    expect(text).toContain('contact support with job ID old-job');
    expect(text).not.toContain('offline snapshot');
    expect(text).not.toMatch(/git checkout|cp --|docker compose/);
    expect(axios.post).not.toHaveBeenCalled();
  });
  it('fails closed with an older server lacking source verification', async () => {
    loadHistory = async () => ({ data: { jobs: [{ ...failedJob, rollback_source: undefined }] } });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    expect((onJobs(), screen.queryByRole('button', { name: 'Rollback' }))).not.toBeInTheDocument();
    expect(screen.getByText(/cannot verify which version this backup belongs to/i)).toBeInTheDocument();
  });
  it('copies source and HEAD guards before configuration or services', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    fireEvent.click((onJobs(), screen.getByRole('button', { name: 'Copy guarded rollback commands' })));
    await waitFor(() => expect(writeText).toHaveBeenCalled());
    const script = writeText.mock.calls[0][0] as string;
    expect(script).toContain('set -e');
    expect(script).toContain('refs/heads/synthetic-backup^{commit}');
    expect(script).toContain('AVA cannot verify this backup version');
    expect(script).not.toContain('offline');
    expect(script.indexOf('AVA cannot verify this backup version')).toBeLessThan(script.indexOf('git checkout'));
    expect(script.indexOf('Rollback HEAD mismatch')).toBeLessThan(script.indexOf('cp --'));
    expect(script).toContain('a'.repeat(40));
  });
});

describe('manual recovery capacity guard', () => {
  it('wraps source restoration and rebuild in the shipped preflight success branch', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    fireEvent.click(await (onJobs(), screen.findByRole('button', { name: 'Copy guarded rollback commands' })));
    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    const commands = writeText.mock.calls[0][0] as string;
    expect(commands).toContain('python3 cli/internal/updatepreflight/probe.py');
    expect(commands.indexOf('probe.py')).toBeLessThan(commands.indexOf('git checkout'));
    expect(commands).toMatch(/probe\.py[^\n]+\|\| \{[^\n]+exit 2/);
  });
});
describe('interrupted update cancellation', () => {
  const interrupted = { ...failedJob, status: 'stale', recorded_status: 'running', control_version: 'c'.repeat(64) };

  it('cancels only the reviewed job and then exposes normal rollback without starting it', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    let current = interrupted;
    loadJob = async () => ({ data: { job: current, log_tail: 'interrupted synthetic runner' } });
    loadHistory = async () => ({ data: { jobs: [current] } });
    vi.mocked(axios.post).mockImplementation(async url => {
      expect(url).toBe('/api/system/updates/jobs/old-job/cancel');
      current = { ...interrupted, status: 'cancelled' };
      return { data: { job: current } };
    });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    const cancel = await screen.findByRole('button', { name: 'Cancel this update and allow rollback' });
    fireEvent.click(cancel);fireEvent.click(cancel);
    await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
    expect(axios.post).toHaveBeenCalledWith('/api/system/updates/jobs/old-job/cancel', { expected_state: 'c'.repeat(64) });
    await waitFor(() => expect((onJobs(), screen.getByRole('button', { name: "Rollback using this job's backup" }))).toBeEnabled());
    expect(axios.post).not.toHaveBeenCalledWith('/api/system/updates/rollback', expect.anything());
  });

  it('shows the actual refusal and does not repeat cancellation or clear the job', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({ data: { job: interrupted, log_tail: 'interrupted synthetic runner' } });
    const refusal = Object.assign(new Error('Synthetic runner is still retained'), { isAxiosError: true,
      response: { status: 409, data: { detail: 'This job runner is still retained. Wait for actual removal.' } } });
    vi.mocked(axios.post).mockRejectedValue(refusal);
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    const cancel = await screen.findByRole('button', { name: 'Cancel this update and allow rollback' });
    fireEvent.click(cancel);
    await screen.findByText(/This job runner is still retained. Wait for actual removal/);
    expect(axios.post).toHaveBeenCalledTimes(1);
    expect(localStorage.getItem('aava_update_job_id')).toBe('old-job');
  });
});

describe('cancellation review ownership', () => {
  it('does not send a cancellation confirmed after that job changed', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    const accepted = deferred<boolean>();
    mocks.confirm.mockReturnValue(accepted.promise);
    let version = 'c'.repeat(64);
    loadJob = async () => ({ data: { job: { ...failedJob, status: 'running', control_version: version }, log_tail: 'original runner' } });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel this update and allow rollback' }));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
    version = 'd'.repeat(64);
    await tick();
    await flush(() => accepted.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('does not unlock on a response that fails to confirm the exact cancelled job', async () => {
    localStorage.setItem('aava_update_job_id', 'old-job');
    loadJob = async () => ({ data: { job: { ...failedJob, status: 'running', control_version: 'c'.repeat(64) }, log_tail: 'original runner' } });
    vi.mocked(axios.post).mockResolvedValue({ data: { job: { job_id: 'other-job', status: 'cancelled' } } });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel this update and allow rollback' }));
    await screen.findByText(/Cancellation was not confirmed/);
    expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
    expect(localStorage.getItem('aava_update_job_id')).toBe('old-job');
  });
});

it('can select an interrupted stale job from history after browser state was lost', async () => {
  const interrupted = { ...failedJob, status: 'stale', stale: true, recorded_status: 'running', control_version: 'c'.repeat(64) };
  loadHistory = async () => ({ data: { jobs: [interrupted] } });
  loadJob = async () => ({ data: { job: interrupted, log_tail: 'interrupted after restart' } });
  render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
  await check();
  fireEvent.click(await (onJobs(), screen.findByRole('button', { name: 'Follow job' })));
  await screen.findByRole('button', { name: 'Cancel this update and allow rollback' });
  expect((onCheck(), screen.getByRole('button', { name: 'Update running…' }))).toBeDisabled();
  expect(axios.post).not.toHaveBeenCalled();
});
const retryBinding = { source_job_id: '1'.repeat(32), target_sha: 'b'.repeat(40), checkout_sha: 'b'.repeat(40), pending_sha256: 'd'.repeat(64), services_rebuild: ['ai_engine'], services_restart: [] };
const retryJob = { ...failedJob, build_failure: {old_services_healthy:true,settings_match:true,target_on_disk:true}, job_id: retryBinding.source_job_id, ref: 'main', include_ui: false, build_retry: { available: true, binding: retryBinding } };
const retryPlan = () => ({ ...((plan('main').data as { plan: object }).plan), old_sha: retryBinding.checkout_sha, new_sha: retryBinding.target_sha, services_rebuild: ['ai_engine'], services_restart: [], retry_binding: retryBinding });

describe('explicit failed build retry', () => {
  const setupRetry = () => {
    loadHistory = async () => ({ data: { jobs: [retryJob] } });
    loadPlan = async config => config?.params.retry_job_id ? { data: { plan: retryPlan() } } : plan(config?.params.ref || 'v-fixture');
  };
  it('previews the exact failure and submits one guarded normal run after confirmation', async () => {
    setupRetry();
    vi.mocked(axios.post).mockResolvedValueOnce({ data: { job_id: 'retry-created' } });
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>); await check();
    fireEvent.click(await (onJobs(), screen.findByRole('button', { name: 'Retry the build' })));
    await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
    expect(axios.post).toHaveBeenCalledWith('/api/system/updates/run', expect.objectContaining({ retry: retryBinding, checkout: false, local_changes: 'abort', force_active_calls: false, update_cli_host: false }));
    expect(mocks.confirm).toHaveBeenCalledWith(expect.objectContaining({ confirmText: 'Retry the build' }));
  });
  it('offers one real retry in the followed job evidence panel without duplicating its history control', async () => {
    setupRetry();
    localStorage.setItem('aava_update_job_id', retryJob.job_id);
    const source = {...retryJob, failed_stage: 'docker_failure', failure_reason: 'An image build failed.'};
    loadJob = async () => ({data: {job: source, log_tail: 'synthetic'}});
    vi.mocked(axios.post).mockResolvedValueOnce({data: {job_id: 'retry-created'}});
    openRun(retryJob.job_id); await check();
    const panel = await (onJobs(), screen.findByRole('region', {name: 'Update failure'}));
    expect((onJobs(), screen.getAllByRole('button', { name: 'Retry the build' }))).toHaveLength(1);
    fireEvent.click(within(panel).getByRole('button', {name: 'Retry the build'}));
    await waitFor(() => expect(axios.post).toHaveBeenCalledWith('/api/system/updates/run', expect.objectContaining({retry: retryBinding})));
  });
  it('binds the clicked row rather than the first failed job', async () => {
    setupRetry();
    const secondBinding = {...retryBinding, source_job_id: '2'.repeat(32)};
    const second = {...retryJob, job_id: secondBinding.source_job_id, build_retry: {available: true, binding: secondBinding}};
    loadHistory = async () => ({data: {jobs: [retryJob, second]}});
    loadPlan = async config => config?.params.retry_job_id ? {data: {plan: {...retryPlan(), retry_binding: secondBinding}}} : plan(config?.params.ref || 'v-fixture');
    vi.mocked(axios.post).mockResolvedValueOnce({data: {job_id: 'retry-created'}});
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>); await check();
    onJobs();
    const buttons = await screen.findAllByRole('button', {name: 'Retry the build'});
    expect(buttons).toHaveLength(2);
    fireEvent.click(buttons[1]);
    await waitFor(() => expect(axios.post).toHaveBeenCalledTimes(1));
    expect(axios.post).toHaveBeenCalledWith('/api/system/updates/run', expect.objectContaining({retry: secondBinding}));
  });
  it.each(['target', 'busy'] as const)('refuses a %s mismatch before confirmation or POST', async issue => {
    setupRetry();
    loadPlan = async config => config?.params.retry_job_id ? { data: { plan: { ...retryPlan(), ...(issue === 'target' ? { new_sha: 'c'.repeat(40) } : { active_calls: 1 }) } } } : plan(config?.params.ref || 'v-fixture');
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>); await check();
    fireEvent.click(await (onJobs(), screen.findByRole('button', { name: 'Retry the build' })));
    await screen.findByText(/Retry refused/);
    expect(axios.post).not.toHaveBeenCalled();
    expect(mocks.confirm).not.toHaveBeenCalled();
  });
  it('does not submit a pending confirmation after unmount', async () => {
    setupRetry();const consent=deferred<boolean>();mocks.confirm.mockReturnValueOnce(consent.promise);
    const view=render(<MemoryRouter><UpdatesPage /></MemoryRouter>);await check();
    fireEvent.click(await (onJobs(), screen.findByRole('button', { name: 'Retry the build' })));
    await waitFor(() => expect(mocks.confirm).toHaveBeenCalledTimes(1));
    view.unmount();await flush(() => consent.resolve(true));
    expect(axios.post).not.toHaveBeenCalled();
  });
});

it('shows the Web Docker minimum and a fixed official upgrade guide beside preview', () => {
  render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
  expect(screen.getByText(/Web updates and rollback require Docker 23 or later/)).toBeVisible();
  expect(screen.getByRole('link', { name: 'Docker installation guide' })).toHaveAttribute('href', 'https://docs.docker.com/engine/install/');
});

describe('confirmed ownership refusal on submission', () => {
  const refusal = (kind: string) => `ERR: checkout owner UID 1000 differs from ${kind} owner UID 0 at /synthetic/install/.git/index; use host CLI recovery`;
  const rejectWithDetail = (status: number, detail: string) => {
    const error = readFailure(status);
    error.response.data = {detail};
    return error;
  };
  const prepare = async (action: string) => {
    loadHistory = async () => ({data:{jobs:[retryJob]}});
    loadPlan = async config => config?.params.retry_job_id ? {data:{plan:retryPlan()}} : plan(config?.params.ref || 'v-fixture');
    render(<MemoryRouter><UpdatesPage /></MemoryRouter>);
    await check();
    // An unrelated active job must not become the purported result of a
    // confirmed pre-reservation refusal, even if it is the only history row.
    loadHistory = async () => ({data:{jobs:[{job_id:'unrelated-active',status:'running'}]}});
    loadJob = async id => ({data:{job:{job_id:id,status:'running'},log_tail:'unrelated active progress'}});
    fireEvent.click(action === 'normal' ? proceed() : (onJobs(), screen.getByRole('button', { name: 'Retry the build' })));
  };

  it.each([
    ['normal','Git metadata',500], ['normal','updater state',500],
    ['retry','Git metadata',409], ['retry','updater state',409],
  ])('shows the %s %s refusal without following another job', async (action,kind,status) => {
    const detail = `Failed to compute update plan.\n\nUpdater error:\n${refusal(String(kind))}\n`;
    vi.mocked(axios.post).mockRejectedValueOnce(rejectWithDetail(Number(status),detail));
    await prepare(String(action));
    const alert = await screen.findByRole('alert');
    await within(alert).findByRole('note', {name:'Update file ownership recovery'});
    expect(within(alert).getByRole('button', {name:'Copy recovery command template'})).toBeInTheDocument();
    expect(alert).toHaveTextContent('Technical details');
    expect(alert.textContent).toContain(detail);
    expect(axios.get).not.toHaveBeenCalledWith('/api/system/updates/history',expect.objectContaining({params:{limit:25}}));
    expect(localStorage.getItem('aava_update_job_id')).toBeNull();
    expect(screen.queryByText('unrelated active progress')).not.toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it.each(['Git metadata','updater state'])('shows a confirmed %s refusal in the fresh retry preview without submitting', async kind => {
    localStorage.setItem('aava_update_job_id','old-job');
    loadJob = async () => ({data:{job:failedJob,log_tail:'existing failed job log'}});
    loadFullLog = async () => ({data:{log:'existing failed job log'}});
    loadHistory = async () => ({data:{jobs:[retryJob]}});
    loadPlan = async config => {
      if (config?.params.retry_job_id) throw rejectWithDetail(409,refusal(kind));
      return plan(config?.params.ref || 'v-fixture');
    };
    openRun(); await check();
    fireEvent.click((onJobs(), screen.getByRole('button', { name: 'Retry the build' })));
    await screen.findByRole('note',{name:'Update file ownership recovery'});
    expect(localStorage.getItem('aava_update_job_id')).toBe('old-job');
    expect(screen.getByText('existing failed job log')).toBeInTheDocument();
    expect(axios.get).not.toHaveBeenCalledWith('/api/system/updates/history',expect.objectContaining({params:{limit:25}}));
    expect(axios.post).not.toHaveBeenCalled();
  });

  it('keeps a generic retry409 rejection visible while following confirmed server state', async () => {
    vi.mocked(axios.post).mockRejectedValueOnce(rejectWithDetail(409,'Retry preview no longer matches the failed build.'));
    await prepare('retry');
    await screen.findByText('unrelated active progress');
    expect(screen.getByRole('alert')).toHaveTextContent('Retry preview no longer matches the failed build.');
    expect(localStorage.getItem('aava_update_job_id')).toBe('unrelated-active');
    expect(screen.queryByRole('note',{name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it('keeps an existing failed job selected and only follows a later explicitly accepted job', async () => {
    localStorage.setItem('aava_update_job_id','old-job');
    loadJob = async id => ({data:{job:{...failedJob,job_id:id},log_tail:`actual ${id} log`}});
    loadFullLog = async () => ({data:{log:'actual old-job log'}});
    vi.mocked(axios.post).mockRejectedValueOnce(rejectWithDetail(500,refusal('Git metadata')));
    openRun();
    await screen.findByText('actual old-job log');
    await check();
    fireEvent.click(proceed());
    await screen.findByRole('note',{name:'Update file ownership recovery'});
    expect(localStorage.getItem('aava_update_job_id')).toBe('old-job');
    expect((onJobs(), screen.getByText('actual old-job log'))).toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledTimes(1);
    vi.mocked(axios.post).mockResolvedValueOnce({data:{job_id:'actual-new-job'}});
    fireEvent.click(proceed());
    await waitFor(() => expect(localStorage.getItem('aava_update_job_id')).toBe('actual-new-job'));
    expect(screen.queryByRole('note',{name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledTimes(2);
  });

  it.each(['generic HTTP500','foreground timeout','network timeout'])('preserves uncertain-start reconciliation for %s', async scenario => {
    const detail = scenario === 'foreground timeout' ? 'Updater preview timed out; no update job was created.' : 'Synthetic server failure';
    const error = scenario === 'network timeout'
      ? Object.assign(new Error('Synthetic network timeout'),{isAxiosError:true,code:'ECONNABORTED'})
      : rejectWithDetail(500,detail);
    vi.mocked(axios.post).mockRejectedValueOnce(error);
    await prepare('normal');
    await screen.findByText('unrelated active progress');
    expect(localStorage.getItem('aava_update_job_id')).toBe('unrelated-active');
    expect(screen.queryByRole('note',{name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledTimes(1);
  });

  it('does not classify a network exception message as a confirmed ownership response', async () => {
    vi.mocked(axios.post).mockRejectedValueOnce(Object.assign(new Error(refusal('Git metadata')),{isAxiosError:true}));
    await prepare('normal');
    await screen.findByText('unrelated active progress');
    expect(localStorage.getItem('aava_update_job_id')).toBe('unrelated-active');
    expect(screen.queryByRole('note',{name:'Update file ownership recovery'})).not.toBeInTheDocument();
    expect(axios.post).toHaveBeenCalledTimes(1);
  });
});
