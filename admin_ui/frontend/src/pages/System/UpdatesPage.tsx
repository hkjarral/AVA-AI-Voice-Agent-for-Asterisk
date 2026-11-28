import FailedBuildEvidence from './FailedBuildEvidence';
import { Select, TextInput, Toggle } from '@/components/ui';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpCircle, RefreshCw, Play, AlertTriangle, CheckCircle2, XCircle } from 'lucide-react';
import axios from 'axios';
import { apiErrorMessage, describeApiError } from '../../utils/apiErrors';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { Link, useSearchParams } from 'react-router-dom';
import { PageHeader } from '../../components/ui/PageHeader';
import HelpTooltip from '../../components/ui/HelpTooltip';
import { CardRow, type MetricCard } from '../../components/shell/CardRow';
import { TabStrip } from '../../components/shell/TabStrip';
import { formatDuration, relativeTime } from './systemFormat';
import { copyTextToClipboard, extractUpdateRecoveryCommands } from '../../utils/clipboard';
import { ownershipRefusal, OWNERSHIP_RECOVERY_TEMPLATE } from '../../utils/updateOwnershipRecovery';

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
  local: { branch?: string; head_sha: string; describe: string; deployed_tag?: string | null };
  remote?: { latest_tag: string; latest_tag_sha: string } | null;
  update_available?: UpdateAvailable;
  changelog_latest?: string | null;
  error?: string | null;
}

