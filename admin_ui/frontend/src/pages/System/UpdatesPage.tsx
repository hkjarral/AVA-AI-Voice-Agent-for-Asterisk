import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { ArrowUpCircle, RefreshCw, Play, AlertTriangle, CheckCircle2, XCircle } from 'lucide-react';
import axios from 'axios';
import { PrepareFor8View } from '../../components/upgradePrep/PrepareFor8View';
import { usePreparation } from '../../components/upgradePrep/usePreparation';
import { backupWarning } from '../../components/upgradePrep/presentation';
import { apiErrorMessage, describeApiError } from '../../utils/apiErrors';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { ConfigSection } from '../../components/ui/ConfigSection';
import { ConfigCard } from '../../components/ui/ConfigCard';
import { copyTextToClipboard, extractUpdateRecoveryCommands } from '../../utils/clipboard';
import {ownershipRefusal} from '../../utils/updateOwnershipRecovery';
import {UpdateOwnershipNotice} from '../../components/ui/UpdateOwnershipNotice';

type UpdateAvailable = boolean | null;
interface PlanQuery {
  ref: string;
  includeUI: boolean;
  checkout: boolean;
  localChanges: string;
  checkVersion: number;
}
type ReadKey = 'status' | 'branches' | 'history' | 'image' | 'plan' | 'job' | 'log' | 'recovery';

interface UpdatesStatus {
  local: { branch?: string; head_sha: string; describe: string; deployed_tag?: string | null };
  remote?: { latest_tag: string; latest_tag_sha: string } | null;
  update_available?: UpdateAvailable;
  changelog_latest?: string | null;
  error?: string | null;
}

interface UpdatePlan {
  resource_preflight?: {
    capacity?: {
      components: {name: string; bytes: number}[];
      build_required_bytes: number;
      backup_required_bytes: number;
      filesystems: {kind: 'docker' | 'project' | 'containerd'; mount_point: string; available_bytes: number; required_bytes: number; backup_bytes: number}[];
      external_verified: boolean;
      allowance_scope?: string;
    };
    warnings: string[];
  };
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

const capacityBytes = (bytes: number) => `${(bytes / (1024 ** 3)).toFixed(1)} GiB`;
const TERMINAL_UPDATE_STATUSES = new Set(['success', 'failed', 'validation_failed', 'stale', 'cancelled']);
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
const isOwnershipRefusalResponse = (error: unknown) => {
  const info = describeApiError(error);
  return info.kind === 'http' && ownershipRefusal(info.detail);
};
const InterruptedUpdateGuidance = ({unreadable=false}:{unreadable?:boolean}) => unreadable ? <p>
  AVA cannot automatically mark this record as stopped. Keep its JSON, logs, locks and backups unchanged. On the original server, follow the metadata-only checks with the same Docker user and context.{' '}
  <a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#unreadable-update-record"
    target="_blank" rel="noreferrer" className="text-primary underline">Check the unreadable record on the server</a>.
</p> : <p>
  Do not repeat this update while its state is unconfirmed. Check Docker access and follow the same job in Recent Runs. If it stays unconfirmed,{' '}
  <a href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#follow-an-interrupted-update"
    target="_blank" rel="noreferrer" className="text-primary underline">Follow interrupted update recovery</a>.
</p>;
const Source775Fallback = ({targetRef}: {targetRef?: string}) => targetRef === 'release/7.7' || /^v7\.7\.6(?:-rc[.-]?[0-9]+)?$/.test(targetRef || '') ? <aside className="mt-3 space-y-2 text-sm">
  <p>Source 7.7.5 CLI fallback: if the installed 7.7.5 Web page cannot discover the target, use the installed 7.7.5 <code className="rounded bg-muted px-1 font-mono">agent</code> CLI as the confirmed checkout owner. First follow the guide to verify ownership, preserve local changes and add the exact maintenance fetch mapping.</p>
  <pre className="overflow-auto whitespace-pre-wrap rounded bg-muted p-3 font-mono text-xs">agent update --ref release/7.7 --checkout --include-ui=true --rebuild=auto --self-update=false</pre>
  <a className="text-primary underline" href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#source-775-cli-fallback">Source 7.7.5 CLI fallback prerequisites and exact steps</a>
</aside> : null;
const ROLLBACK_ELIGIBLE_STATUSES = new Set(['failed', 'validation_failed', 'stale', 'cancelled']);
const canRollbackJob = (job: any, st?: string) =>
  ROLLBACK_ELIGIBLE_STATUSES.has((st || String(job?.status || '')).toLowerCase()) &&
  Boolean(job?.pre_update_branch) &&
  Boolean(job?.backup_dir_rel);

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
  const [logTail, setLogTail] = useState<string>('');
  const [fullLogLoading, setFullLogLoading] = useState(false);
  const [running, setRunning] = useState(Boolean(jobId));
  const [actionPending, setActionPending] = useState(false);
  const [runError, setRunError] = useState<string | null>(null);
  const [submissionError, setSubmissionError] = useState<string | null>(null);
  const [submissionOwnershipRefusal,setSubmissionOwnershipRefusal] = useState(false);
  const [submissionRecoveryRef,setSubmissionRecoveryRef] = useState<string | undefined>();
  const [submissionUnconfirmed,setSubmissionUnconfirmed] = useState(false);
  const [cancelError,setCancelError] = useState<string | null>(null);
  const [recoveryNotice, setRecoveryNotice] = useState<string | null>(null);
  const [localChangesPolicy, setLocalChangesPolicy] = useState<'retain' | 'overwrite' | 'abort' | ''>('');
  const [updaterImageStatus, setUpdaterImageStatus] = useState<UpdaterImageStatus | null>(null);

