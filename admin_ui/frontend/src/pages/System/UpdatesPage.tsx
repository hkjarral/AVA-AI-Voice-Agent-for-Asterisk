import FailedBuildEvidence from './FailedBuildEvidence';
import { Select, TextInput, Toggle } from '@/components/ui';
import {StorageCapacity, type ResourcePreflight} from '../../components/upgradePrep/StorageCapacity';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { RefreshCw, AlertTriangle, CheckCircle2, XCircle } from 'lucide-react';
import axios from 'axios';
import { PrepareFor8View } from '../../components/upgradePrep/PrepareFor8View';
import { usePreparation } from '../../components/upgradePrep/usePreparation';
import { backupWarning } from '../../components/upgradePrep/presentation';
import { apiErrorMessage, describeApiError } from '../../utils/apiErrors';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { Link, useSearchParams } from 'react-router-dom';
import { PageHeader } from '../../components/ui/PageHeader';
import HelpTooltip from '../../components/ui/HelpTooltip';
import { Button } from '../../components/ui/Button';
import { notify } from '../../components/ui/notify';
import { StatusBadge } from '../../components/ui/StatusBadge';
import { Figure, SummaryCard } from '../../components/ui/SummaryCard';
import { formatDateHuman } from '../../utils/formatDate';
import { TabStrip } from '../../components/shell/TabStrip';
import { formatDuration, relativeTime } from './systemFormat';
import { copyTextToClipboard, extractUpdateRecoveryCommands } from '../../utils/clipboard';
import {ownershipRefusal, ownershipRecoveryTemplate} from '../../utils/updateOwnershipRecovery';
import {UpdateOwnershipNotice} from '../../components/ui/UpdateOwnershipNotice';

type UpdateAvailable = boolean | null;
interface PlanQuery {
  ref: string;
  includeUI: boolean;
  checkout: boolean;
  localChanges: string;
  checkVersion: number;
}
type ReadKey = 'status' | 'branches' | 'history' | 'image' | 'plan' | 'job' | 'log' | 'recovery' | 'retry';

interface UpdatesStatus {
  running?: { version: string; head_sha: string } | null;
  local_status_available?: boolean;
  stable_diverged?: boolean;
  local: { branch?: string; head_sha: string; describe: string; deployed_tag?: string | null };
  remote?: { latest_tag: string; latest_tag_sha: string } | null;
  update_available?: UpdateAvailable;
  changelog_latest?: string | null;
  error?: string | null;
}

interface UpdatePlan {
  resource_preflight?: ResourcePreflight;
  planning_status?: string;
  preparation_required?: boolean;
  preparation_message?: string;
  target_version?: string | null;
  target_commit?: string | null;
  repo_root: string;
  remote: string;
  ref: string;
  current_branch?: string;
  target_branch?: string;
  checkout?: boolean;
  would_checkout?: boolean;
  old_sha: string;
  new_sha: string;
  relation?: 'equal' | 'behind' | 'ahead' | 'diverged' | string;
  code_changed?: boolean;
  update_available: boolean;
  dirty: boolean;
  no_stash: boolean;
  stash_untracked: boolean;
  local_changes?: 'ask' | 'retain' | 'overwrite' | 'abort' | string;
  would_stash: boolean;
  would_overwrite?: boolean;
  would_abort: boolean;
  rebuild_mode: string;
  compose_changed: boolean;
  services_rebuild: string[];
  services_restart: string[];
  skipped_services?: Record<string, string>;
  changed_file_count: number;
  changed_files?: string[];
  changed_files_truncated?: boolean;
  local_file_count?: number;
  local_files?: string[];
  local_files_truncated?: boolean;
  warnings?: string[];
  active_calls?: number | null;
  active_calls_reachable?: boolean;
}

interface BranchesResponse {
  branches: string[];
  error?: string | null;
}

interface UpdateJobResponse {
  job: any;
  log_tail?: string | null;
}

interface CliReceipt {
  job_id: string;
  origin: 'cli';
  status: string;
  ref?: string;
  finished_at?: string;
  started_at?: string;
  private_backup?: boolean;
}
interface UpdateHistoryResponse {
  jobs: any[];
  cli_receipts?: CliReceipt[];
}

interface UpdaterImageStatus {
  status?: string;
  phase?: string;
  image?: string;
  message?: string;
  detail_tail?: string[];
  started_at?: string;
  updated_at?: string;
  finished_at?: string;
}

const isCliReceipt = (value?: { origin?: unknown; job_id?: unknown } | null) =>
  value?.origin === 'cli' && typeof value.job_id === 'string' && /^cli-[a-f0-9]{32}$/.test(value.job_id);

const TERMINAL_UPDATE_STATUSES = new Set(['success', 'failed', 'validation_failed', 'cancelled']);
const isTerminalUpdateStatus = (st?: string) => TERMINAL_UPDATE_STATUSES.has((st || '').toLowerCase());
// Matches the backend's reservation/runner states; unknown history is not proof of a running job.
const activeJobId = (value: unknown): string | null => {
  if (!value || typeof value !== 'object') return null;
  const job = value as Record<string, unknown>;
  if (isCliReceipt(job)) return null;
  const recorded = typeof job.recorded_status === 'string' ? job.recorded_status.toLowerCase() : null;
  const status = recorded ?? (typeof job.status === 'string' ? job.status.toLowerCase() : '');
  return typeof job.job_id === 'string' && job.job_id.trim() && (recorded !== null || !job.stale) &&
    (status === 'starting' || status === 'running') ? job.job_id : null;
};
const isUncertainSubmission = (error: unknown) => {
  const { status } = describeApiError(error);
  return status === undefined || status === 409 || status >= 500;
};
// A captured guard refusal is definitive even when the API uses HTTP 500.
// Network failures and unrelated server errors still need receipt recovery.
const isOwnershipRefusalResponse = (error: unknown) => {
  const info = describeApiError(error);
  return info.kind === 'http' && ownershipRefusal(info.detail);
};
const ROLLBACK_ELIGIBLE_STATUSES = new Set(['failed', 'validation_failed', 'cancelled']);
const InterruptedUpdateGuidance = ({unreadable=false}:{unreadable?:boolean}) => unreadable ? <p>
  AVA cannot automatically mark this record as stopped. Keep its JSON, logs, locks and backups unchanged. On the original server, follow the metadata-only checks with the same Docker user and context.{' '}
  <a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#unreadable-update-record"
    target="_blank" rel="noreferrer" className="text-primary underline">Check the unreadable record on the server</a>.
</p> : <p>
  Do not repeat this update while its state is unconfirmed. Check Docker access and follow the same job in Recent Runs. If it stays unconfirmed,{' '}
  <a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#follow-an-interrupted-update"
    target="_blank" rel="noreferrer" className="text-primary underline">Follow interrupted update recovery</a>.
</p>;
const Source775Fallback = ({targetRef}: {targetRef?: string}) => targetRef === 'release/7.7' || /^v7\.7\.[67](?:-rc[.-]?[0-9]+)?$/.test(targetRef || '') ? <aside className="mt-3 space-y-2 text-sm">
  <p>Source 7.7.5 CLI fallback: fetch the target-versioned recovery script below. It installs the selected target CLI before updating with <code className="rounded bg-muted px-1 font-mono">--self-update=false</code>, so rebuilt Admin has its preparation identity. Do not use the on-disk 7.7.5 script or the old CLI alone.</p>
  <p>Pause new calls, confirm the checkout path and owner, preserve local changes, and establish that no update is running or unconfirmed. Do not use this fallback to bypass an unreadable saved job; follow that job’s recovery guidance.</p>
  <pre className="overflow-auto whitespace-pre-wrap rounded bg-muted p-3 font-mono text-xs">{ownershipRecoveryTemplate('7.7.6', targetRef)}</pre>
  <a className="text-primary underline" href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#source-775-cli-fallback">Source 7.7.5 CLI fallback prerequisites and exact steps</a>
</aside> : null;
const canRollbackJob = (job: any, st?: string) =>
  ROLLBACK_ELIGIBLE_STATUSES.has((st || String(job?.status || '')).toLowerCase()) &&
  Boolean(job?.pre_update_branch) &&
  !isCliReceipt(job) && Boolean(job?.backup_dir_rel) && job?.rollback_source?.available === true;

// B3 rollback point: the backup from the most recent successful update. The rollback endpoint verifies the source again.
interface RollbackPoint {
  available: boolean; job_id: string | null; restores_version: string | null; restores_ref: string | null;
  taken_at: string | null; covers: string[] | null; excludes_note: string | null;
}
/** D133: shown wherever an update or its recovery is described; the impact API sends the same sentence. */
const OPTIONAL_SERVICES_RULE = 'An upgrade never installs optional services. Installed AVA Bot is rebuilt last, after AVA is healthy; if that fails, AVA keeps working and the AVA Bot page offers Retry.';

interface UpdateImpact {
  target_version: string | null; target_source: string; target_ref: string; from_version: string | null; from_ref: string | null;
  from_commit: string | null; containers_restarting: string[]; calls_in_progress: number | null; calls_in_progress_known: boolean;
  rollback_point_taken_first: boolean; expected_downtime_seconds: number | null; preview_available: boolean;
  /** D133 sentence about optional services; absent on older Admin builds. */
  optional_services?: string;
}
const UPDATE_TABS = [{ id: 'check', label: 'Check & target' }, { id: 'jobs', label: 'Jobs' }] as const;
const releaseNotesUrl = (tag: string) => `https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/tag/${encodeURIComponent(tag)}`;
const canRollbackToPoint = (job: any) => String(job?.status || '').toLowerCase() === 'success' &&
  !isCliReceipt(job) && Boolean(job?.pre_update_branch) && Boolean(job?.backup_dir_rel) && job?.rollback_source?.available === true;
const downtimeText = (seconds: number | null | undefined) => seconds ? `About ${formatDuration(seconds)} (estimate)` : 'About 2 min (estimate)';

const canRetryBuild = (source: any) => !isCliReceipt(source) && source?.status === 'failed' && source?.build_retry?.available === true &&
  source?.build_retry?.binding?.source_job_id === source?.job_id;


const InterruptedFinishEvidence = ({job}: {job: any}) => <>          {job?.interrupted_update && <section role="alert" aria-label={job.interrupted_update.source_before === job.interrupted_update.source_after ? 'Update unfinished; source unchanged' : 'Source changed before update completion'} className="rounded-md border border-destructive/40 p-3 space-y-2 text-sm">
            <h3 className="font-medium">{job.interrupted_update.source_before === job.interrupted_update.source_after ? 'Update unfinished; source unchanged' : 'Source changed; Docker application may be incomplete'}</h3>
            <p>Source before: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.source_before}</code></p>
            <p>Current source: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.source_after}</code></p>
            <p>Remaining builds: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.pending_docker.rebuild.join(', ') || 'none'}</code>; restarts: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.pending_docker.restart.join(', ') || 'none'}</code>.</p>
            <p>Resolve the failure, pause new calls and verify this updater has stopped before finishing in the installation owner's SSH session and original Docker context. This command can build and restart services. Do not reset source or delete the pending work to hide the failure.</p>
            <pre className="overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-3 font-mono text-xs">{job.interrupted_update.finish_command}</pre>
            <a className="text-primary underline" href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#follow-an-interrupted-update">Follow interrupted update recovery</a>
          </section>}</>;