interface UpdatePlan {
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

interface UpdateHistoryResponse {
  jobs: any[];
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

const TERMINAL_UPDATE_STATUSES = new Set(['success', 'failed', 'validation_failed', 'cancelled']);
const isTerminalUpdateStatus = (st?: string) => TERMINAL_UPDATE_STATUSES.has((st || '').toLowerCase());
// Matches the backend's reservation/runner states; unknown history is not proof of a running job.
const activeJobId = (value: unknown): string | null => {
  if (!value || typeof value !== 'object') return null;
  const job = value as Record<string, unknown>;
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
const canRollbackJob = (job: any, st?: string) =>
  ROLLBACK_ELIGIBLE_STATUSES.has((st || String(job?.status || '')).toLowerCase()) &&
  Boolean(job?.pre_update_branch) &&
  Boolean(job?.backup_dir_rel) && job?.rollback_source?.available === true;

// B3 rollback point: the backup from the most recent successful update. The rollback endpoint verifies the source again.
interface RollbackPoint {
  available: boolean; job_id: string | null; restores_version: string | null; restores_ref: string | null;
  taken_at: string | null; covers: string[] | null; excludes_note: string | null;
}
interface UpdateImpact {
  target_version: string | null; target_source: string; target_ref: string; from_version: string | null; from_ref: string | null;
  from_commit: string | null; containers_restarting: string[]; calls_in_progress: number | null; calls_in_progress_known: boolean;
  rollback_point_taken_first: boolean; expected_downtime_seconds: number | null; preview_available: boolean;
}
const UPDATE_TABS = [{ id: 'check', label: 'Check & target' }, { id: 'jobs', label: 'Jobs' }] as const;
const RELEASES_URL = 'https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/releases/tag/';
const canRollbackToPoint = (job: any) => String(job?.status || '').toLowerCase() === 'success' &&
  Boolean(job?.pre_update_branch) && Boolean(job?.backup_dir_rel) && job?.rollback_source?.available === true;
const downtimeText = (seconds: number | null | undefined) => seconds ? `About ${formatDuration(seconds)} (estimate)` : 'About 2 min (estimate)';

const canRetryBuild = (source: any) => source?.status === 'failed' && source?.build_retry?.available === true &&
  source?.build_retry?.binding?.source_job_id === source?.job_id;

const OwnershipRecoveryNotice = () => {
  const [copied, setCopied] = useState(false);
  const copyTemplate = async () => {
    if (!await copyTextToClipboard(OWNERSHIP_RECOVERY_TEMPLATE)) {
      window.prompt('Copy recovery command template:', OWNERSHIP_RECOVERY_TEMPLATE);
      return;
    }
    setCopied(true);
  };
  return <section role="note" aria-label="Update file ownership recovery" className="space-y-2 text-sm">
    <h3 className="font-medium">Update file permissions need attention</h3>
    <p>Some update files belong to a different Linux account than this installation.</p>
    <ol className="list-decimal space-y-1 pl-5">
      <li>Keep new calls paused and confirm that the previous update has stopped.</li>
      <li>Follow the guide and run its recovery steps in an SSH terminal on the AVA server.</li>
      <li>Keep the recovery directory and check the result before trying another update.</li>
    </ol>
    <p>Replace both placeholders with the verified corrected 8.x release or RC tag and your confirmed installation path. This template stops until you replace them. Use the corrected published 8.x or RC tag specified by the guide. If none is available, stop and get upgrade help; do not use the v7.7.5 script or substitute main.</p>
    <details>
      <summary className="cursor-pointer">Recovery command template</summary>
      <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">{OWNERSHIP_RECOVERY_TEMPLATE}</pre>
    </details>
    <button type="button" onClick={copyTemplate} className="rounded-md border border-border px-3 py-2 hover:bg-accent">
      {copied ? 'Template copied' : 'Copy recovery command template'}
    </button>
    <a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/UPGRADE_8.md#update-file-ownership"
      target="_blank" rel="noreferrer" className="block text-primary underline">
      Follow the update ownership recovery steps
    </a>
  </section>;
};

const UpdatesPage = () => {
  const { confirm } = useConfirmDialog();
  const [copiedJobId, setCopiedJobId] = useState<string | null>(null);
  const [status, setStatus] = useState<UpdatesStatus | null>(null);
  const [statusLoading, setStatusLoading] = useState(false);
  const [statusError, setStatusError] = useState<string | null>(null);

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
  const [recoveryNotice, setRecoveryNotice] = useState<string | null>(null);
  const [localChangesPolicy, setLocalChangesPolicy] = useState<'retain' | 'overwrite' | 'abort' | ''>('');
  const [updaterImageStatus, setUpdaterImageStatus] = useState<UpdaterImageStatus | null>(null);

  const [history, setHistory] = useState<any[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [rollbackPoint, setRollbackPoint] = useState<RollbackPoint | null>(null);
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
    if (targetMode === 'stable') return status?.remote?.latest_tag || '';
    if (targetMode === 'main') return 'main';
    return selectedBranch;
  }, [targetMode, status, selectedBranch]);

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
  const planError = planFailure?.query === planQuery ? planFailure.message : null;
  const planLoading = Boolean(planQuery && !plan && !planError);
  const jobView = useMemo(() => ({ id: jobId }), [jobId]);
  const activeJobView = useRef<typeof jobView | null>(null);
  const currentJob = useRef<any>(null);
  currentJob.current = job;
  const historyRef = useRef(history);
  const targetModeRef = useRef(targetMode);
  const actionView = useMemo(() => ({ preview: planResult, planQuery, updateCliHost, cliInstallPath, forceActiveCalls }),
    [planResult, planQuery, updateCliHost, cliInstallPath, forceActiveCalls]);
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
      setSelectedBranch(current => list.includes(current) ? current :
        localBranch && list.includes(localBranch) ? localBranch :
          list.includes('main') ? 'main' : list[0] || 'main');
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
      if (request.isCurrent()) setHistory(response.data.jobs || []);
    } catch (error) {
      if (request.isCurrent()) {
        setHistoryError(apiErrorMessage(error, 'Failed to load update history'));
        setHistory([]);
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
    setCheckVersion(value => value + 1);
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
      setInitialized(true);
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

  const cancelInterruptedJob = async () => {
    const reviewed = currentJob.current;
    if (actionLock.current || !reviewed?.control_version || !jobId) return;
    const owner = jobView;
    const id = jobId;
    const version = reviewed.control_version;
    const stillOwned = () => mounted.current && activeJobView.current === owner &&
      currentJob.current?.job_id === id && currentJob.current?.control_version === version;
    actionLock.current = true;
    setActionPending(true);
    try {
      const accepted = await confirm({
        title: 'Cancel this interrupted update?',
        description: `Job: ${id}\n\nAVA will check that this job has stopped and nothing else is updating the server. A job marked Starting must have been quiet for 10 minutes. If the checks pass, AVA marks this job cancelled and keeps its backups. You can then review rollback separately.`,
        confirmText: 'Cancel this update and allow rollback', variant: 'destructive',
      });
      if (!accepted || !stillOwned()) return;
      setCancelError(null);
      cancelRead('job');
      const response = await axios.post(`/api/system/updates/jobs/${id}/cancel`, { expected_state: version });
      if (!mounted.current || activeJobView.current !== owner) return;
      if (response.data?.job?.job_id !== id || response.data?.job?.status !== 'cancelled') {
        throw new Error('Cancellation was not confirmed. Refresh this exact job before any further operation.');
      }
      setJob(response.data.job);
      setRunning(false);
      setRecoveryNotice('The interrupted job is cancelled. To roll back, select the earlier update that saved your backup and review its recovery point.');
      await fetchHistory();
    } catch (error) {
      if (mounted.current && activeJobView.current === owner) {
        setCancelError(apiErrorMessage(error, 'Unable to verify a stopped runner. Refresh this job; no cancellation was confirmed.'));
        void fetchHistory();
      }
    } finally {
      actionLock.current = false;
      if (mounted.current) setActionPending(false);
    }
  };

  const rollbackFromJob = async (sourceJob: any, eligible: (job: any) => boolean = canRollbackJob) => {
    if (actionLock.current || running || !eligible(sourceJob)) return;
    actionLock.current = true;
    setActionPending(true);
    const owner = jobView;
    const { job_id: fromJobId, pre_update_branch: preBranch, backup_dir_rel: backupRel, pre_update_sha: preSha } = sourceJob;
    const stillOwned = () => mounted.current && activeJobView.current === owner &&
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
      submitted = true;
      const response = await axios.post('/api/system/updates/rollback', { from_job_id: fromJobId, force_active_calls: force });
      followJob(response.data.job_id);
    } catch (error) {
      const recovered = submitted && isUncertainSubmission(error) && await reconcileSubmission();
      if (submitted) {
        if (mounted.current && (!recovered || describeApiError(error).status === 409)) {
          setSubmissionError(`Rollback from ${fromJobId} failed: ${apiErrorMessage(error, 'Failed to start rollback')}`);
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
    if (actionLock.current || running || !canRetryBuild(sourceJob)) return;
    const request = startRead('retry');
    if (!request) return;
    actionLock.current = true;
    setActionPending(true);
    setRunError(null);
    const binding = sourceJob.build_retry.binding;
    const snapshot = JSON.stringify(binding);
    const owner = actionView;
    const ownerJob = jobView;
    const stillOwned = () => {
      const current = [jobDataRef.current, ...historyRef.current].find(item => item?.job_id === binding.source_job_id);
      return request.isCurrent() && activeActionView.current === owner && activeJobView.current === ownerJob &&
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

  const runUpdate = async () => {
    if (actionLock.current || running || !plan || !planQuery || planLoading || localChangeChoiceRequired ||
        (activeCallOverrideRequired && !forceActiveCalls)) return;
    actionLock.current = true;
    setActionPending(true);
    const owner = actionView;
    const ownerJob = jobView;
    const stillOwned = () => mounted.current && activeActionView.current === owner && activeJobView.current === ownerJob;
    const payload = {
      include_ui: planQuery.includeUI, ref: planQuery.ref, checkout: planQuery.checkout,
      local_changes: localChangesPolicy || 'abort', update_cli_host: updateCliHost,
      cli_install_path: cliInstallPath.trim() || null, force_active_calls: forceActiveCalls,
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
          `Update UI: ${includeUI ? 'yes' : 'no'} · Update CLI: ${updateCliHost ? 'yes' : 'no'} · Files changed: ${plan.changed_file_count ?? 'unknown'}`,
          ...(plan.dirty ? [`Local changes: ${localChangeText}`] : []),
          ...(Object.keys(plan.skipped_services || {}).length ? [`Skipped services: ${skipped}`] : []),
          ...(forceActiveCalls ? ['Active-call override enabled.'] : []),
          ...(impact && !impact.preview_available ? ['Run Refresh preview again for the latest impact.'] : []),
          ...(!impact ? ['The impact summary could not be read; figures come from the preview.'] : []),
          calls ? 'Wait for the calls to finish, or start now.' : '',
        ].filter(Boolean).join('\n'),
        impact: { containers: containers.length ? containers : [`rebuild: ${rebuild}`, `restart: ${restart}`], callsInProgress: calls, downtime: downtimeText(impact?.expected_downtime_seconds) },
        confirmText: 'Start update', variant: 'default',
      });
      if (!accepted || !stillOwned()) return;
      setRecoveryNotice(null);
      setSubmissionError(null);
      setSubmissionOwnershipRefusal(false);
      submitted = true;
      const response = await axios.post('/api/system/updates/run', payload);
      followJob(response.data.job_id);
    } catch (error) {
      const ownershipResponse = isOwnershipRefusalResponse(error);
      const recovered = submitted && !ownershipResponse && isUncertainSubmission(error) && await reconcileSubmission();
      if (submitted) {
        if (mounted.current && (!recovered || describeApiError(error).status === 409)) {
          const message = apiErrorMessage(error, 'Failed to start update');
          setSubmissionError(ownershipResponse ? message : `Update to ${payload.ref} failed: ${message}`);
          setSubmissionOwnershipRefusal(ownershipResponse);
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
    if (!activeCallOverrideRequired && forceActiveCalls) setForceActiveCalls(false);
  }, [activeCallOverrideRequired, forceActiveCalls]);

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

  const cachedStatus = (() => { try { return JSON.parse(localStorage.getItem('aava_update_status') || 'null'); } catch { return null; } })();
  const runningVersion = status?.local?.deployed_tag || status?.local?.describe || cachedStatus?.local_version || null;
  const latestTag = status?.remote?.latest_tag || null;
  const lastJob = history[0] ?? job;
  const lastJobStatus = lastJob ? String(lastJob.status || 'unknown').toLowerCase().replace(/_/g, ' ') : null;
  const lastJobFailed = ['failed', 'validation failed'].includes(lastJobStatus || '');
  const lastSuccess = history.find(item => String(item.status || '').toLowerCase() === 'success');
  const pointJob = rollbackPoint?.job_id ? history.find(item => item.job_id === rollbackPoint.job_id) : undefined;
  const pointReady = Boolean(pointJob && canRollbackToPoint(pointJob));
  const runningLabel = `Running ${runningVersion || 'unknown version'}`;
  const availableFact = !status ? 'Not checked yet' : latestTag ? (status.update_available ? `${latestTag} available` : `Up to date (${latestTag})`) : 'No release found';
  const headerFacts = [availableFact, ...(lastJobStatus ? [`Last job ${lastJobStatus}`] : []), 'Web updates need Docker 23+'];
  const cards: MetricCard[] = [
    {
      id: 'running', label: 'Running', help: 'The version this server runs now.',
      subLabel: status ? [status.local?.branch, status.local?.head_sha?.slice(0, 7)].filter(Boolean).join(' · ') : undefined,
      figures: [{ value: runningVersion || '—', caption: 'Version', help: 'Release tag or Git description of the running code.' }],
      note: !status ? 'Check updates to read branch and commit.' : `Updated ${lastSuccess?.finished_at ? relativeTime(lastSuccess.finished_at) : 'unknown'}`,
    },
    {
      id: 'available', label: 'Available', help: 'The newest release found by the last check.',
      figures: [{ value: status ? latestTag || 'None' : 'Not checked', caption: status?.update_available ? 'Update available' : 'Latest release', help: 'Found on the release list when you last pressed Check updates.' }],
      note: latestTag ? <a href={RELEASES_URL + encodeURIComponent(latestTag)} target="_blank" rel="noopener noreferrer" className="text-brand-text hover:underline">Release notes</a> : undefined,
    },
    {
      id: 'last-job', label: 'Last job', help: 'Result of the most recent update or rollback job.',
      figures: [{ value: lastJobStatus ? lastJobStatus.charAt(0).toUpperCase() + lastJobStatus.slice(1) : 'None', caption: 'Status', help: 'Success, failed or still running.' }],
      note: lastJob ? <div className="space-y-0.5">
        <p>{`Exit code ${lastJob.exit_code ?? '—'} · ${relativeTime(lastJob.finished_at || lastJob.started_at)}`}</p>
        <p className="break-all font-mono">{lastJob.job_id}</p>
        <Link to="?tab=jobs" className="text-brand-text hover:underline">Open its log</Link>
      </div> : status ? 'No update jobs yet.' : 'Check updates to load jobs.',
    },
    {
      id: 'rollback', label: 'Rollback point', help: 'The backup taken before the last successful update. Rolling back restores configuration and containers, not call history.',
      figures: [{ value: rollbackPoint?.available ? rollbackPoint.restores_version || rollbackPoint.restores_ref || 'unknown' : 'None', caption: 'Restores', help: 'The version you return to if you roll back.' }],
      note: rollbackPoint?.available ? <div className="space-y-1">
        <p>{`Taken ${relativeTime(rollbackPoint.taken_at)} · covers ${(rollbackPoint.covers || []).join(' + ')}`}</p>
        <p className="break-all font-mono">{rollbackPoint.job_id}</p>
        <p>{rollbackPoint.excludes_note || 'Call history and recordings are not touched.'}</p>
        <span className="inline-flex items-center gap-1">
          <button type="button" onClick={() => pointJob && void rollbackFromJob(pointJob, canRollbackToPoint)} disabled={!pointReady || actionPending || running}
            title={pointReady ? undefined : status ? (pointJob?.rollback_source?.reason || 'This backup cannot be verified.') : 'Check updates first to verify this backup.'}
            className="rounded-md border px-2.5 py-1 text-xs font-medium hover:bg-accent disabled:opacity-50">Roll back →</button>
          <HelpTooltip content="Return to the version shown. AVA asks for confirmation first." ariaLabel="Roll back help" />
        </span>
      </div> : 'No successful update has saved a backup yet.',
    },
  ];

  return (
    <div className="space-y-6">
      <PageHeader
        title="Updates"
        description="Check for a new AVA release, preview what changes, then update or roll back."
        readiness={{ label: runningLabel, facts: headerFacts, help: 'The version this server runs, the newest release found, the last update job, and the Docker requirement.', ready: lastJobFailed ? false : undefined }}
        actions={<div className="flex flex-wrap gap-2">
          <button type="button" onClick={() => checkUpdates({ force: true })} disabled={statusLoading} title="Force refresh (ignore cached status)"
            className="inline-flex h-9 items-center gap-2 rounded-md border border-input bg-background px-3 text-sm font-medium hover:bg-accent disabled:opacity-50">
            <RefreshCw className="h-4 w-4" />Force refresh
          </button>
          <button type="button" onClick={() => checkUpdates()} disabled={statusLoading} title="Check updates"
            className="inline-flex h-9 items-center gap-2 rounded-md bg-primary px-3 text-sm font-medium text-primary-foreground hover:bg-primary/90 disabled:opacity-50">
            <RefreshCw className={`h-4 w-4 ${statusLoading ? 'animate-spin' : ''}`} />{statusLoading ? 'Checking…' : 'Check updates'}
          </button>
        </div>}
      />

      <CardRow cards={cards} />

      {job && <section aria-label="Current job" className="space-y-3 rounded-lg border bg-card p-5">
          {job && (
            <div className="flex items-center gap-2 text-sm">
              {String(job.status || '').toLowerCase() === 'success' ? (
                <CheckCircle2 className="w-4 h-4 text-primary" />
              ) : ['failed', 'validation_failed', 'stale', 'cancelled'].includes(String(job.status || '').toLowerCase()) ? (
                <XCircle className="w-4 h-4 text-destructive" />
              ) : (
                <RefreshCw className="w-4 h-4 animate-spin text-muted-foreground" />
              )}
              <div className="font-medium capitalize">{String(job.status || 'running').replace(/_/g, ' ')}</div>
              {job.exit_code !== undefined && job.exit_code !== null && <div className="text-muted-foreground">exit={job.exit_code}</div>}
            </div>
          )}

          {job && ['starting', 'running', 'stale'].includes(String(job.status || '').toLowerCase()) && (
            <div className="space-y-2 rounded-md border border-border p-3 text-sm">
              <p className="text-muted-foreground">If this job seems stuck, follow its latest output. For a job marked Starting, wait 10 minutes after its last activity. AVA checks Docker before it can mark the job cancelled.</p>
              {cancelError && <div role="alert" className="text-destructive">{cancelError}</div>}
              <a href="/help" className="inline-block text-primary underline">Help → Operations &amp; Production → Interrupted Updates</a>
              {job.control_version ? (
                <button type="button" onClick={cancelInterruptedJob} disabled={actionPending}
                  className="rounded-md border border-border px-3 py-2 text-left font-medium hover:bg-accent disabled:opacity-50">
                  Cancel this update and allow rollback
                </button>
              ) : <p className="text-muted-foreground">AVA cannot confirm that this job has stopped. Open Interrupted Updates and follow the numbered checks on the server.</p>}
            </div>
          )}

          {jobOwnershipRefusal && !planOwnershipRefusal && !submissionOwnershipRefusal && <div className="rounded-md border border-destructive/30 bg-destructive/10 p-3">
            <OwnershipRecoveryNotice />
          </div>}
          {job?.failure_reason && !jobOwnershipRefusal && (
            <FailedBuildEvidence reason={job.failure_reason} stage={job.failed_stage} evidence={job.build_failure} runtimeEvidence={job.runtime_failure} retryReason={job.build_retry?.reason}
              onReviewUpdate={() => checkUpdates()}
              onRetry={canRetryBuild(job) ? () => retryBuild(job) : undefined} retryDisabled={actionPending || running}/>
          )}

          <div className="border border-border rounded-lg bg-card/30 p-3">
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="text-xs text-muted-foreground">Live output (tail)</div>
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
              {logTail ||
                (job && isTerminalUpdateStatus(String(job.status || '').toLowerCase())
                  ? 'No log available for this job.'
                  : 'No output yet.')}
            </pre>
          </div>
        </section>}

      {(submissionError || runError || recoveryNotice) && <div className="space-y-2">
          {submissionError && <div role="alert" className="text-sm text-destructive">
            {submissionOwnershipRefusal ? <div className="space-y-2">
              {!planOwnershipRefusal && <OwnershipRecoveryNotice />}
              <details>
                <summary className="cursor-pointer text-xs">Technical details</summary>
                <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-words text-xs">{submissionError}</pre>
              </details>
            </div> : submissionError}
          </div>}
          {runError && <div className="text-sm text-destructive">{runError}</div>}
          {recoveryNotice && <div role="status" className="text-sm text-muted-foreground">{recoveryNotice}</div>}
      </div>}

      <TabStrip tabs={UPDATE_TABS} label="Updates sections" />

      {pageTab === 'check' && <div className="space-y-6">
        {(statusError || branchesError || status?.error || status?.changelog_latest || updaterImageVisible) && <section aria-label="Update status" className="space-y-2 rounded-lg border bg-card p-5">
          {statusError && <div className="text-sm text-destructive">{statusError}</div>}
          {branchesError && <div className="text-sm text-muted-foreground">{branchesError}</div>}
          {status && status.error && <div className="text-sm text-muted-foreground">{status.error}</div>}
          {renderUpdaterImageStatus('status')}
          {status?.changelog_latest ? (
            <details className="text-sm">
              <summary className="cursor-pointer text-muted-foreground">Latest release notes</summary>
              <pre className="mt-2 max-h-[260px] overflow-auto whitespace-pre-wrap break-words font-mono text-xs">{status.changelog_latest}</pre>
            </details>
          ) : null}
        </section>}

        <section aria-label="Target and preview" className="rounded-lg border bg-card p-5">
          <div className="mb-3 flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              {previewIcon}
              <h2 className="font-semibold">Target and preview</h2>
              <span className="text-sm text-muted-foreground">· {previewLabel}</span>
            </div>
            <button
              onClick={() => fetchPlan()}
              disabled={!initialized || planLoading}
              className="inline-flex items-center gap-2 rounded-md border border-border px-3 py-1.5 text-sm hover:bg-accent disabled:opacity-50"
              aria-label="Refresh preview"
              title="Refresh preview"
            >
              <RefreshCw className={`h-4 w-4 ${planLoading ? 'animate-spin' : ''}`} />Refresh preview
            </button>
          </div>
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">
            Web updates and rollback require Docker 23 or later. See the{' '}
            <a className="underline" href="https://docs.docker.com/engine/install/" target="_blank" rel="noopener noreferrer">Docker installation guide</a>.
            {' '}On older Docker, use the guarded host CLI only if its preflight checks pass.
          </p>
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <div className="text-xs text-muted-foreground mb-2">Update target</div>
              <div className="space-y-2 text-sm">
                <label className="flex items-center gap-2">
                  <TextInput
                    type="radio"
                    name="aava-update-target"
                    checked={targetMode === 'stable'}
                    onChange={() => setTargetMode('stable')}
                    className="rounded border-border"
                  />
                  Stable (latest release tag)
                  <HelpTooltip content="The newest published release. Recommended for most servers." ariaLabel="Stable target help" />
                  <span className="ml-auto font-mono text-xs text-muted-foreground">{status?.remote?.latest_tag || 'unknown'}</span>
                </label>
                <label className="flex items-center gap-2">
                  <TextInput
                    type="radio"
                    name="aava-update-target"
                    checked={targetMode === 'main'}
                    onChange={() => setTargetMode('main')}
                    className="rounded border-border"
                  />
                  Main (hotfixes)
                  <HelpTooltip content="Fixes merged since the last release. Newer and less tested." ariaLabel="Main target help" />
                  <span className="ml-auto font-mono text-xs text-muted-foreground">main</span>
                </label>
                <label className="flex items-center gap-2">
                  <TextInput
                    type="radio"
                    name="aava-update-target"
                    checked={targetMode === 'advanced'}
                    onChange={() => {
                      setTargetMode('advanced');
                      if (initialized && !branches.length) loadBranches();
                    }}
                    className="rounded border-border"
                  />
                  Advanced (pick a branch)
                  <HelpTooltip content="Any branch, for testing a specific change. Pick it below." ariaLabel="Advanced target help" />
                  <span className="ml-auto text-xs text-muted-foreground">custom</span>
                </label>
              </div>

              {targetMode === 'advanced' && (
                <div className="mt-2">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-1 text-xs text-muted-foreground">Target branch<HelpTooltip content="The Git branch to update to." ariaLabel="Target branch help" /></div>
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
                    {(branches.length ? branches : [selectedBranch]).map((b) => (
                      <option key={b} value={b}>
                        {b}
                      </option>
                    ))}
                  </Select>
                  {!branches.length && initialized && (
                    <div className="mt-1 text-xs text-muted-foreground">No branches returned.</div>
                  )}
                </div>
              )}
            </div>
            <div className="flex flex-col justify-end gap-2">
              <label className="flex items-center gap-2 text-sm">
                <Toggle
                  role="checkbox"
                  checked={includeUI}
                  onChange={(e) => setIncludeUI(e.target.checked)}
                  className="rounded border-border"
                />
                Update UI too (allow admin_ui rebuild/restart)
                <HelpTooltip content="Also rebuild and restart the Admin UI. This page reloads when it is back." ariaLabel="Update UI help" />
              </label>
              <label className="flex items-center gap-2 text-sm">
                <Toggle
                  role="checkbox"
                  checked={updateCliHost}
                  onChange={(e) => setUpdateCliHost(e.target.checked)}
                  className="rounded border-border"
                />
                Update agent CLI too (best-effort)
                <HelpTooltip content="Also update the agent command-line tool on the server. If it fails, the update still continues." ariaLabel="Update agent CLI help" />
              </label>
            </div>
          </div>

          {updateCliHost && (
            <div>
              <div className="mb-1 flex items-center gap-1 text-xs text-muted-foreground">Agent CLI install path (optional)<HelpTooltip content="Where the agent tool is installed. Leave blank to find it automatically." ariaLabel="Agent CLI install path help" /></div>
              <TextInput
                aria-label="Agent CLI install path"
                value={cliInstallPath}
                onChange={(e) => setCliInstallPath(e.target.value)}
                placeholder="auto (detect existing or install to /usr/local/bin/agent)"
                className="border-border font-mono"
              />
              <div className="mt-1 text-xs text-muted-foreground">Leave blank for auto-detect + default install.</div>
            </div>
          )}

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
              {planOwnershipRefusal ? <div className="mt-2 space-y-2">
                <OwnershipRecoveryNotice />
                <details>
                  <summary className="cursor-pointer text-xs text-muted-foreground">Technical details</summary>
                  <pre className="mt-2 max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-background/80 p-3 font-mono text-xs text-foreground">{planError}</pre>
                </details>
              </div> : <>
                <pre className="mt-2 max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-background/80 p-3 font-mono text-xs text-foreground">
                  {planError}
                </pre>
                <a
                href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/main/docs/INSTALLATION.md#update-planner-recovery-including-issue-518"
                target="_blank"
                rel="noreferrer"
                className="mt-2 inline-block text-xs text-primary hover:underline"
              >
                Open the full upgrade recovery guide
                </a>
              </>}
            </div>
          )}
          {renderUpdaterImageStatus('plan')}

          {plan && (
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

              {plan.warnings?.length ? (
                <div className="text-xs text-yellow-500">
                  {plan.warnings.map((w, i) => (
                    <div key={i}>{w}</div>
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
                  {!planHasActiveCalls && (
                    <div className="mt-1 text-muted-foreground">
                      The updater could not verify whether calls are active. Explicitly allow the update to proceed.
                    </div>
                  )}
                  <label className="mt-2 flex items-center gap-2">
                    <Toggle
                      role="checkbox"
                      checked={forceActiveCalls}
                      onChange={(e) => setForceActiveCalls(e.target.checked)}
                      className="rounded border-border"
                    />
                    Allow update to restart services while call status is active or unknown
                    <HelpTooltip content="Calls in progress may drop when services restart. Use only when you accept that." ariaLabel="Allow restart during calls help" />
                  </label>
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
          {!initialized && <div className="text-sm text-muted-foreground">Click “Check updates” first.</div>}
        </div>
        </section>

        <section aria-label="Proceed" className="space-y-3 rounded-lg border bg-card p-5">
          {renderUpdaterImageStatus('run')}
          <div className="flex items-center gap-2">
            <button
              onClick={runUpdate}
              disabled={actionPending || running || !initialized || !plan || planLoading || localChangeChoiceRequired || (activeCallOverrideRequired && !forceActiveCalls)}
              className="inline-flex items-center gap-2 px-3 py-2 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
              title="Proceed"
            >
              <Play className="w-4 h-4" />
              {running ? 'Update running…' : 'Proceed'}
            </button>
            {job && (
              <div className="text-sm text-muted-foreground">
                Job: <span className="font-mono text-xs">{job.job_id || jobId}</span>
              </div>
            )}
          </div>
        </section>
      </div>}

      {pageTab === 'jobs' && <div className="space-y-6">
        <section aria-label="Recent runs" className="rounded-lg border bg-card p-5">
        <div className="flex items-center justify-between gap-3 mb-3">
          <div className="flex items-center gap-2">
            <ArrowUpCircle className="w-5 h-5" />
            <h2 className="font-semibold">Recent Runs</h2>
          </div>
          <button
            onClick={fetchHistory}
            disabled={historyLoading}
            className="p-1.5 hover:bg-accent rounded-lg transition-colors disabled:opacity-50"
            aria-label="Refresh history"
            title="Refresh history"
          >
            <RefreshCw className={`w-4 h-4 ${historyLoading ? 'animate-spin' : ''}`} />
          </button>
        </div>

        {historyError && <div className="text-sm text-destructive mb-2">{historyError}</div>}
        {!initialized && <div className="text-sm text-muted-foreground mb-2">Click “Check updates” to load history.</div>}

        <div className="overflow-auto border border-border rounded-lg">
          <table className="min-w-[780px] w-full text-sm">
            <thead className="bg-muted/30">
              <tr className="text-left">
                <th className="px-3 py-2 text-xs text-muted-foreground">When</th>
                <th className="px-3 py-2 text-xs text-muted-foreground">Branch</th>
                <th className="px-3 py-2 text-xs text-muted-foreground">Result</th>
                <th className="px-3 py-2 text-xs text-muted-foreground">UI</th>
                <th className="px-3 py-2 text-xs text-muted-foreground">Rebuild</th>
                <th className="px-3 py-2 text-xs text-muted-foreground">Restart</th>
                <th className="px-3 py-2 text-xs text-muted-foreground">Files</th>
                <th className="px-3 py-2 text-xs text-muted-foreground">Recovery</th>
              </tr>
            </thead>
            <tbody>
              {history.length ? (
                history.map((h) => {
                  const st = String(h.status || '').toLowerCase();
                  const plan = h.plan || {};
                  const rebuild = Array.isArray(plan.services_rebuild) ? plan.services_rebuild.join(', ') : '';
                  const restart = Array.isArray(plan.services_restart) ? plan.services_restart.join(', ') : '';
                  const files = plan.changed_file_count ?? '';
                  const when = h.finished_at || h.started_at || '';
                  return (
                    <tr key={h.job_id} className="border-t border-border">
                      <td className="px-3 py-2 font-mono text-xs whitespace-nowrap">{when || '-'}</td>
                      <td className="px-3 py-2 font-mono text-xs">{h.ref || '-'}</td>
                      <td className="px-3 py-2">
                        {st === 'success' ? (
                          <span className="inline-flex items-center gap-1 text-primary">
                            <CheckCircle2 className="w-4 h-4" /> success
                          </span>
                        ) : ['failed', 'validation_failed', 'stale', 'cancelled'].includes(st) ? (
                          <span className="inline-flex items-center gap-1 text-destructive">
                            <XCircle className="w-4 h-4" /> {st.replace(/_/g, ' ')}
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1 text-muted-foreground">
                            <RefreshCw className="w-4 h-4 animate-spin" /> {st || 'unknown'}
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-2 text-xs">{h.include_ui ? 'yes' : 'no'}</td>
                      <td className="px-3 py-2 font-mono text-xs">{rebuild || '-'}</td>
                      <td className="px-3 py-2 font-mono text-xs">{restart || '-'}</td>
                      <td className="px-3 py-2 font-mono text-xs">{files !== '' ? String(files) : '-'}</td>
                      <td className="px-3 py-2">
                        {canRetryBuild(h) && h.job_id !== jobId && <button type="button" onClick={() => retryBuild(h)} disabled={actionPending || running}
                          className="rounded-md border border-border px-2 py-1 text-xs hover:bg-accent disabled:opacity-50">Retry the build</button>}
                        {(activeJobId(h) || st === 'stale') && h.job_id !== jobId ? (
                          <button
                            onClick={() => {
                              if (actionLock.current || running) return;
                              setRunError(null);
                              followJob(h.job_id, true);
                            }}
                            disabled={actionPending || running}
                            className="px-2 py-1 text-xs rounded-md border border-border hover:bg-accent disabled:opacity-50"
                          >Follow job</button>
                        ) : h.pre_update_branch && h.backup_dir_rel ? (
                          <div className="flex flex-wrap items-center gap-2">
                            {canRollbackJob(h, st) ? <button
                              onClick={() => rollbackFromJob(h)}
                              disabled={actionPending || running}
                              className="px-2 py-1 text-xs rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors"
                              title="Rollback using this job's backup"
                            >
                              Rollback
                            </button> : <span className="text-xs text-muted-foreground">
                              {h.rollback_source?.reason || 'AVA cannot verify which version this backup belongs to. Keep it and contact support with the job ID shown above.'}
                            </span>}
                            <button
                              onClick={() => copyRecoveryCommands(h)}
                              className="px-2 py-1 text-xs rounded-md border border-border hover:bg-accent transition-colors"
                              title={canRollbackJob(h, st) ? "Copy guarded rollback commands" : "Copy source verification commands"}
                            >
                              {copiedJobId === h.job_id ? 'Copied' : canRollbackJob(h, st) ? 'Copy' : 'Copy verification'}
                            </button>
                          </div>
                        ) : (
                          <span className="text-xs text-muted-foreground">—</span>
                        )}
                      </td>
                    </tr>
                  );
                })
              ) : (
                <tr>
                  <td colSpan={8} className="px-3 py-6 text-center text-sm text-muted-foreground">
                    {historyLoading ? 'Loading…' : 'No recent runs yet.'}
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
        </section>
      </div>}
    </div>
  );
};

export default UpdatesPage;