  const [history, setHistory] = useState<any[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);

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
  const majorUpdate = Number((plan?.target_version || targetRef).replace(/^v/, '').split('.')[0]) >= 8;
  const planUnavailable = plan?.planning_status === 'unavailable';
  const preparationRequired = planUnavailable || majorUpdate && (preparation.status !== 'available' || !preparation.report?.can_record);
  const planError = planFailure?.query === planQuery ? planFailure.message : null;
  const planLoading = Boolean(planQuery && !plan && !planError);
  const jobView = useMemo(() => ({ id: jobId }), [jobId]);
  const activeJobView = useRef<typeof jobView | null>(null);
  const jobOwnershipRefusal = Boolean(job) && ['failed','validation_failed'].includes(String(job.status).toLowerCase()) &&
    !job.build_failure && !job.runtime_failure &&
    (ownershipRefusal(job.failure_reason)||ownershipRefusal(logTail.trim().split(/\r?\n/).pop()));
  const unfinishedJob = Boolean(job) && !['success','failed','validation_failed','cancelled'].includes(String(job.recorded_status ?? job.status).toLowerCase());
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
    const text = [
      '# Roll back to pre-update code + restore operator config',
      '# NOTE: this restores code + config only. It does NOT restore agents.db or call_history.db.',
      '# Restore DB snapshots manually only when you are sure newer call/agent data can be discarded.',
      `REPO=${shQuote(repoRoot)}`,
      'cd "$REPO"',
      'git config --global --add safe.directory "$REPO"',
      '',
      `git checkout ${shQuote(preBranch)}`,
      '',
      `cp -- ${shQuote(`${backupRel}/.env`)} .env`,
      `cp -- ${shQuote(`${backupRel}/config/ai-agent.yaml`)} config/ai-agent.yaml`,
      `cp -- ${shQuote(`${backupRel}/config/ai-agent.local.yaml`)} config/ai-agent.local.yaml 2>/dev/null || true`,
      `cp -- ${shQuote(`${backupRel}/config/users.json`)} config/users.json`,
      `rm -rf config/contexts && cp -r -- ${shQuote(`${backupRel}/config/contexts`)} config/contexts`,
      '',
      `docker compose up -d --build ${composeTargets}`,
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
      if (!accepted||!stillOwned()) return;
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

  const rollbackFromJob = async (sourceJob: any) => {
    if (actionLock.current || running || unfinishedJob || !canRollbackJob(sourceJob)) return;
    actionLock.current = true;
    setActionPending(true);
    const owner = jobView;
    const { job_id: fromJobId, pre_update_branch: preBranch, backup_dir_rel: backupRel } = sourceJob;
    const stillOwned = () => mounted.current && activeJobView.current === owner &&
      historyRef.current.some(item => item.job_id === fromJobId && canRollbackJob(item) &&
        item.pre_update_branch === preBranch && item.backup_dir_rel === backupRel);
    let submitted = false;
    try {
      const accepted = await confirm({
        title: 'Start Rollback?',
        description: `Source job: ${fromJobId}\nPre-update branch: ${preBranch}\nBackup: ${backupRel}\n\nThis will checkout the pre-update branch and restore operator config from the backup. Services may rebuild/restart.\n\nNote: this restores code + config only — it does NOT touch agents.db. To revert the YAML->agents.db migration too, see docs/OPERATOR_MIGRATION.md (Rollback).`,
        confirmText: 'Start Rollback', variant: 'destructive',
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
      const accepted = await confirm({
        title: 'Proceed with Update?',
        description: `Target: ${planQuery.ref}\nMode: ${targetMode === 'stable' ? 'stable release' : targetMode === 'main' ? 'main hotfixes' : 'advanced branch'}\nUpdate UI: ${includeUI ? 'yes' : 'no'}\nUpdate CLI: ${updateCliHost ? 'yes' : 'no'}\nLocal changes: ${localChangeText}\nWill rebuild: ${rebuild}\nWill restart: ${restart}\nSkipped services: ${skipped}\nFiles changed: ${plan.changed_file_count ?? 'unknown'}\nActive calls: ${typeof plan.active_calls === 'number' ? plan.active_calls : 'unknown'}${!majorUpdate && forceActiveCalls ? ' (override enabled)' : ''}${majorUpdate && preparation.report?.backup?.state !== 'verified' ? `\n\n${backupWarning}` : ''}\n\nServices may restart during update.`,
        confirmText: 'Start Update', variant: 'default',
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

  return (
    <ConfigSection
      title="Updates"
      description="Mimics a GitHub-style update flow: check updates, pick a branch, preview file/container impact, then proceed."
    >
      <ConfigCard>
        <div className="flex items-center justify-between gap-3 mb-3">
          <div className="flex items-center gap-2">
            <ArrowUpCircle className="w-5 h-5" />
            <div className="text-base font-semibold">Check Updates</div>
          </div>
          <div className="flex items-center gap-2">
            <button
              onClick={() => checkUpdates()}
              disabled={statusLoading}
              className="inline-flex items-center gap-2 px-3 py-2 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
              title="Check updates"
            >
              <RefreshCw className={`w-4 h-4 ${statusLoading ? 'animate-spin' : ''}`} />
              {statusLoading ? 'Checking…' : 'Check updates'}
            </button>
            <button
              onClick={() => checkUpdates({ force: true })}
              disabled={statusLoading}
              className="inline-flex items-center gap-2 px-3 py-2 rounded-md border border-border hover:bg-accent disabled:opacity-50"
              title="Force refresh (ignore cached status)"
            >
              <RefreshCw className="w-4 h-4" />
              Force refresh
            </button>
          </div>
        </div>

        <div className="space-y-2">
          {statusError && <div className="text-sm text-destructive">{statusError}</div>}
          {branchesError && <div className="text-sm text-muted-foreground"><code className="whitespace-pre-wrap font-mono text-xs">{branchesError}</code></div>}
          {status && status.error && <div className="text-sm text-muted-foreground"><code className="whitespace-pre-wrap font-mono text-xs">{status.error}</code></div>}
          {renderUpdaterImageStatus('status')}

          <div className="flex items-center gap-2">
            {previewIcon}
            <div className="text-sm font-medium">{previewLabel}</div>
          </div>

          {status ? (
            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
              <div>
                <div className="text-xs text-muted-foreground">Local (branch)</div>
                <div className="font-mono text-xs break-all">{status.local?.branch || 'Unknown'}</div>
                <div className="mt-1 text-xs text-muted-foreground">Deployed tag</div>
                <div className="font-mono text-xs break-all">{status.local?.deployed_tag || 'Unknown'}</div>
              </div>
              <div>
                <div className="text-xs text-muted-foreground">Remote (latest v*)</div>
                <div className="font-mono text-xs break-all">{status.remote?.latest_tag || 'Unknown'}</div>
              </div>
            </div>
          ) : (
            <div className="text-sm text-muted-foreground">Click “Check updates” to load status and release info.</div>
          )}

          {status?.changelog_latest ? (
            <div className="border border-border rounded-lg bg-card/30 p-3">
              <div className="text-xs text-muted-foreground mb-2">Latest release notes</div>
              <pre className="text-xs font-mono whitespace-pre-wrap break-words max-h-[260px] overflow-auto">{status.changelog_latest}</pre>
            </div>
          ) : null}
        </div>
      </ConfigCard>

      <ConfigCard>
        <div className="flex items-center justify-between gap-3 mb-3">
          <div className="flex items-center gap-2">
            <RefreshCw className="w-5 h-5" />
            <div className="text-base font-semibold">Select Target + Preview</div>
          </div>
          <button
            onClick={() => fetchPlan()}
            disabled={!initialized || planLoading}
            className="p-1.5 hover:bg-accent rounded-lg transition-colors disabled:opacity-50"
            aria-label="Refresh preview"
            title="Refresh preview"
          >
            <RefreshCw className={`w-4 h-4 ${planLoading ? 'animate-spin' : ''}`} />
          </button>
        </div>

        <div className="space-y-3">
          <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
            <div>
              <div className="text-xs text-muted-foreground mb-2">Update target</div>
              <div className="space-y-2 text-sm">
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name="aava-update-target"
                    checked={targetMode === 'stable'}
                    onChange={() => setTargetMode('stable')}
                    className="rounded border-border"
                  />
                  Stable (latest release tag)
                  <span className="ml-auto font-mono text-xs text-muted-foreground">{status?.remote?.latest_tag || 'unknown'}</span>
                </label>
                <label className="flex items-center gap-2">
                  <input
                    type="radio"
                    name="aava-update-target"
                    checked={targetMode === 'main'}
                    onChange={() => setTargetMode('main')}
                    className="rounded border-border"
                  />
                  Main (hotfixes)
                  <span className="ml-auto font-mono text-xs text-muted-foreground">main</span>
                </label>
                <label className="flex items-center gap-2">
                  <input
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
                  <span className="ml-auto text-xs text-muted-foreground">custom</span>
                </label>
              </div>

              {targetMode === 'advanced' && (
                <div className="mt-2">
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
                  <select
                    aria-label="Target branch"
                    value={selectedBranch}
                    onChange={(e) => setSelectedBranch(e.target.value)}
                    disabled={!initialized || !branches.length}
                    className="w-full mt-1 px-3 py-2 rounded-md border border-border bg-background text-sm font-mono"
                  >
                    {[
                      {label: 'Recommended release branches', match: (branch: string) => /^release\//.test(branch)},
                      {label: 'Development and automation branches', match: (branch: string) => !/^release\//.test(branch)},
                    ].map(group => <optgroup key={group.label} label={group.label}>
                      {Array.from(new Set([selectedBranch, ...branches])).filter(branch => branch && group.match(branch)).map(branch =>
                        <option key={branch} value={branch}>{branch}</option>)}
                    </optgroup>)}
                  </select>
                  {!branches.length && initialized && (
                    <div className="mt-1 text-xs text-muted-foreground">No branches returned.</div>
                  )}
                </div>
              )}
            </div>
            <div className="flex flex-col justify-end gap-2">
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={includeUI}
                  onChange={(e) => setIncludeUI(e.target.checked)}
                  className="rounded border-border"
                />
                Update UI too (allow admin_ui rebuild/restart)
              </label>
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={updateCliHost}
                  onChange={(e) => setUpdateCliHost(e.target.checked)}
                  className="rounded border-border"
                />
                Update agent CLI too (best-effort)
              </label>
            </div>
          </div>

          {updateCliHost && (
            <div>
              <div className="text-xs text-muted-foreground mb-1">Agent CLI install path (optional)</div>
              <input
                aria-label="Agent CLI install path"
                value={cliInstallPath}
                onChange={(e) => setCliInstallPath(e.target.value)}
                placeholder="auto (detect existing or install to /usr/local/bin/agent)"
                className="w-full px-3 py-2 rounded-md border border-border bg-background text-sm font-mono"
              />
              <div className="mt-1 text-xs text-muted-foreground">Leave blank for auto-detect + default install.</div>
            </div>
          )}

          {planError && (
            <div className="rounded-lg border border-destructive/40 bg-destructive/5 p-3 text-sm">
              <div className="flex items-center justify-between gap-3">
                <div className="font-medium text-destructive">Update preview failed</div>
                {planRecoveryCommands && !ownershipRefusal(planError) && (
                  <button
                    type="button"
                    onClick={copyPlanErrorRecovery}
                    className="shrink-0 rounded-md border border-border px-2 py-1 text-xs hover:bg-accent"
                  >
                    {planRecoveryCopied ? 'Copied' : 'Copy recovery commands'}
                  </button>
                )}
              </div>
              {ownershipRefusal(planError) ? <UpdateOwnershipNotice key={planQuery?.ref} targetRef={planQuery?.ref}/> :
                <pre className="mt-2 max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-md bg-background/80 p-3 font-mono text-xs text-foreground">{planError}</pre>}
              <Source775Fallback targetRef={planQuery?.ref} />
              {!ownershipRefusal(planError) && <a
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

              {plan.resource_preflight && <section aria-label="Update storage capacity" className="rounded-md border border-border p-3 space-y-2 text-sm">
                <h3 className="font-medium">Storage before confirmation</h3>
                {plan.resource_preflight.capacity && <>
                  {plan.resource_preflight.capacity.allowance_scope && <p>{plan.resource_preflight.capacity.allowance_scope}</p>}
                  <p>Selected build allowance: {capacityBytes(plan.resource_preflight.capacity.build_required_bytes)}; backup: {capacityBytes(plan.resource_preflight.capacity.backup_required_bytes)}.</p>
                  <ul className="list-disc pl-5">{plan.resource_preflight.capacity.components.map(component => <li key={component.name}><code className="font-mono bg-muted px-1">{component.name}</code>: {capacityBytes(component.bytes)}</li>)}</ul>
                  <div className="overflow-auto"><table className="w-full text-left"><thead><tr><th>Store</th><th>Mount</th><th>Available</th><th>Required</th><th>Backup included</th></tr></thead><tbody>
                    {plan.resource_preflight.capacity.filesystems.map((filesystem, index) => <tr key={`${filesystem.kind}-${index}`}><td>{filesystem.kind}</td><td><code className="font-mono bg-muted px-1">{filesystem.mount_point}</code></td><td>{capacityBytes(filesystem.available_bytes)}</td><td>{capacityBytes(filesystem.required_bytes)}</td><td>{capacityBytes(filesystem.backup_bytes)}</td></tr>)}
                  </tbody></table></div>
                  <p>External containerd capacity: {plan.resource_preflight.capacity.external_verified ? 'verified' : 'not verified'}.</p>
                  <p>Docker’s data-root and containerd’s image store can use different filesystems. Expand the limiting filesystem or plan a supported containerd-store relocation; moving Docker’s data-root alone does not move that store. <a className="text-primary underline" href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/BUILD_TROUBLESHOOTING.md#update-storage-capacity">Storage guidance</a></p>
                </>}
                {plan.resource_preflight.warnings.map((warning, index) => <pre key={index} className="whitespace-pre-wrap break-words font-mono text-xs">{warning}</pre>)}
              </section>}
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
                      <input
                        type="radio"
                        name="aava-local-changes"
                        checked={localChangesPolicy === 'retain'}
                        onChange={() => setLocalChangesPolicy('retain')}
                        className="mt-0.5 rounded border-border"
                      />
                      <span>
                        <span className="font-medium">Retain local changes</span>
                        <span className="block text-muted-foreground">Stash and reapply tracked edits after the update. This can still conflict if the release changed the same code.</span>
                      </span>
                    </label>
                    <label className="flex items-start gap-2">
                      <input
                        type="radio"
                        name="aava-local-changes"
                        checked={localChangesPolicy === 'overwrite'}
                        onChange={() => setLocalChangesPolicy('overwrite')}
                        className="mt-0.5 rounded border-border"
                      />
                      <span>
                        <span className="font-medium">Overwrite local code changes</span>
                        <span className="block text-muted-foreground">Discard tracked source-code edits and restore operator config from the pre-update backup.</span>
                      </span>
                    </label>
                    <label className="flex items-start gap-2">
                      <input
                        type="radio"
                        name="aava-local-changes"
                        checked={localChangesPolicy === 'abort'}
                        onChange={() => setLocalChangesPolicy('abort')}
                        className="mt-0.5 rounded border-border"
                      />
                      <span>
                        <span className="font-medium">Abort update</span>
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
                    <input
                      type="checkbox"
                      checked={forceActiveCalls}
                      onChange={(e) => setForceActiveCalls(e.target.checked)}
                      className="rounded border-border"
                    />
                    Allow update to restart services while call status is active or unknown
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
          {!initialized && <div className="text-sm text-muted-foreground">Click “Check updates” first.</div>}
        </div>
      </ConfigCard>

      <PrepareFor8View report={preparation.report} status={statusLoading ? 'loading' : preparation.status} message={preparation.message}
        saving={preparation.saving || actionPending} ownBackup={preparation.ownBackup}
        onOwnBackupChange={preparation.setOwnBackup} onCheck={() => {
          if (!preparationSelection) { void checkUpdates(); return; }
          void preparation.check(); void fetchPlan();
        }}
        onFinish={() => { void preparation.save(); }} />

      <ConfigCard>
        <div className="flex items-center gap-2 mb-3">
          <Play className="w-5 h-5" />
          <div className="text-base font-semibold">Proceed</div>
        </div>

        <div className="space-y-3">
          {submissionError && <div role="alert" className="text-sm text-destructive">
            {submissionOwnershipRefusal ? <UpdateOwnershipNotice key={submissionRecoveryRef} targetRef={submissionRecoveryRef}/> : submissionError}
            {submissionUnconfirmed&&<InterruptedUpdateGuidance/>}
            <Source775Fallback targetRef={submissionRecoveryRef || targetRef} />
          </div>}
          {runError && <div className="text-sm text-destructive">{runError}</div>}
          {recoveryNotice && <div role="status" className="text-sm text-muted-foreground">{recoveryNotice}</div>}
          {renderUpdaterImageStatus('run')}
          <div className="flex items-center gap-2">
            <button
              onClick={runUpdate}
              disabled={actionPending || preparation.saving || preparationRequired || running || unfinishedJob || !initialized || !plan || planLoading || localChangeChoiceRequired || (activeCallOverrideRequired && (majorUpdate || !forceActiveCalls))}
              className="inline-flex items-center gap-2 px-3 py-2 rounded-md bg-primary text-primary-foreground hover:bg-primary/90 disabled:opacity-50"
              title="Proceed"
            >
              <Play className="w-4 h-4" />
              {unconfirmedJob ? 'Update status unconfirmed' : running ? 'Update running…' : 'Proceed'}
            </button>
            {job && (
              <div className="text-sm text-muted-foreground">
                Job: <span className="font-mono text-xs">{job.job_id || jobId}</span>
              </div>
            )}
          </div>

          {job && (
            <div className="flex items-center gap-2 text-sm">
              {unconfirmedJob ? (
                <RefreshCw className="w-4 h-4 text-muted-foreground" />
              ) : String(job.status || '').toLowerCase() === 'success' ? (
                <CheckCircle2 className="w-4 h-4 text-primary" />
              ) : ['failed', 'validation_failed', 'stale', 'cancelled'].includes(String(job.status || '').toLowerCase()) ? (
                <XCircle className="w-4 h-4 text-destructive" />
              ) : (
                <RefreshCw className={`w-4 h-4 text-muted-foreground${unconfirmedJob?'':' animate-spin'}`} />
              )}
              <div className="font-medium capitalize">{unconfirmedJob?'Status unconfirmed':String(job.status || 'running').replace(/_/g, ' ')}</div>
              {job.exit_code !== undefined && job.exit_code !== null && <div className="text-muted-foreground">exit={job.exit_code}</div>}
            </div>
          )}

          {unfinishedJob && <section role="status" className="space-y-2 rounded-md border border-border p-3 text-sm">
            <h3 className="font-medium">{!job?.runner_reconciliation?'Latest updater report':job.runner_reconciliation.state==='running'?'Update still in progress':job.runner_reconciliation.state==='stopped'?'Update status unconfirmed':'Cannot confirm update state'}</h3>
            <p>{job?.runner_reconciliation?.detail||'Follow this saved job. Use the check below if you need a fresh runner observation.'}</p>
            {unconfirmedJob&&<InterruptedUpdateGuidance unreadable={job?.record_unavailable===true}/>}
            <button type="button" onClick={()=>{void refreshObservedJob();}} disabled={actionPending} className="rounded-md border border-border px-3 py-2 hover:bg-accent">Check update state again</button>
            {job?.runner_reconciliation?.state==='stopped'&&job.runner_reconciliation.can_cancel===true&&job.control_version&&
              <button type="button" onClick={markUpdateStopped} disabled={actionPending} className="ml-2 rounded-md border border-border px-3 py-2 hover:bg-accent">Mark this update as stopped</button>}
            {cancelError&&<p role="alert" className="text-destructive">{cancelError}</p>}
          </section>}

          {jobOwnershipRefusal && <UpdateOwnershipNotice key={job?.job_id} targetRef={job?.ref}/>}
          {job?.interrupted_update && <section role="alert" aria-label={job.interrupted_update.source_before === job.interrupted_update.source_after ? 'Update unfinished; source unchanged' : 'Source changed before update completion'} className="rounded-md border border-destructive/40 p-3 space-y-2 text-sm">
            <h3 className="font-medium">{job.interrupted_update.source_before === job.interrupted_update.source_after ? 'Update unfinished; source unchanged' : 'Source changed; Docker application may be incomplete'}</h3>
            <p>Source before: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.source_before}</code></p>
            <p>Current source: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.source_after}</code></p>
            <p>Remaining builds: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.pending_docker.rebuild.join(', ') || 'none'}</code>; restarts: <code className="rounded bg-muted px-1 font-mono">{job.interrupted_update.pending_docker.restart.join(', ') || 'none'}</code>.</p>
            <p>Resolve the failure, pause new calls and verify this updater has stopped before finishing in the installation owner's SSH session and original Docker context. This command can build and restart services. Do not reset source or delete the pending work to hide the failure.</p>
            <pre className="overflow-auto whitespace-pre-wrap break-words rounded bg-muted p-3 font-mono text-xs">{job.interrupted_update.finish_command}</pre>
            <a className="text-primary underline" href="https://github.com/hkjarral/AVA-AI-Voice-Agent-for-Asterisk/blob/release/7.7/docs/UPGRADE_7_7_6.md#follow-an-interrupted-update">Follow interrupted update recovery</a>
          </section>}
          {job?.failure_reason && !jobOwnershipRefusal && (
            <div className="rounded-md border border-destructive/30 bg-destructive/10 p-3 text-sm">
              <div className="font-medium text-destructive">{job.failed_stage ? String(job.failed_stage).replace(/_/g, ' ') : 'Failure reason'}</div>
              <pre className="mt-1 whitespace-pre-wrap break-words rounded bg-muted p-3 font-mono text-xs text-foreground">{job.failure_reason}</pre>
            </div>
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
        </div>
      </ConfigCard>

      <ConfigCard>
        <div className="flex items-center justify-between gap-3 mb-3">
          <div className="flex items-center gap-2">
            <ArrowUpCircle className="w-5 h-5" />
            <div className="text-base font-semibold">Recent Runs</div>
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
                        {isTerminalUpdateStatus(st) && h.job_id && h.job_id !== jobId && <button
                          type="button" onClick={() => { if (!actionLock.current && !running) { setRunError(null); followJob(h.job_id, true); } }}
                          disabled={actionPending || running} className="mr-2 rounded-md border border-border px-2 py-1 text-xs disabled:opacity-50"
                        >View result</button>}
                        {activeJobId(h) && h.job_id !== jobId ? (
                          <button
                            onClick={() => {
                              if (actionLock.current || running) return;
                              setRunError(null);
                              followJob(h.job_id, true);
                            }}
                            disabled={actionPending || running}
                            className="px-2 py-1 text-xs rounded-md border border-border hover:bg-accent disabled:opacity-50"
                          >Follow job</button>
                        ) : canRollbackJob(h, st) ? (
                          <div className="inline-flex items-center gap-2">
                            <button
                              onClick={() => rollbackFromJob(h)}
                              disabled={actionPending || running}
                              className="px-2 py-1 text-xs rounded-md bg-primary text-primary-foreground hover:bg-primary/90 transition-colors"
                              title="Rollback using this job's backup"
                            >
                              Rollback
                            </button>
                            <button
                              onClick={() => copyRecoveryCommands(h)}
                              className="px-2 py-1 text-xs rounded-md border border-border hover:bg-accent transition-colors"
                              title="Copy rollback commands"
                            >
                              {copiedJobId === h.job_id ? 'Copied' : 'Copy'}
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
      </ConfigCard>
    </ConfigSection>
  );
};

export default UpdatesPage;