const UpdatesPage = () => {
  const { confirm } = useConfirmDialog();
  const [copiedJobId, setCopiedJobId] = useState<string | null>(null);
  const [status, setStatus] = useState<UpdatesStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);
  useEffect(() => { if (statusError) notify('error', statusError); }, [statusError]);

  useEffect(() => {
    const controller = new AbortController();
    axios.get<UpdatesStatus>('/api/system/updates/status', { signal: controller.signal })
      .then(response => { if (!controller.signal.aborted) setStatus(current => current || response.data); })
      .catch(() => { /* The explicit check owns error reporting. */ });
    return () => controller.abort();
  }, []);

  const [branches, setBranches] = useState<string[]>([]);
  const [branchesError, setBranchesError] = useState<string | null>(null);
  const [selectedBranch, setSelectedBranch] = useState('main');
  const [targetMode, setTargetMode] = useState<'stable' | 'main' | 'advanced'>('stable');
  const [initialized, setInitialized] = useState(false);

  // Default ON: the admin_ui frontend is image-baked, so skipping its rebuild leaves a
  // stale UI (and possible FE/BE contract mismatch) after an update. Matches the CLI's
  // --include-ui default (HIGH-6).
  const [includeUI, setIncludeUI] = useState(true);
  const [updateCliHost, setUpdateCliHost] = useState(true);
  const [cliInstallPath, setCliInstallPath] = useState('');
  const [forceActiveCalls, setForceActiveCalls] = useState(false);
  const [planResult, setPlanResult] = useState<{ query: PlanQuery; value: UpdatePlan } | null>(null);
  const [planFailure, setPlanFailure] = useState<{ query: PlanQuery; message: string } | null>(null);
  const [checkVersion, setCheckVersion] = useState(0);
  const statusGeneration = useRef(0);
  const [planRecoveryCopied, setPlanRecoveryCopied] = useState(false);

  const [jobId, setJobId] = useState<string | null>(() => localStorage.getItem('aava_update_job_id'));
  const [job, setJob] = useState<any>(null);
  const jobDataRef = useRef<any>(null);
  useLayoutEffect(() => { jobDataRef.current = job; }, [job]);
  const [logTail, setLogTail] = useState<string>('');
  const [fullLogLoading, setFullLogLoading] = useState(false);
  const [running, setRunning] = useState(Boolean(jobId));
  const [actionPending, setActionPending] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [cancelError, setCancelError] = useState<string | null>(null);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const [submissionOwnershipRefusal, setSubmissionOwnershipRefusal] = useState(false);
  const [submissionRecoveryRef,setSubmissionRecoveryRef] = useState<string | undefined>();
  const [submissionUnconfirmed,setSubmissionUnconfirmed] = useState(false);
  const [recoveryNotice, setRecoveryNotice] = useState<string | null>(null);
  // Run and recovery results are long-running results: toast plus the bell's recent activity.
  useEffect(() => { if (runError) notify('error', runError, { record: true }); }, [runError]);
  useEffect(() => { if (recoveryNotice) notify('info', recoveryNotice, { record: true }); }, [recoveryNotice]);
  const [localChangesPolicy, setLocalChangesPolicy] = useState<'retain' | 'overwrite' | 'abort' | ''>('');
  const [updaterImageStatus, setUpdaterImageStatus] = useState<UpdaterImageStatus | null>(null);

  const [history, setHistory] = useState<any[]>([]);
  const [cliReceipts, setCliReceipts] = useState<CliReceipt[]>([]);
  // Recovery always uses the complete web window. Receipts only join the display.
  const displayedHistory = useMemo(() => [...history, ...cliReceipts].sort((a, b) =>
    (Date.parse(b.finished_at || b.started_at || '') || 0) - (Date.parse(a.finished_at || a.started_at || '') || 0)), [history, cliReceipts]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [rollbackPoint, setRollbackPoint] = useState<RollbackPoint | null>(null);
  const [openJobDetails, setOpenJobDetails] = useState<{id: string; job: any} | null>(null);
  const [openLog, setOpenLog] = useState<{ id: string; text: string | null } | null>(null);
  const autoLoadedLog = useRef<string | null>(null);
  const [searchParams] = useSearchParams();
  const pageTab = searchParams.get('tab') === 'jobs' ? 'jobs' : 'check';

  // Each read channel has one owner, even when an aborted promise still settles.
  const mounted = useRef(false);
  const reads = useRef(new Map<ReadKey, AbortController>());
  const actionLock = useRef(false);
  const cancelRead = useCallback((key: ReadKey) => {
    reads.current.get(key)?.abort();
    reads.current.delete(key);
  }, []);
  const startRead = useCallback((key: ReadKey, skipIfPending = false) => {
    if (!mounted.current || (skipIfPending && reads.current.has(key))) return null;
    reads.current.get(key)?.abort();
    const controller = new AbortController();
    reads.current.set(key, controller);
    return {
      signal: controller.signal,
      isCurrent: () => mounted.current && !controller.signal.aborted && reads.current.get(key) === controller,
      finish: () => { if (reads.current.get(key) === controller) reads.current.delete(key); },
    };
  }, []);
  useLayoutEffect(() => {
    mounted.current = true;
    const pendingReads = reads.current;
    return () => {
      mounted.current = false;
      pendingReads.forEach(controller => controller.abort());
      pendingReads.clear();
    };
  }, []);

  const targetRef = useMemo(() => {
    if (targetMode === 'stable') return status?.stable_diverged ? '' : status?.remote?.latest_tag || '';
    if (targetMode === 'main') return 'main';
    return selectedBranch;
  }, [targetMode, status, selectedBranch]);

  const preparationSelection = useMemo(() => initialized && targetRef ? ({ mode: targetMode, ref: targetRef }) : null,
    [initialized, targetMode, targetRef]);
  const preparation = usePreparation(preparationSelection);

  const targetCheckout = useMemo(() => {
    // For release tags, avoid branch switching semantics. For main/branches, allow checkout.
    return targetMode !== 'stable';
  }, [targetMode]);

  // Object identity also distinguishes A → B → A and repeated status checks.
  const planQuery = useMemo<PlanQuery | null>(() => initialized && targetRef ? ({
    ref: targetRef, includeUI, checkout: targetCheckout, localChanges: localChangesPolicy || 'ask', checkVersion,
  }) : null, [initialized, targetRef, includeUI, targetCheckout, localChangesPolicy, checkVersion]);
  const activePlanQuery = useRef<PlanQuery | null>(null);
  const plan = planResult?.query === planQuery ? planResult.value : null;
  const majorUpdate = plan?.preparation_required === true || plan?.preparation_required !== false && Number((plan?.target_version || targetRef).replace(/^v/, '').split('.')[0]) >= 8;
  const planUnavailable = plan?.planning_status === 'unavailable';
  const preparationRequired = planUnavailable || majorUpdate && (preparation.status !== 'available' || !preparation.report?.can_record);
  const planError = planFailure?.query === planQuery ? planFailure.message : null;
  const planLoading = Boolean(planQuery && !plan && !planError);
  const jobView = useMemo(() => ({ id: jobId }), [jobId]);
  const activeJobView = useRef<typeof jobView | null>(null);
  const currentJob = useRef<any>(null);
  currentJob.current = job;
  const unfinishedJob = Boolean(job) && !isTerminalUpdateStatus(String(job.status).toLowerCase()) && !isTerminalUpdateStatus(String(job.recorded_status ?? job.status).toLowerCase());
  const unconfirmedJob = unfinishedJob && ['unknown','stopped'].includes(job?.runner_reconciliation?.state);
  const historyRef = useRef(history);
  const targetModeRef = useRef(targetMode);
  const actionView = useMemo(() => ({ preview: planResult, planQuery, updateCliHost, cliInstallPath, forceActiveCalls, ownBackup: preparation.ownBackup }),
    [planResult, planQuery, updateCliHost, cliInstallPath, forceActiveCalls, preparation.ownBackup]);
  const activeActionView = useRef<typeof actionView | null>(null);
  useLayoutEffect(() => {
    activePlanQuery.current = planQuery;
    setPlanRecoveryCopied(false);
    return () => { activePlanQuery.current = null; cancelRead('plan'); };
  }, [planQuery, cancelRead]);
  useLayoutEffect(() => {
    activeActionView.current = actionView;
    return () => { activeActionView.current = null; };
  }, [actionView]);
  useLayoutEffect(() => { historyRef.current = history; targetModeRef.current = targetMode; }, [history, targetMode]);
  useLayoutEffect(() => {
    activeJobView.current = jobView;
    setJob(null);
    setLogTail('');
    setFullLogLoading(false);
    setRunning(Boolean(jobView.id));
    return () => { activeJobView.current = null; cancelRead('job'); cancelRead('log'); };
  }, [jobView, cancelRead]);

  const planHasActiveCalls = typeof plan?.active_calls === 'number' && plan.active_calls > 0;
  const activeCallCheckUnavailable = plan?.active_calls_reachable === false;
  const activeCallOverrideRequired = planHasActiveCalls || activeCallCheckUnavailable;
  const localChangeChoiceRequired = Boolean(plan?.dirty && (!localChangesPolicy || localChangesPolicy === 'abort'));
  const updaterImageVisible =
    !!updaterImageStatus &&
    updaterImageStatus.status !== 'idle' &&
    (statusLoading || planLoading || running || updaterImageStatus.status === 'error');
  const planRecoveryCommands = useMemo(() => extractUpdateRecoveryCommands(planError || ''), [planError]);
  const planOwnershipRefusal = ownershipRefusal(planError);
  const planResourceRefusal = planError?.startsWith('Insufficient update storage on ') ||
    planError?.startsWith('Update resource check failed before checkout.');
  const hasOtherFailureEvidence = Boolean(job?.build_failure || job?.runtime_failure ||
    ['resource_preflight', 'docker_failure', 'runtime_uncertain', 'started_unhealthy'].includes(job?.failed_stage));
  const lastJobLogLine = logTail.trim().split(/\r?\n/).pop();
  const jobOwnershipRefusal = Boolean(job) && ['failed', 'validation_failed'].includes(String(job.status).toLowerCase()) &&
    !hasOtherFailureEvidence && (ownershipRefusal(job.failure_reason) || ownershipRefusal(lastJobLogLine));

  const loadBranches = async (opts?: { force?: boolean; localBranch?: string }) => {
    const request = startRead('branches');
    if (!request) return;
    setBranchesError(null);
    const localBranch = opts?.localBranch ?? status?.local?.branch;
    try {
      const response = await axios.get<BranchesResponse>('/api/system/updates/branches', {
        params: { build_updater: true, force: opts?.force ? true : false }, signal: request.signal,
      });
      if (!request.isCurrent()) return;
      const list = response.data.branches || [];
      setBranches(list);
      if (response.data.error) setBranchesError(response.data.error);
      setSelectedBranch(current => current || localBranch || list[0] || 'main');
    } catch (error) {
      if (request.isCurrent()) {
        setBranchesError(apiErrorMessage(error, 'Failed to load branches'));
        setBranches([]);
      }
    } finally { request.finish(); }
  };

  const fetchHistory = useCallback(async () => {
    const request = startRead('history');
    if (!request) return;
    setHistoryLoading(true);
    setHistoryError(null);
    try {
      const response = await axios.get<UpdateHistoryResponse>('/api/system/updates/history', {
        params: { limit: 10 }, signal: request.signal, timeout: 15000,
      });
      if (request.isCurrent()) {
        setHistory(response.data.jobs || []);
        setCliReceipts(response.data.cli_receipts || []);
      }
    } catch (error) {
      if (request.isCurrent()) {
        setHistoryError(apiErrorMessage(error, 'Failed to load update history'));
        setHistory([]);
        setCliReceipts([]);
      }
    } finally {
      if (request.isCurrent()) setHistoryLoading(false);
      request.finish();
    }
  }, [startRead]);

  const fetchRollbackPoint = useCallback(async () => {
    try {
      const response = await axios.get<RollbackPoint>('/api/system/updates/rollback-point', { timeout: 15000 });
      if (mounted.current) setRollbackPoint(response.data && typeof response.data.available === 'boolean' ? response.data : null);
    } catch {
      if (mounted.current) setRollbackPoint(null);
    }
  }, []);
  useEffect(() => { void fetchRollbackPoint(); }, [history, fetchRollbackPoint]);

  // B3 impact for confirms; null when the summary cannot be read (the confirm then says so).
  const readImpact = async (target: 'stable' | 'main' | 'custom', ref: string, includeUi: boolean, includeCli: boolean) => {
    try {
      const response = await axios.get<UpdateImpact>('/api/system/updates/impact', {
        params: { target, ...(target === 'main' ? {} : { ref }), include_ui: includeUi, include_cli: includeCli }, timeout: 20000,
      });
      return response.data && Array.isArray(response.data.containers_restarting) ? response.data : null;
    } catch {
      return null;
    }
  };

  const checkUpdates = async (opts?: { force?: boolean }) => {
    const request = startRead('status');
    if (!request) return;
    cancelRead('branches');
    cancelRead('plan');
    setCheckVersion(++statusGeneration.current);
    setInitialized(false);
    setPlanResult(null);
    setPlanFailure(null);
    setRunError(null);
    setStatusError(null);
    setBranchesError(null);
    setLocalChangesPolicy('');
    setStatusLoading(true);
    try {
      const response = await axios.get<UpdatesStatus>('/api/system/updates/status', {
        params: { check_remote: true, build_updater: true, force: opts?.force ? true : false }, signal: request.signal,
      });
      if (!request.isCurrent()) return;
      setStatus(response.data);
      const localBranch = response.data.local?.branch || 'main';
      setSelectedBranch(localBranch === 'detached' ? 'main' : localBranch);
      const branchPreviewAllowed = !response.data.error || response.data.stable_diverged === true ||
        response.data.error === 'No v* tags found on remote';
      setInitialized(branchPreviewAllowed && response.data.local_status_available !== false);
      try {
        localStorage.setItem('aava_update_status', JSON.stringify({
          checked_at: new Date().toISOString(), update_available: response.data.update_available ?? null,
          local_version: response.data.local?.deployed_tag || response.data.local?.describe || null,
          remote_version: response.data.remote?.latest_tag || null,
        }));
      } catch {
        console.warn('Update status checked, but browser cache storage is unavailable.');
      }
      void fetchHistory();
      if (targetModeRef.current === 'advanced') void loadBranches({ localBranch });
    } catch (error) {
      if (request.isCurrent()) {
        setStatusError(apiErrorMessage(error, 'Failed to check updates'));
        setInitialized(false);
      }
    } finally {
      if (request.isCurrent()) setStatusLoading(false);
      request.finish();
    }
  };

  const fetchUpdaterImageStatus = useCallback(async () => {
    const request = startRead('image', true);
    if (!request) return;
    try {
      const response = await axios.get<{ status: UpdaterImageStatus }>('/api/system/updates/updater-image/status', {
        signal: request.signal, timeout: 15000,
      });
      if (request.isCurrent()) setUpdaterImageStatus(response.data.status || null);
    } catch {
      // Best-effort progress signal; the status/plan/job read owns user-facing errors.
    } finally { request.finish(); }
  }, [startRead]);

  const copyRecoveryCommands = async (job: any) => {
    const preBranch = job?.pre_update_branch;
    const backupRel = job?.backup_dir_rel;
    if (!preBranch || !backupRel) return;

    const shQuote = (value: unknown) => `'${String(value ?? '').replace(/'/g, "'\\''")}'`;
    const composeTargets = job?.include_ui ? 'ai_engine local_ai_server admin_ui' : 'ai_engine local_ai_server';
    const repoRoot = job?.repo_root || job?.plan?.repo_root || '/root/Asterisk-AI-Voice-Agent';
    const sourceStop = `AVA cannot verify this backup version, so recovery stopped. 1. Open Updates and use Rollback on the newest update if offered; otherwise keep this backup. 2. Contact support with job ID ${String(job?.job_id || 'shown in Updates')}. Keep calls stopped until recovery is verified.`;
    const recovery = [
      '(',
      'set -e',
      '# Roll back only to the verified recorded source + restore operator config',
      '# NOTE: this restores code + config only. It does NOT restore agents.db or call_history.db.',
      '# Restore DB snapshots manually only when you are sure newer call/agent data can be discarded.',
      '# Installed AVA Bot is refreshed last; a failure there does not stop recovery.',
      `REPO=${shQuote(repoRoot)}`,
      'cd "$REPO"',
      'git() { command git -c safe.directory="$REPO" "$@"; }',
      '',
      `EXPECTED_SHA=${shQuote(job?.pre_update_sha || '')}`,
      `case "$EXPECTED_SHA" in ''|*[!0-9a-f]*) echo ${shQuote(sourceStop)} >&2; exit 2;; esac`,
      `[ "${'$'}{#EXPECTED_SHA}" -eq 40 ] || { echo ${shQuote(sourceStop)} >&2; exit 2; }`,
      `[ "$(git rev-parse --verify ${shQuote(`refs/heads/${preBranch}^{commit}`)})" = "$EXPECTED_SHA" ] || { echo ${shQuote(sourceStop)} >&2; exit 2; }`,
      `python3 cli/internal/updatepreflight/probe.py --project "$REPO" --services ${shQuote(composeTargets.split(' ').join(','))} || { echo 'Recovery stopped. Check the available disk and memory before retrying.' >&2; exit 2; }`,
      `git checkout --no-guess ${shQuote(preBranch)}`,
      `[ "$(git rev-parse --verify HEAD)" = "$EXPECTED_SHA" ] || { echo ${shQuote(sourceStop)} >&2; exit 2; }`,
      '',
      `cp -- ${shQuote(`${backupRel}/.env`)} .env`,
      `cp -- ${shQuote(`${backupRel}/config/ai-agent.yaml`)} config/ai-agent.yaml`,
      `cp -- ${shQuote(`${backupRel}/config/ai-agent.local.yaml`)} config/ai-agent.local.yaml 2>/dev/null || true`,
      `cp -- ${shQuote(`${backupRel}/config/users.json`)} config/users.json`,
      `rm -rf config/contexts && cp -r -- ${shQuote(`${backupRel}/config/contexts`)} config/contexts`,
      '',
      `[ "$(git rev-parse --verify HEAD)" = "$EXPECTED_SHA" ] || { echo ${shQuote(sourceStop)} >&2; exit 2; }`,
      `docker compose up -d --build ${composeTargets}`,
      'bash scripts/optional-refresh.sh || true',
      `[ "$(git rev-parse --verify HEAD)" = "$EXPECTED_SHA" ] || { echo ${shQuote(sourceStop)} >&2; exit 2; }`,
      ')',
    ].join('\n');

    const text = canRollbackJob(job) ? recovery : [
      '# Automatic rollback is unavailable. Keep this historical backup.',
      `# Keep this backup and contact support with job ID ${String(job?.job_id || 'shown in Updates')}.`,
      '# These commands only inspect the named branch. No checkout, configuration or service changes.',
      `cd ${shQuote(repoRoot)} || exit 2`,
      `git rev-parse --verify ${shQuote(`refs/heads/${preBranch}^{commit}`)}`,
      `printf '%s\\n' ${shQuote(job?.pre_update_sha || 'AVA cannot verify which version this backup belongs to; contact support with the job ID.')}`,
    ].join('\n');

    try {
      await navigator.clipboard.writeText(text);
      setCopiedJobId(job.job_id);
      setTimeout(() => setCopiedJobId(null), 2000);
    } catch (e) {
      window.prompt('Copy recovery commands:', text);
    }
  };

  const copyPlanErrorRecovery = async () => {
    if (!planRecoveryCommands) return;
    const copied = await copyTextToClipboard(planRecoveryCommands);
    if (!copied) {
      window.prompt('Copy recovery commands:', planRecoveryCommands);
      return;
    }
    setPlanRecoveryCopied(true);
    setTimeout(() => setPlanRecoveryCopied(false), 2000);
  };

  // Once accepted by the server, keep the job ID even if the page unmounted
  // during the write, so returning to Updates resumes its status instead of resubmitting.
  const followJob = (id: string, recovered = false) => {
    let persisted = true;
    try {
      localStorage.setItem('aava_update_job_id', id);
    } catch {
      persisted = false;
      // Browser storage failure must not turn an accepted write into a retry.
      console.warn('Update job accepted, but browser recovery storage is unavailable.');
    }
    if (mounted.current) {
      setJobId(id);
      setRunning(true);
      setRecoveryNotice(!persisted
        ? `Following job ${id}, but browser recovery storage is unavailable. Keep this page open, or use Recent Runs → Follow job after returning.`
        : recovered ? `Following job ${id} from Recent Runs. No action was repeated.` : null);
    }
  };

  const reconcileSubmission = async () => {
    const request = startRead('recovery');
    if (!request) return false;
    try {
      const response = await axios.get<UpdateHistoryResponse>('/api/system/updates/history', {
        params: { limit: 25 }, signal: request.signal, timeout: 15000,
      });
      if (!request.isCurrent()) return false;
      const ids = [...new Set(response.data.jobs.map(activeJobId).filter((id): id is string => id !== null))];
      if (ids.length !== 1) return false;
      // This might be another operator's job (409). Follow confirmed server state,
      // without claiming that our request succeeded or repeating an uncertain write.
      followJob(ids[0], true);
      return true;
    } catch {
      return false;
    } finally { request.finish(); }
  };

  const refreshObservedJob = async () => {
    const owner=jobView;
    if (!owner.id) return null;
    const request=startRead('job');
    if (!request) return null;
    try {
      const response=await axios.get<UpdateJobResponse>(`/api/system/updates/jobs/${owner.id}`,{params:{reconcile:true},signal:request.signal,timeout:15000});
      if (!request.isCurrent()||activeJobView.current!==owner) return null;
      setJob(response.data.job);setLogTail(response.data.log_tail||'');
      return response.data.job;
    } catch {
      if (request.isCurrent()&&activeJobView.current===owner) setCancelError('AVA cannot confirm this update’s state. Refresh this job before taking another action.');
      return null;
    } finally {request.finish();}
  };

  const markUpdateStopped = async () => {
    const owner=jobView;
    if (actionLock.current||!owner.id) return;
    actionLock.current=true;setActionPending(true);setCancelError(null);
    const stillOwned=()=>mounted.current&&activeJobView.current===owner;
    try {
      const fresh=await refreshObservedJob();
      if (!stillOwned()||fresh?.job_id!==owner.id||fresh?.runner_reconciliation?.state!=='stopped'||
          fresh.runner_reconciliation.can_cancel!==true||!fresh.control_version) return;
      const accepted=await confirm({title:'Mark this update as stopped?',
        description:'Mark this update as stopped. AVA has checked that no updater is running. Your installation is not changed by this.',
        confirmText:'Mark as stopped',variant:'default'});
      if (!accepted||!stillOwned()||currentJob.current?.control_version!==fresh.control_version) return;
      const response=await axios.post<UpdateJobResponse>(`/api/system/updates/jobs/${owner.id}/cancel`,{expected_state:fresh.control_version});
      if (!stillOwned()) return;
      if (response.data.job?.job_id!==owner.id||response.data.job?.status!=='cancelled') throw new Error('No stopped state was confirmed. Refresh this job.');
      setJob(response.data.job);setRunning(false);
      setRecoveryNotice('This update is marked stopped. Its backups are kept. Review any recovery action separately.');
      void fetchHistory();
    } catch(error) {
      if (stillOwned()) {
        const detail=apiErrorMessage(error,'No stopped state was confirmed. Refresh this job.');
        setCancelError(detail);
        setJob((previous:Record<string,unknown>|null)=>previous?{...previous,runner_reconciliation:{state:'unknown',can_cancel:false,detail}}:previous);
      }
    } finally {actionLock.current=false;if(mounted.current)setActionPending(false);}
  };

  // Recovery uses independent, server-verified job evidence and fresh confirmation.
  const rollbackFromJob = async (sourceJob: any, eligible = canRollbackJob) => {
    if (actionLock.current || running || unfinishedJob || statusLoading || isCliReceipt(sourceJob) || !eligible(sourceJob)) return;
    actionLock.current = true;
    setActionPending(true);
    const owner = jobView;
    const generation = statusGeneration.current;
    const { job_id: fromJobId, pre_update_branch: preBranch, backup_dir_rel: backupRel, pre_update_sha: preSha } = sourceJob;
    const stillOwned = () => mounted.current && activeJobView.current === owner && generation === statusGeneration.current &&
      historyRef.current.some(item => item.job_id === fromJobId && eligible(item) &&
        item.pre_update_branch === preBranch && item.backup_dir_rel === backupRel && item.pre_update_sha === preSha);
    let submitted = false;
    try {
      const impact = await readImpact('main', 'main', Boolean(sourceJob.include_ui), false);
      if (!stillOwned()) return;
      const restoring = eligible === canRollbackToPoint && rollbackPoint && rollbackPoint.job_id === fromJobId
        ? (rollbackPoint.restores_version || rollbackPoint.restores_ref || preBranch) : preBranch;
      const services = [...new Set([...(sourceJob.plan?.services_rebuild || []), ...(sourceJob.plan?.services_restart || [])])];
      const accepted = await confirm({
        title: `Roll back to ${restoring}?`,
        description: `Source job: ${fromJobId}\nPre-update branch: ${preBranch}\nVerified source: ${preSha}\nBackup: ${backupRel}\n\nThis will checkout the pre-update branch and restore operator config from the backup. Services may rebuild/restart.\n\nNote: this restores code + config only — it does NOT touch agents.db. To revert the YAML->agents.db migration too, see docs/OPERATOR_MIGRATION.md (Rollback).`,
        impact: { containers: services.length ? services : ['ai_engine', 'local_ai_server', ...(sourceJob.include_ui ? ['admin_ui'] : [])],
          callsInProgress: impact?.calls_in_progress_known ? impact.calls_in_progress : null, downtime: downtimeText(impact?.expected_downtime_seconds) },
        confirmText: 'Roll back', variant: 'destructive',
      });
      if (!accepted || !stillOwned()) return;
      const force = await confirm({
        title: 'Active-Call Safety',
        description: 'Rollback will refuse to rebuild or restart ai_engine if active calls are detected.\n\nChoose Keep Guard for normal safe rollback behavior. Choose Enable Override only if you intentionally want rollback to proceed even when calls are active.',
        confirmText: 'Enable Override', cancelText: 'Keep Guard', variant: 'destructive',
      });
      if (!stillOwned()) return;
      setRunError(null);
      setRecoveryNotice(null);
      setSubmissionError(null);
      setSubmissionOwnershipRefusal(false);
      setSubmissionRecoveryRef(undefined);
      setSubmissionUnconfirmed(false);
      submitted = true;
      const response = await axios.post('/api/system/updates/rollback', { from_job_id: fromJobId, force_active_calls: force });
      followJob(response.data.job_id);
    } catch (error) {
      if (majorUpdate && describeApiError(error).status === 409 && stillOwned()) preparation.invalidate(error);
      const ownershipResponse=submitted&&isOwnershipRefusalResponse(error);
      const recovered = submitted && !ownershipResponse && isUncertainSubmission(error) && await reconcileSubmission();
      if (submitted) {
        if (mounted.current && (!recovered || describeApiError(error).status === 409)) {
          const unconfirmed=!ownershipResponse&&isUncertainSubmission(error)&&describeApiError(error).status!==409;
          setSubmissionError(`Rollback from ${fromJobId} ${unconfirmed?'startup unconfirmed':'failed'}: ${apiErrorMessage(error, unconfirmed?'Startup receipt was not confirmed':'Failed to start rollback')}`);
          setSubmissionOwnershipRefusal(ownershipResponse);
          setSubmissionRecoveryRef(typeof sourceJob.ref==='string'?sourceJob.ref:undefined);
          setSubmissionUnconfirmed(unconfirmed);
        }
      } else if (mounted.current && activeJobView.current === owner) {
        setRunError(apiErrorMessage(error, 'Failed to confirm rollback'));
      }
    } finally {
      actionLock.current = false;
      if (mounted.current) setActionPending(false);
    }
  };

  const fetchPlan = useCallback(async () => {
    const query = planQuery;
    if (!query || activePlanQuery.current !== query) return;
    const request = startRead('plan');
    if (!request) return;
    setPlanResult(null);
    setPlanFailure(null);
    try {
      const response = await axios.get<{ plan: UpdatePlan }>('/api/system/updates/plan', {
        params: { ref: query.ref, include_ui: query.includeUI, checkout: query.checkout, local_changes: query.localChanges },
        signal: request.signal,
      });
      if (request.isCurrent() && activePlanQuery.current === query) setPlanResult({ query, value: response.data.plan });
    } catch (error) {
      if (request.isCurrent() && activePlanQuery.current === query) setPlanFailure({ query, message: apiErrorMessage(error, 'Failed to compute update plan') });
    } finally { request.finish(); }
  }, [planQuery, startRead]);

  // Availability is backend-owned; this action performs the normal fresh preview
  // and confirmation and never repeats an uncertain POST.
  const retryBuild = async (sourceJob: any) => {
    if (actionLock.current || running || statusLoading || !canRetryBuild(sourceJob)) return;
    const request = startRead('retry');
    if (!request) return;
    actionLock.current = true;
    setActionPending(true);
    setRunError(null);
    const generation = statusGeneration.current;
    const binding = sourceJob.build_retry.binding;
    const snapshot = JSON.stringify(binding);
    const owner = actionView;
    const ownerJob = jobView;
    const stillOwned = () => {
      const current = [jobDataRef.current, ...historyRef.current].find(item => item?.job_id === binding.source_job_id);
      return request.isCurrent() && generation === statusGeneration.current && activeActionView.current === owner && activeJobView.current === ownerJob &&
        canRetryBuild(current) && JSON.stringify(current.build_retry.binding) === snapshot;
    };
    let submitted = false;
    try {
      const response = await axios.get<{ plan: UpdatePlan & { retry_binding?: unknown } }>('/api/system/updates/plan', {
        params: { ref: sourceJob.ref, include_ui: Boolean(sourceJob.include_ui), checkout: false, local_changes: 'abort', retry_job_id: binding.source_job_id },
        signal: request.signal, timeout: 120000,
      });
      if (!stillOwned()) return;
      const preview = response.data.plan;
      if (preview.new_sha !== binding.target_sha || preview.old_sha !== binding.checkout_sha || preview.dirty ||
          JSON.stringify(preview.services_rebuild) !== JSON.stringify(binding.services_rebuild) ||
          JSON.stringify(preview.services_restart) !== JSON.stringify(binding.services_restart) ||
          JSON.stringify(preview.retry_binding) !== snapshot || preview.active_calls_reachable !== true || preview.active_calls !== 0) {
        throw new Error('Retry refused: target, pending build or call state changed. Use a fresh normal update preview.');
      }
      const accepted = await confirm({
        title: 'Retry this failed build?', confirmText: 'Retry the build', variant: 'default',
        description: `Failed job: ${binding.source_job_id}\nExact target: ${binding.target_sha}\nWill rebuild: ${binding.services_rebuild.join(', ')}\nWill restart: ${binding.services_restart.join(', ') || 'none'}\nCompose changes: ${preview.compose_changed ? 'yes' : 'no'}\nActive calls: 0\n\nRetry the same pending build with the current capacity check. Checkout switching, local changes, host CLI updates and active-call override remain disabled. Services may restart after the build.`,
      });
      if (!accepted || !stillOwned()) return;
      submitted = true;
      setSubmissionError(null);
      setSubmissionOwnershipRefusal(false);
      setRecoveryNotice(null);
      const result = await axios.post('/api/system/updates/run', {
        ref: sourceJob.ref, include_ui: Boolean(sourceJob.include_ui), checkout: false,
        local_changes: 'abort', update_cli_host: false, force_active_calls: false, retry: binding,
      });
      followJob(result.data.job_id);
    } catch (error) {
      const ownershipResponse = isOwnershipRefusalResponse(error);
      const recovered = submitted && !ownershipResponse && isUncertainSubmission(error) && await reconcileSubmission();
      if (mounted.current && (!recovered || describeApiError(error).status === 409)) {
        const message = apiErrorMessage(error, 'Retry refused. Review the current build and connection before trying again.');
        if (submitted || (ownershipResponse && stillOwned())) {
          setSubmissionError(message);
          setSubmissionOwnershipRefusal(ownershipResponse);
        } else if (stillOwned()) setRunError(message);
      }
    } finally {
      request.finish();
      actionLock.current = false;
      if (mounted.current) setActionPending(false);
    }
  };

  const fetchFullLog = async () => {
    const owner = jobView;
    if (!owner.id || activeJobView.current !== owner) return;
    const request = startRead('log');
    if (!request) return;
    const isCurrent = () => request.isCurrent() && activeJobView.current === owner;
    setFullLogLoading(true);
    try {
      const response = await axios.get<{ log: string }>(`/api/system/updates/jobs/${owner.id}/log`, { signal: request.signal, timeout: 15000 });
      if (isCurrent()) setLogTail(response.data.log || '');
    } catch (error) {
      if (isCurrent()) setRunError(apiErrorMessage(error, 'Failed to load full log'));
    } finally {
      if (isCurrent()) setFullLogLoading(false);
      request.finish();
    }
  };

  // Jobs tab ?job=<id>: open that run with its full log loaded (the followed job reuses Load full log).
  const expandedJobId = pageTab === 'jobs' ? searchParams.get('job') : null;
  const followedTerminal = Boolean(job) && isTerminalUpdateStatus(job?.status);
  useEffect(() => {
    if (!expandedJobId || expandedJobId !== jobId || !followedTerminal) return;
    if (autoLoadedLog.current === expandedJobId) return;
    autoLoadedLog.current = expandedJobId;
    void fetchFullLog();
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [expandedJobId, jobId, followedTerminal]);
  useEffect(() => {
    if (!expandedJobId || expandedJobId === jobId) return;
    const abort = new AbortController();
    setOpenLog({ id: expandedJobId, text: null });
    setOpenJobDetails(null);
    axios.get<UpdateJobResponse>(`/api/system/updates/jobs/${expandedJobId}`, { signal: abort.signal, timeout: 15000 })
      .then(response => { if (!abort.signal.aborted && response.data.job?.job_id === expandedJobId) setOpenJobDetails({id: expandedJobId, job: response.data.job}); })
      .catch(() => { /* The log remains readable; missing job metadata authorizes no recovery action. */ });
    axios.get<{ log: string }>(`/api/system/updates/jobs/${expandedJobId}/log`, { signal: abort.signal, timeout: 15000 })
      .then(response => { if (!abort.signal.aborted) setOpenLog({ id: expandedJobId, text: response.data.log || '' }); })
      .catch(error => {
        if (abort.signal.aborted) return;
        setOpenLog({ id: expandedJobId, text: '' });
        notify('error', apiErrorMessage(error, 'Failed to load full log'));
      });
    return () => abort.abort();
  }, [expandedJobId, jobId]);

  const runUpdate = async () => {
    if (actionLock.current || preparationRequired || running || unfinishedJob || !plan || !planQuery || planLoading || localChangeChoiceRequired ||
        (activeCallOverrideRequired && (majorUpdate || !forceActiveCalls))) return;
    actionLock.current = true;
    setActionPending(true);
    const owner = actionView;
    const ownerJob = jobView;
    const stillOwned = () => mounted.current && activeActionView.current === owner && activeJobView.current === ownerJob;
    const payload = {
      include_ui: planQuery.includeUI, ref: planQuery.ref, checkout: planQuery.checkout,
      local_changes: localChangesPolicy || 'abort', update_cli_host: updateCliHost,
      cli_install_path: cliInstallPath.trim() || null, force_active_calls: majorUpdate ? false : forceActiveCalls,
    };
    const rebuild = plan.services_rebuild?.join(', ') || 'none';
    const restart = plan.services_restart?.join(', ') || 'none';
    const skipped = Object.entries(plan.skipped_services || {}).map(([key, value]) => `${key}:${value}`).join(', ') || 'none';
    const localChangeText = plan.dirty ? localChangesPolicy === 'retain'
      ? 'retain local tracked changes (stash and reapply; may conflict)'
      : 'overwrite local tracked code changes and restore operator config from backup' : 'none detected';
    let submitted = false;
    try {
      setRunError(null);
      const source = targetMode === 'advanced' ? 'custom' : targetMode;
      const impact = await readImpact(source, planQuery.ref, planQuery.includeUI, updateCliHost);
      if (!stillOwned()) return;
      const fromVersion = impact?.from_version || status?.local?.deployed_tag || status?.local?.describe || 'unknown';
      const fromWhere = [impact?.from_ref || status?.local?.branch, impact?.from_commit || status?.local?.head_sha?.slice(0, 7)].filter(Boolean).join(' · ') || 'unknown';
      const containers = impact?.preview_available ? impact.containers_restarting : [...new Set([...(plan.services_rebuild || []), ...(plan.services_restart || [])])];
      const calls = impact?.calls_in_progress_known ? impact.calls_in_progress : typeof plan.active_calls === 'number' ? plan.active_calls : null;
      const accepted = await confirm({
        title: `Update to ${impact?.target_version || planQuery.ref} (${targetMode === 'stable' ? 'stable' : targetMode === 'main' ? 'main' : 'branch'})?`,
        description: [
          `From ${fromVersion} on ${fromWhere}.`,
          `Rollback point taken first (config + compose).`,
          impact?.optional_services || OPTIONAL_SERVICES_RULE,
          `Update UI: ${includeUI ? 'yes' : 'no'} · Update CLI: ${updateCliHost ? 'yes' : 'no'} · Files changed: ${plan.changed_file_count ?? 'unknown'}`,
          ...(plan.dirty ? [`Local changes: ${localChangeText}`] : []),
          ...(Object.keys(plan.skipped_services || {}).length ? [`Skipped services: ${skipped}`] : []),
          ...(majorUpdate && !preparation.ownBackup ? [backupWarning] : []),
          ...(forceActiveCalls ? ['Active-call override enabled.'] : []),
          ...(impact && !impact.preview_available ? ['Run Refresh preview again for the latest impact.'] : []),
          ...(!impact ? ['The impact summary could not be read; figures come from the preview.'] : []),
          calls ? 'Wait for the calls to finish, or start now.' : '',
        ].filter(Boolean).join('\n'),
        impact: { containers: containers.length ? containers : [`rebuild: ${rebuild}`, `restart: ${restart}`], callsInProgress: calls, downtime: downtimeText(impact?.expected_downtime_seconds) },
        confirmText: 'Start update', variant: 'default',
      });
      if (!accepted || !stillOwned()) return;
      if (majorUpdate) {
        const saved = await preparation.save(plan.target_commit);
        if (!saved || !stillOwned()) return;
      }
      setRecoveryNotice(null);
      setSubmissionError(null);
      setSubmissionOwnershipRefusal(false);
      setSubmissionRecoveryRef(undefined);
      setSubmissionUnconfirmed(false);
      submitted = true;
      const response = await axios.post('/api/system/updates/run', payload);
      followJob(response.data.job_id);
    } catch (error) {
      const ownershipResponse=submitted&&isOwnershipRefusalResponse(error);
      const recovered = submitted && !ownershipResponse && isUncertainSubmission(error) && await reconcileSubmission();
      if (submitted) {
        if (mounted.current && (!recovered || describeApiError(error).status === 409)) {
          const unconfirmed=!ownershipResponse&&isUncertainSubmission(error)&&describeApiError(error).status!==409;
          setSubmissionError(`Update to ${payload.ref} ${unconfirmed?'startup unconfirmed':'failed'}: ${apiErrorMessage(error, unconfirmed?'Startup receipt was not confirmed':'Failed to start update')}`);
          setSubmissionOwnershipRefusal(ownershipResponse);
          setSubmissionRecoveryRef(payload.ref);
          setSubmissionUnconfirmed(unconfirmed);
        }
      } else if (stillOwned()) {
        setRunError(apiErrorMessage(error, 'Failed to confirm update'));
      }
    } finally {
      actionLock.current = false;
      if (mounted.current) setActionPending(false);
    }
  };

  useEffect(() => { void fetchPlan(); }, [fetchPlan]);

  useEffect(() => {
    const owner = jobView;
    if (!owner.id) return;
    let stopped = false;
    let timer: number | undefined;
    let notFoundCount = 0;
    const tick = async () => {
      if (stopped || activeJobView.current !== owner) return;
      const request = startRead('job', true);
      if (!request) return;
      const isCurrent = () => !stopped && request.isCurrent() && activeJobView.current === owner;
      let terminal = false;
      try {
        const response = await axios.get<UpdateJobResponse>(`/api/system/updates/jobs/${owner.id}`, { signal: request.signal, timeout: 15000 });
        if (!isCurrent()) return;
        notFoundCount = 0;
        setJob(response.data.job);
        setLogTail(response.data.log_tail || '');
        terminal = isTerminalUpdateStatus(response.data.job?.status);
        setRunning(!terminal);
        setRunError(null);
        if (terminal) void fetchHistory();
      } catch (error) {
        if (!isCurrent()) return;
        if (axios.isAxiosError(error) && error.response?.status === 404 && ++notFoundCount >= 10) {
          terminal = true;
          setRunning(false);
          setJobId(null);
          localStorage.removeItem('aava_update_job_id');
          setRunError('Update job not found (may be stale or pruned).');
        } else if (!(axios.isAxiosError(error) && error.response?.status === 404)) {
          // Unknown job state stays locked, including after an Admin UI restart.
          setRunError(`Waiting for Admin UI/update job to come back online: ${apiErrorMessage(error, 'Failed to read update job')}`);
        }
      } finally {
        const retry = isCurrent() && !terminal;
        request.finish();
        if (retry) timer = window.setTimeout(tick, 2000);
      }
    };
    void tick();
    return () => { stopped = true; window.clearTimeout(timer); cancelRead('job'); };
  }, [jobView, startRead, cancelRead, fetchHistory]);

  useEffect(() => {
    if (!(statusLoading || planLoading || running)) return;
    void fetchUpdaterImageStatus();
    const interval = window.setInterval(fetchUpdaterImageStatus, 1500);
    return () => { window.clearInterval(interval); cancelRead('image'); };
  }, [statusLoading, planLoading, running, fetchUpdaterImageStatus, cancelRead]);

  useEffect(() => {
    if ((majorUpdate || !activeCallOverrideRequired) && forceActiveCalls) setForceActiveCalls(false);
  }, [majorUpdate, activeCallOverrideRequired, forceActiveCalls]);

  const renderUpdaterImageStatus = (section: 'status' | 'plan' | 'run') => {
    if (!updaterImageVisible) return null;
    if (section === 'status' && !statusLoading && updaterImageStatus?.status !== 'error') return null;
    if (section === 'plan' && (!planLoading || statusLoading)) return null;
    if (section === 'run' && (!running || statusLoading || planLoading)) return null;
    const st = updaterImageStatus?.status || 'unknown';
    const phase = updaterImageStatus?.phase || 'updater image';
    const tail = updaterImageStatus?.detail_tail || [];
    const isActive = st === 'running';
    const isError = st === 'error';
    return (
      <div
        className={`rounded-md border p-3 text-xs ${
          isError
            ? 'border-destructive/30 bg-destructive/10'
            : 'border-border bg-card/30'
        }`}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 font-medium">
            {isError ? (
              <XCircle className="w-3.5 h-3.5 text-destructive" />
            ) : isActive ? (
              <RefreshCw className="w-3.5 h-3.5 animate-spin" />
            ) : (
              <CheckCircle2 className="w-3.5 h-3.5" />
            )}
            <span className="capitalize">{phase.replace(/_/g, ' ')}</span>
          </div>
          {updaterImageStatus?.updated_at && <div className="text-muted-foreground">{updaterImageStatus.updated_at}</div>}
        </div>
        <div className="mt-1 text-muted-foreground">{updaterImageStatus?.message || 'Preparing updater image'}</div>
        {updaterImageStatus?.image && <div className="mt-1 font-mono break-all">{updaterImageStatus.image}</div>}
        {tail.length ? (
          <pre className="mt-2 max-h-[160px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-background/70 p-2 font-mono">
            {tail.join('\n')}
          </pre>
        ) : null}
      </div>
    );
  };

  const previewLabel = useMemo(() => {
    if (!initialized) return 'Not checked';
    if (!plan) return planLoading ? 'Loading preview…' : 'Preview unavailable';
    if (plan.would_abort) return 'Blocked (dirty tree)';
    if (plan.relation === 'behind') return 'Update available';
    if (plan.relation === 'equal') return 'Up to date';
    if (plan.relation === 'ahead') return 'Local ahead';
    if (plan.relation === 'diverged') return 'Diverged';
    return plan.relation || 'Unknown';
  }, [initialized, plan, planLoading]);

  const previewIcon = useMemo(() => {
    if (!initialized) return <AlertTriangle className="w-4 h-4 text-muted-foreground" />;
    if (planLoading) return <RefreshCw className="w-4 h-4 animate-spin text-muted-foreground" />;
    if (!plan) return <AlertTriangle className="w-4 h-4 text-muted-foreground" />;
    if (plan.relation === 'behind') return <AlertTriangle className="w-4 h-4 text-yellow-500" />;
    if (plan.relation === 'equal' || plan.relation === 'ahead') return <CheckCircle2 className="w-4 h-4 text-primary" />;
    if (plan.relation === 'diverged') return <AlertTriangle className="w-4 h-4 text-yellow-500" />;
    return <AlertTriangle className="w-4 h-4 text-muted-foreground" />;
  }, [initialized, plan, planLoading]);

  const runningVersion = status?.running?.version || null;
  const checkoutVersion = status?.local?.describe || status?.local?.deployed_tag || null;
  const latestTag = status?.remote?.latest_tag || null;
  const releaseError = Boolean(statusError || status?.error && !status.stable_diverged && status.error !== 'Not checked' && status.error !== 'No v* tags found on remote');
  const releaseChecked = Boolean(status && status.error !== 'Not checked');
  const statusDetail = releaseChecked && !statusError
    ? status?.stable_diverged ? 'Stable cannot fast-forward this checkout. Select Main or Advanced to preview a branch.' : status?.error
    : null;
  const lastJob = displayedHistory[0] ?? job;
  const lastJobStatus = lastJob ? String(lastJob.status || 'unknown').toLowerCase().replace(/_/g, ' ') : null;
  const lastJobFailed = ['failed', 'validation failed'].includes(lastJobStatus || '');
  const pointJob = rollbackPoint?.job_id ? history.find(item => item.job_id === rollbackPoint.job_id && !isCliReceipt(item)) : undefined;
  const pointReady = Boolean(pointJob && canRollbackToPoint(pointJob) && !statusLoading);
  const runningLabel = runningVersion ? `Running ${runningVersion}` : 'Running build unverified';
  const availableFact = (() => {
    if (releaseError) return 'Release check unavailable';
    if (!releaseChecked) return 'Not checked yet';
    if (!latestTag) return 'No release found';
    if (status?.stable_diverged) return `Checkout diverged from ${latestTag}`;
    if (status?.update_available === true) return `${latestTag} available`;
    if (status?.update_available === false) return `Up to date (${latestTag})`;
    return `${latestTag} found; comparison unavailable`;
  })();
  const headerFacts = [availableFact, ...(lastJobStatus ? [`Last job ${lastJobStatus}`] : []), 'Minimum Docker version for web updates is 23'];
  const branchSha = status ? [status.local?.branch, status.local?.head_sha?.slice(0, 7)].filter(Boolean).join(' · ') : '';
  const currentMajor = /^v?(\d+)\.\d+\.\d+/.exec(checkoutVersion || runningVersion || '');
  const showPreparation = plan?.preparation_required === true || !currentMajor || Number(currentMajor[1]) < 8;

  // The followed job's live tail shows only while it runs; finished jobs open from the Last job card (D96 round 2).
  const jobStatus = String(job?.status || '').toLowerCase();
  const jobLive = Boolean(job) && !isTerminalUpdateStatus(jobStatus);
  const openJobId = expandedJobId;
  const ownershipNotice = jobOwnershipRefusal && !planOwnershipRefusal && !submissionOwnershipRefusal && <div className="rounded-md border border-destructive/30 bg-destructive/10 p-3">
    <UpdateOwnershipNotice key={job?.job_id} targetRef={job?.ref} />
  </div>;
  const failureEvidence = job?.failure_reason && !jobOwnershipRefusal && (
    <FailedBuildEvidence reason={job.failure_reason} stage={job.failed_stage} evidence={job.build_failure} runtimeEvidence={job.runtime_failure} retryReason={job.build_retry?.reason}
      onReviewUpdate={() => checkUpdates()}
      onRetry={canRetryBuild(job) ? () => retryBuild(job) : undefined} retryDisabled={actionPending || running || statusLoading}/>
  );
  const jobOutput = <div className="border border-border rounded-lg bg-card/30 p-3">
    <div className="mb-2 flex items-center justify-between gap-2">
      <div className="text-xs text-muted-foreground">{jobLive ? 'Live output (tail)' : 'Job log'}</div>
      {jobId && (
        <button
          onClick={fetchFullLog}
          disabled={fullLogLoading}
          className="text-xs px-2 py-1 rounded-md border border-border hover:bg-accent disabled:opacity-50"
          title="Load full log"
        >
          {fullLogLoading ? 'Loading…' : 'Load full log'}
        </button>
      )}
    </div>
    <pre className="text-xs font-mono whitespace-pre-wrap break-words max-h-[340px] overflow-auto">
      {logTail || (job && isTerminalUpdateStatus(jobStatus) ? 'No log available for this job.' : 'No output yet.')}
    </pre>
  </div>;
  const interruptedEvidence = <>          {unfinishedJob && <section role="status" className="space-y-2 rounded-md border border-border p-3 text-sm">
            <h3 className="font-medium">{!job?.runner_reconciliation?'Latest updater report':job.runner_reconciliation.state==='running'?'Update still in progress':job.runner_reconciliation.state==='stopped'?'Update status unconfirmed':'Cannot confirm update state'}</h3>
            <p>{job?.runner_reconciliation?.detail||'Follow this saved job. Use the check below if you need a fresh runner observation.'}</p>
            {unconfirmedJob&&<InterruptedUpdateGuidance unreadable={job?.record_unavailable===true}/>}
            <button type="button" onClick={()=>{void refreshObservedJob();}} disabled={actionPending} className="rounded-md border border-border px-3 py-2 hover:bg-accent">Check update state again</button>
            {job?.runner_reconciliation?.state==='stopped'&&job.runner_reconciliation.can_cancel===true&&job.control_version&&
              <button type="button" onClick={markUpdateStopped} disabled={actionPending} className="ml-2 rounded-md border border-border px-3 py-2 hover:bg-accent">Mark this update as stopped</button>}
            {cancelError&&<p role="alert" className="text-destructive">{cancelError}</p>}
          </section>}

          <InterruptedFinishEvidence job={job}/>
</>;
  const liveJob = job && jobLive && <section aria-label="Current job" className="space-y-3 rounded-lg border bg-card p-5">
    <div className="flex items-center gap-2 text-sm">
      <RefreshCw className={`w-4 h-4 text-muted-foreground${unconfirmedJob ? '' : ' animate-spin'}`} />
      <div className="font-medium capitalize">{unconfirmedJob ? 'Status unconfirmed' : String(job.status || 'running').replace(/_/g, ' ')}</div>
      {job.exit_code !== undefined && job.exit_code !== null && <div className="text-muted-foreground">exit={job.exit_code}</div>}
    </div>
    {interruptedEvidence}
    {ownershipNotice}
    {failureEvidence}
    {jobOutput}
  </section>;
  const submissionNotice = submissionError && <div role="alert" className="text-sm text-destructive">
    {submissionUnconfirmed && <InterruptedUpdateGuidance/>}
    <Source775Fallback targetRef={submissionRecoveryRef || targetRef} />
    {submissionOwnershipRefusal ? <div className="space-y-2">
      {!planOwnershipRefusal && <UpdateOwnershipNotice key={submissionRecoveryRef} targetRef={submissionRecoveryRef} />}
      <details>
        <summary className="cursor-pointer text-xs">Technical details</summary>
        <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">{submissionError}</pre>
      </details>
    </div> : submissionError}
  </div>;
  // Jobs tab: the entry named by ?job= is expanded; the followed job is listed even before history loads.
  const runs = openJobId && job?.job_id === openJobId && !displayedHistory.some(h => h.job_id === openJobId) ? [job, ...displayedHistory] : displayedHistory;
  const openRunDetails = (id: string) => id === jobId
    ? (jobLive ? <p className="text-xs text-muted-foreground">Live output is pinned above.</p> : <div className="space-y-3">{interruptedEvidence}{ownershipNotice}{failureEvidence}{jobOutput}</div>)
    : <><InterruptedFinishEvidence job={openJobDetails?.id === id ? openJobDetails.job : null}/><pre className="max-h-[340px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border bg-card/30 p-3 font-mono text-xs">
      {openLog?.id !== id || openLog.text === null ? 'Loading…' : openLog.text || 'No log available for this job.'}
    </pre></>;

  return (
    <div className="space-y-6">
      <PageHeader
        title="Updates"
        readiness={{ label: runningLabel, facts: headerFacts, ready: lastJobFailed ? false : undefined }}
        actions={<>
          <Button variant="secondary" size="sm" onClick={() => checkUpdates({ force: true })} disabled={statusLoading} title="Force refresh (ignore cached status)">Force refresh</Button>
          <Button size="sm" onClick={() => checkUpdates()} disabled={statusLoading} title="Check updates">{statusLoading ? 'Checking…' : 'Check updates'}</Button>
        </>}
      />

      <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
        <SummaryCard title="Running" meta="This installation"
          footnote={runningVersion ? 'Verified packaged Admin build. Deployment time is not inferred from job history.' : 'Running build identity is unavailable.'}>
          <Figure className="mt-3" value={runningVersion || '—'} caption="Version"/>
          {status?.running?.head_sha && <div className="mt-3"><StatusBadge>{status.running.head_sha.slice(0, 7)}</StatusBadge></div>}
          {checkoutVersion && <p className="mt-3 text-sm text-muted-foreground">Checkout {checkoutVersion}{branchSha ? ` · ${branchSha}` : ''}</p>}
        </SummaryCard>
        <SummaryCard title="Available" meta="Latest release"
          footnote={!releaseError && latestTag ? <a href={releaseNotesUrl(latestTag)} target="_blank" rel="noopener noreferrer" className="text-brand-text hover:underline">Release notes</a>
            : releaseError ? statusError || status?.error || 'Check updates to retry the release lookup.' : 'Check updates loads the latest release and its release notes.'}>
          <Figure className="mt-3" value={releaseError ? 'Unavailable' : releaseChecked ? latestTag || 'None' : '—'} caption={releaseError ? 'Release check failed' : !releaseChecked ? 'Not checked' : status?.update_available ? 'Update available' : 'Latest release'}/>
        </SummaryCard>
        <SummaryCard title="Last job" meta={lastJob ? `${lastJob.origin === 'cli' ? 'Host CLI' : 'Web updater'} · ${lastJob.ref || 'Target unavailable'}` : undefined}
          footnote={isCliReceipt(lastJob) ? 'CLI outcome as recorded. Private backups are not verified UI rollback points.' : lastJob ? <>{`${relativeTime(lastJob.finished_at || lastJob.started_at)} · `}<Link to={lastJob.job_id ? `?tab=jobs&job=${encodeURIComponent(lastJob.job_id)}` : '?tab=jobs'} className="text-brand-text hover:underline">Open its log</Link></>
            : historyError ? 'Update history unavailable.' : initialized ? 'No update jobs yet.' : 'Check updates to load jobs.'}>
          <Figure className="mt-3" value={<span className={lastJobFailed ? 'text-danger' : undefined}>{lastJobStatus ? lastJobStatus.charAt(0).toUpperCase() + lastJobStatus.slice(1) : 'None'}</span>}
            caption={lastJob ? `exit ${lastJob.exit_code ?? '—'}` : 'Status'}/>
          {lastJob?.job_id && <div className="mt-3 flex flex-wrap gap-1.5"><StatusBadge>{lastJob.job_id}</StatusBadge></div>}
        </SummaryCard>
        <SummaryCard title="Rollback point" meta={pointReady ? "Verified for UI restore" : "UI restore not verified"}
          footnote={rollbackPoint?.available ? <span className="flex items-center justify-between gap-2">
            <span>{rollbackPoint.excludes_note || 'Call history and recordings are not touched.'}</span>
            <button type="button" onClick={() => pointJob && void rollbackFromJob(pointJob, canRollbackToPoint)} disabled={!pointReady || actionPending || running}
              title={pointReady ? undefined : initialized ? (pointJob?.rollback_source?.reason || 'This backup cannot be verified.') : 'Check updates first to verify this backup.'}
              className="whitespace-nowrap font-medium text-brand-text hover:underline disabled:opacity-50">Roll back →</button>
          </span> : 'No eligible UI rollback point is verified. Private or CLI backups may exist.'}>
          <div className="mt-3 flex gap-6">
            <Figure value={rollbackPoint?.available ? rollbackPoint.restores_version || rollbackPoint.restores_ref || 'unknown' : 'None'} caption="Restores to"/>
            {rollbackPoint?.available && <Figure value={relativeTime(rollbackPoint.taken_at)} caption="Taken"/>}
          </div>
          {rollbackPoint?.available && <div className="mt-3 flex flex-wrap gap-1.5">
            {rollbackPoint.job_id && <StatusBadge>{`job ${rollbackPoint.job_id}`}</StatusBadge>}
            {!!rollbackPoint.covers?.length && <StatusBadge>{rollbackPoint.covers.join(' + ')}</StatusBadge>}
          </div>}
        </SummaryCard>
      </div>

      <TabStrip tabs={UPDATE_TABS} label="Updates sections" />

      {pageTab === 'check' && <div className="space-y-6">
        {(branchesError || statusDetail || (!releaseError && status?.changelog_latest) || updaterImageVisible) && <section aria-label="Update status" className="space-y-2 rounded-lg border bg-card p-5">
          {branchesError && <div className="text-sm text-muted-foreground">{branchesError}</div>}
          {statusDetail && <div className="text-sm text-muted-foreground">{statusDetail}</div>}
          {renderUpdaterImageStatus('status')}
          {!releaseError && status?.changelog_latest ? (
            <details className="text-sm">
              <summary className="cursor-pointer text-muted-foreground">Latest release notes</summary>
              <pre className="mt-2 max-h-[260px] overflow-auto whitespace-pre-wrap break-words font-mono text-xs">{status.changelog_latest}</pre>
            </details>
          ) : null}
        </section>}

        <section aria-label="Target and preview" className="rounded-lg border bg-card p-5">
          <div className="mb-1 flex flex-wrap items-center gap-2">
            {previewIcon}
            <h2 className="font-semibold">Select target and preview</h2>
            <span className="text-sm text-muted-foreground">· {previewLabel}</span>
          </div>
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            Web updates and rollback require Docker 23 or later (
            <a className="underline" href="https://docs.docker.com/engine/install/" target="_blank" rel="noopener noreferrer">Docker installation guide</a>
            ). On older Docker, use the guarded host CLI only if its preflight checks pass.
          </p>
          <div role="radiogroup" aria-label="Update target" className="divide-y divide-border rounded-lg border border-border text-sm">
            {([
              ['stable', 'Stable (latest release tag)', status?.remote?.latest_tag || 'unknown until checked', 'The newest published release. Recommended for most servers.'],
              ['main', 'Main (hotfixes)', 'main', 'Fixes merged since the last release. Newer and less tested.'],
              ['advanced', 'Advanced (pick a branch)', 'custom', 'Any branch, for testing a specific change. Pick it below.'],
            ] as const).map(([mode, label, caption, help]) => <label key={mode} className="flex cursor-pointer items-center gap-3 px-3 py-2.5">
              <TextInput
                type="radio"
                name="aava-update-target"
                checked={targetMode === mode}
                onChange={() => {
                  setTargetMode(mode);
                  if (mode === 'advanced' && initialized && !branches.length) loadBranches();
                }}
                className="rounded border-border"
              />
              <span className="min-w-0">
                <span className="flex items-center gap-1 font-medium">{label}<HelpTooltip content={help} ariaLabel={`${label} help`} /></span>
                <span className="block font-mono text-xs text-muted-foreground">{caption}</span>
              </span>
            </label>)}
          </div>

              {targetMode === 'advanced' && (
                <div>
                  <div className="flex items-center justify-between gap-2">
                    <div className="text-xs text-muted-foreground">Target branch</div>
                    <button
                      onClick={() => loadBranches({ force: true })}
                      disabled={!initialized}
                      className="text-xs px-2 py-1 rounded-md border border-border hover:bg-accent disabled:opacity-50"
                      title="Refresh branches"
                    >
                      Refresh branches
                    </button>
                  </div>
                  <Select
                    aria-label="Target branch"
                    value={selectedBranch}
                    onChange={(e) => setSelectedBranch(e.target.value)}
                    disabled={!initialized || !branches.length}
                    className="mt-1 border-border"
                  >
                    {[['Recommended release branches', (b: string) => b === 'main' || b.startsWith('release/')], ['Development and automation branches', (b: string) => b !== 'main' && !b.startsWith('release/')]].map(([label, matches]) => <optgroup key={label as string} label={label as string}>{(branches.length ? branches : [selectedBranch]).filter(matches as (b: string) => boolean).map(b => <option key={b} value={b}>{b}</option>)}</optgroup>)}
                  </Select>
                  {!branches.length && initialized && (
                    <div className="mt-1 text-xs text-muted-foreground">No branches returned.</div>
                  )}
                </div>
              )}

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            <label className="flex cursor-pointer items-center justify-between gap-3 rounded-lg border border-border px-3 py-2.5">
              <Toggle className="order-last" aria-label="Update UI too" checked={includeUI} onChange={(e) => setIncludeUI(e.target.checked)}/>
              <span className="min-w-0"><span className="flex items-center gap-1 text-sm font-medium">Update UI too<HelpTooltip content="Also rebuild and restart the Admin UI. This page reloads when it is back." ariaLabel="Update UI help" /></span><span className="block text-xs text-muted-foreground">Allow admin_ui rebuild/restart</span></span>
            </label>
            <label className="flex cursor-pointer items-center justify-between gap-3 rounded-lg border border-border px-3 py-2.5">
              <Toggle className="order-last" aria-label="Update agent CLI too" checked={updateCliHost} onChange={(e) => setUpdateCliHost(e.target.checked)}/>
              <span className="min-w-0"><span className="flex items-center gap-1 text-sm font-medium">Update agent CLI too<HelpTooltip content="Also update the agent command-line tool on the server. If it fails, the update still continues." ariaLabel="Update agent CLI help" /></span><span className="block text-xs text-muted-foreground">Best-effort</span></span>
            </label>
            {updateCliHost && (
              <div>
                <div className="mb-1 text-xs text-muted-foreground">Agent CLI install path (optional)</div>
                <TextInput
                  aria-label="Agent CLI install path"
                  value={cliInstallPath}
                  onChange={(e) => setCliInstallPath(e.target.value)}
                  className="border-border font-mono"
                />
                <div className="mt-1 text-xs text-muted-foreground">Leave blank for auto-detect + default install.</div>
              </div>
            )}
          </div>

          {planError && (
            <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm">
              <div className="flex items-center justify-between gap-3">
                <div className="font-medium text-destructive">Update preview failed</div>
                {planRecoveryCommands && !planOwnershipRefusal && (
                  <button
                    type="button"
                    onClick={copyPlanErrorRecovery}
                    className="shrink-0 rounded-md border border-border px-2 py-1 text-xs hover:bg-accent"
                  >
                    {planRecoveryCopied ? 'Copied' : 'Copy recovery commands'}
                  </button>
                )}
              </div>
              {ownershipRefusal(planError) ? <><UpdateOwnershipNotice key={planQuery?.ref} targetRef={planQuery?.ref}/><details><summary>Technical details</summary><pre className="whitespace-pre-wrap break-words">{planError}</pre></details></> :
                <pre className="mt-2 max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-background/80 p-3 font-mono text-xs text-foreground">{planError}</pre>}
              {planResourceRefusal && <a
                href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/BUILD_TROUBLESHOOTING.md#update-storage-capacity"
                target="_blank"
                rel="noreferrer"
                className="mt-2 inline-block text-xs text-primary hover:underline"
              >
                Review update resource requirements
              </a>}
              {!planResourceRefusal && <Source775Fallback targetRef={planQuery?.ref} />}
              {!planResourceRefusal && !planOwnershipRefusal && <a
                href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#source-775-cli-fallback"
                target="_blank"
                rel="noreferrer"
                className="mt-2 inline-block text-xs text-primary hover:underline"
              >
                Open the full upgrade recovery guide
              </a>}
            </div>
          )}
          {renderUpdaterImageStatus('plan')}

          {planUnavailable && <p role="status" className="text-sm text-muted-foreground">AVA 8.0 is not available yet.</p>}
          {plan && !planUnavailable && (
            <div className="space-y-2 text-sm">
              <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                <div className="p-3 border border-border rounded-lg">
                  <div className="text-xs text-muted-foreground">Will rebuild</div>
                  <div className="mt-1 font-mono text-xs">{plan.services_rebuild?.length ? plan.services_rebuild.join(', ') : 'none'}</div>
                </div>
                <div className="p-3 border border-border rounded-lg">
                  <div className="text-xs text-muted-foreground">Will restart</div>
                  <div className="mt-1 font-mono text-xs">{plan.services_restart?.length ? plan.services_restart.join(', ') : 'none'}</div>
                </div>
                <div className="p-3 border border-border rounded-lg">
                  <div className="text-xs text-muted-foreground">Skipped</div>
                  <div className="mt-1 font-mono text-xs">
                    {plan.skipped_services && Object.keys(plan.skipped_services).length
                      ? Object.entries(plan.skipped_services)
                          .map(([k, v]) => `${k}:${v}`)
                          .join(', ')
                      : 'none'}
                  </div>
                </div>
              </div>

              <div className="text-xs text-muted-foreground">
                Target: <span className="font-mono">{targetRef || 'unknown'}</span> • files changed: {plan.changed_file_count} • compose changed:{' '}
                {plan.compose_changed ? 'yes' : 'no'}
              </div>

              {plan.resource_preflight && <StorageCapacity value={plan.resource_preflight} label="Update storage capacity" />}
              {plan.warnings?.length ? (
                <div className="text-xs text-yellow-500">
                  {plan.warnings.map((w, i) => (
                    <pre key={i} className="whitespace-pre-wrap break-words font-mono">{w}</pre>
                  ))}
                </div>
              ) : null}

              {plan.dirty ? (
                <div className="rounded-md border border-yellow-500/40 bg-yellow-500/10 p-3 text-xs text-yellow-700 dark:text-yellow-300">
                  <div className="font-medium">Local code changes detected</div>
                  <div className="mt-1 text-muted-foreground">
                    Choose whether the updater should keep tracked local edits or replace them with the release code. Operator config is backed up before either path.
                  </div>
                  <div className="mt-3 space-y-2">
                    <label className="flex items-start gap-2">
                      <TextInput
                        type="radio"
                        name="aava-local-changes"
                        checked={localChangesPolicy === 'retain'}
                        onChange={() => setLocalChangesPolicy('retain')}
                        className="mt-0.5 rounded border-border"
                      />
                      <span>
                        <span className="font-medium">Retain local changes</span> <HelpTooltip content="Keep your edits to AVA's code and reapply them after the update." ariaLabel="Retain local changes help" />
                        <span className="block text-muted-foreground">Stash and reapply tracked edits after the update. This can still conflict if the release changed the same code.</span>
                      </span>
                    </label>
                    <label className="flex items-start gap-2">
                      <TextInput
                        type="radio"
                        name="aava-local-changes"
                        checked={localChangesPolicy === 'overwrite'}
                        onChange={() => setLocalChangesPolicy('overwrite')}
                        className="mt-0.5 rounded border-border"
                      />
                      <span>
                        <span className="font-medium">Overwrite local code changes</span> <HelpTooltip content="Replace your code edits with the release. Your configuration is restored from the backup." ariaLabel="Overwrite local changes help" />
                        <span className="block text-muted-foreground">Discard tracked source-code edits and restore operator config from the pre-update backup.</span>
                      </span>
                    </label>
                    <label className="flex items-start gap-2">
                      <TextInput
                        type="radio"
                        name="aava-local-changes"
                        checked={localChangesPolicy === 'abort'}
                        onChange={() => setLocalChangesPolicy('abort')}
                        className="mt-0.5 rounded border-border"
                      />
                      <span>
                        <span className="font-medium">Abort update</span> <HelpTooltip content="Stop before anything changes so the edits can be reviewed by hand." ariaLabel="Abort update help" />
                        <span className="block text-muted-foreground">Stop before changing the checkout so the local edits can be reviewed manually.</span>
                      </span>
                    </label>
                  </div>
                  {plan.local_files?.length ? (
                    <pre className="mt-3 max-h-[160px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-background/70 p-2 font-mono">
                      {plan.local_files.join('\n')}
                      {plan.local_files_truncated ? '\n...(truncated)' : ''}
                    </pre>
                  ) : null}
                </div>
              ) : null}

              {activeCallOverrideRequired ? (
                <div className="rounded-md border border-yellow-500/40 bg-yellow-500/10 p-3 text-xs text-yellow-700 dark:text-yellow-300">
                  <div className="font-medium">
                    {planHasActiveCalls ? `Active calls detected: ${plan.active_calls}` : 'Active-call status unavailable'}
                  </div>
                  {majorUpdate ? <p className="mt-1">Block new calls and wait for current calls to finish, then check again. Active-call protection cannot be overridden for the 8.0 upgrade.</p> : !planHasActiveCalls && (
                    <div className="mt-1 text-muted-foreground">
                      The updater could not verify whether calls are active. Explicitly allow the update to proceed.
                    </div>
                  )}
                  {!majorUpdate && <label className="mt-2 flex items-center gap-2">
                    <Toggle
                      role="checkbox"
                      checked={forceActiveCalls}
                      onChange={(e) => setForceActiveCalls(e.target.checked)}
                      className="rounded border-border"
                    />
                    Allow update to restart services while call status is active or unknown
                    <HelpTooltip content="Calls in progress may drop when services restart. Use only when you accept that." ariaLabel="Allow restart during calls help" />
                  </label>}
                </div>
              ) : null}

              {plan.changed_files?.length ? (
                <div className="border border-border rounded-lg bg-card/30 p-3">
                  <div className="text-xs text-muted-foreground mb-2">
                    Files to update ({plan.changed_files.length}
                    {plan.changed_files_truncated ? '+' : ''})
                  </div>
                  <pre className="text-xs font-mono whitespace-pre-wrap break-words max-h-[260px] overflow-auto">
                    {plan.changed_files.join('\n')}
                    {plan.changed_files_truncated ? '\n…(truncated)' : ''}
                  </pre>
                </div>
              ) : null}
            </div>
          )}

          {!plan && initialized && !planLoading && !planError && (
            <div className="text-sm text-muted-foreground">Select a target to see a preview.</div>
          )}
          {renderUpdaterImageStatus('run')}
          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-border pt-4">
            {!initialized && <span className="text-xs text-muted-foreground">Click “Check updates” first.</span>}
            <Button variant="secondary" size="sm" onClick={() => fetchPlan()} disabled={!planQuery || statusLoading || planLoading} aria-label="Refresh preview">{planLoading ? 'Refreshing…' : 'Refresh preview'}</Button>
            <Button size="sm" onClick={runUpdate}
              disabled={actionPending || statusLoading || preparation.saving || preparationRequired || running || unfinishedJob || !initialized || !plan || planLoading || localChangeChoiceRequired || (activeCallOverrideRequired && (majorUpdate || !forceActiveCalls))}
              title="Proceed">{unconfirmedJob ? 'Update status unconfirmed' : running ? 'Update running…' : 'Proceed'}</Button>
          </div>
          {submissionNotice}
          {liveJob}
        </div>
        </section>
      </div>}

      {pageTab === 'check' && showPreparation && <PrepareFor8View report={preparation.report} status={statusLoading ? 'loading' : preparation.status} message={preparation.message} saving={preparation.saving || actionPending} ownBackup={preparation.ownBackup} onOwnBackupChange={preparation.setOwnBackup} onCheck={() => { if (!preparationSelection) { void checkUpdates(); return; } void preparation.check(); void fetchPlan(); }} onFinish={() => { void preparation.save(); }} />}

      {pageTab === 'jobs' && <div className="space-y-6">
        {submissionNotice}
        {liveJob}
        <section aria-label="Recent runs" className="rounded-lg border bg-card p-5">
        <div className="mb-3 flex items-center justify-between gap-3">
          <h2 className="font-semibold">Jobs</h2>
          <div className="flex items-center gap-2">
            <span className="text-xs text-muted-foreground">Most recent first</span>
            <Button variant="secondary" size="sm" onClick={fetchHistory} disabled={historyLoading} aria-label="Refresh history" title="Refresh history">
              {historyLoading ? 'Refreshing…' : 'Refresh history'}
            </Button>
          </div>
        </div>

        {historyError && <div className="text-sm text-destructive mb-2">{historyError}</div>}
        {!initialized && !runs.length && !historyError && !releaseChecked && <div className="text-sm text-muted-foreground mb-2">Click “Check updates” to load history.</div>}

        {runs.length ? <ul aria-label="Update jobs" className="divide-y divide-border rounded-lg border border-border">
          {runs.map((h) => {
            const st = String(h.status || '').toLowerCase();
            const plan = h.plan || {};
            const rebuild = Array.isArray(plan.services_rebuild) ? plan.services_rebuild.join(', ') : '';
            const restart = Array.isArray(plan.services_restart) ? plan.services_restart.join(', ') : '';
            const files = plan.changed_file_count ?? '';
            const when = h.finished_at || h.started_at || '';
            const meta = [
              h.origin === 'cli' ? 'Host CLI' : 'Web updater',
              ...(when ? [`${formatDateHuman(when)} · ${relativeTime(when)}`] : []),
              ...(h.exit_code !== undefined && h.exit_code !== null ? [`exit ${h.exit_code}`] : []),
              ...(isCliReceipt(h) ? (h.to_sha ? [`Target ${h.to_sha.slice(0, 8)}`] : []) : [
                `UI ${h.include_ui ? 'yes' : 'no'}`, `Rebuild ${rebuild || '—'}`, `Restart ${restart || '—'}`, `Files ${files !== '' ? String(files) : '—'}`,
              ]),
            ].join(' · ');
            const tone = st === 'success' ? 'completed' : ['failed', 'validation_failed', 'stale', 'cancelled'].includes(st) ? 'failed' : 'neutral';
            return (
              <li key={h.job_id} className="flex flex-wrap items-center gap-3 px-3 py-3">
                <RefreshCw aria-hidden="true" className="h-4 w-4 flex-none text-muted-foreground" />
                <div className="min-w-0 flex-1">
                  <div className="text-sm font-medium"><span className="font-mono">{h.ref || '-'}</span>{` · ${h.job_id}`}</div>
                  <div className="text-xs text-muted-foreground tabular-nums">{meta}</div>
                </div>
                <StatusBadge tone={tone}>{st === 'success' ? 'Completed' : (st || 'unknown').replace(/_/g, ' ').replace(/^./, c => c.toUpperCase())}</StatusBadge>
                <div className="flex flex-wrap items-center gap-2">
                  {!isCliReceipt(h) && <Link to={`?tab=jobs&job=${encodeURIComponent(h.job_id)}`} className="text-sm text-brand-text hover:underline">Open log</Link>}
                  {isCliReceipt(h) && <span className="text-xs text-muted-foreground">CLI outcome as recorded. {h.private_backup ? 'Private backup recorded. ' : ''}No verified UI rollback point.</span>}
                  {canRetryBuild(h) && h.job_id !== jobId && <Button variant="secondary" size="sm" onClick={() => retryBuild(h)} disabled={actionPending || running || statusLoading}>Retry the build</Button>}
                  {!isCliReceipt(h) && (activeJobId(h) || st === 'stale') && h.job_id !== jobId ? (
                    <Button variant="secondary" size="sm"
                      onClick={() => {
                        if (actionLock.current || running) return;
                        setRunError(null);
                        followJob(h.job_id, true);
                      }}
                      disabled={actionPending || running}
                    >Follow job</Button>
                  ) : !isCliReceipt(h) && h.pre_update_branch && h.backup_dir_rel ? (<>
                    {canRollbackJob(h, st) ? <Button variant="secondary" size="sm" onClick={() => rollbackFromJob(h)} disabled={actionPending || running || statusLoading}>
                      Rollback using this job&apos;s backup
                    </Button> : <span className="text-xs text-muted-foreground">
                      {h.rollback_source?.reason || 'AVA cannot verify which version this backup belongs to. Keep it and contact support with the job ID shown above.'}
                    </span>}
                    <Button variant="secondary" size="sm" onClick={() => copyRecoveryCommands(h)}
                      title={canRollbackJob(h, st) ? "Copy guarded rollback commands" : "Copy source verification commands"}>
                      {copiedJobId === h.job_id ? 'Copied' : canRollbackJob(h, st) ? 'Copy guarded rollback commands' : 'Copy verification'}
                    </Button>
                  </>) : null}
                </div>
                {h.job_id === openJobId && <div className="basis-full space-y-2">
                  <div className="flex justify-end"><Link to="?tab=jobs" className="text-xs text-brand-text hover:underline">Hide log</Link></div>
                  {openRunDetails(h.job_id)}
                </div>}
              </li>
            );
          })}
        </ul> : <p className="px-3 py-6 text-center text-sm text-muted-foreground">{historyLoading ? 'Loading…' : 'No recent runs yet.'}</p>}
        </section>
      </div>}
    </div>
  );
};

export default UpdatesPage;
