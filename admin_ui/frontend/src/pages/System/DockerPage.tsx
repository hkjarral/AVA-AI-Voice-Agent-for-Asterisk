import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { AlertCircle, CheckCircle2, Container, RefreshCw, XCircle } from 'lucide-react';
import { showServiceRecovery, serviceRefusalMessage } from '../../utils/serviceRecovery';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { useDockerCleanup } from '../../hooks/useDockerCleanup';
import { EmptyState } from '../../components/ui/EmptyState';
import { PageHeader } from '../../components/ui/PageHeader';
import { Pill } from '../../components/ui/Pill';
import { Button } from '../../components/ui/Button';
import { ShareBar } from '../../components/ui/ShareBar';
import { StatusBadge } from '../../components/ui/StatusBadge';
import { Figure, SummaryCard } from '../../components/ui/SummaryCard';
import { formatDateHuman } from '../../utils/formatDate';
import { ApiErrorInfo, buildDockerAccessHints, describeApiError } from '../../utils/apiErrors';
import { PairingGuide, PairingNotes, useEnginePairing } from './EnginePairingCard';
import { formatBytes, formatDuration, parseDockerSize, relativeTime } from './systemFormat';

interface MountInfo {
    type?: string; source?: string; destination?: string; rw?: boolean; mode?: string; propagation?: string; name?: string; driver?: string;
}

interface ContainerInfo {
    id: string; name: string; image: string; status: string; state: string;
    uptime?: string; started_at?: string; ports?: string[]; mounts?: MountInfo[];
}

interface OverviewContainer {
    id: string; name: string; image: string; image_created_at: string | null; image_older_than_release: boolean;
    state: string; health: 'healthy' | 'unhealthy' | 'starting' | null; started_at: string | null; uptime_seconds: number | null;
    restart_count: number; last_exit: { code: number | null; oom_killed: boolean; finished_at: string } | null;
    cpu_percent: number | null; memory_bytes: number | null; memory_limit_bytes: number | null; stats_available: boolean;
}

interface Overview {
    sampled_at: string;
    host: {
        cpu_percent: number; cpu_count: number; memory_total_bytes: number; memory_used_bytes: number; memory_percent: number;
        disk_total_bytes: number; disk_used_bytes: number; disk_free_bytes: number; disk_percent: number;
    } | null;
    calls_in_progress: number | null;
    calls_in_progress_known: boolean;
    running_release: { version: string; updated_at: string | null };
    containers: OverviewContainer[];
}

type UsageEntry = { total: number; active: number; size: string; reclaimable: string };
interface DiskUsage { images: UsageEntry; containers: UsageEntry; volumes: UsageEntry; build_cache: UsageEntry }

interface Toast { id: number; message: string; type: 'success' | 'error' | 'warning' }

const RESTART_DOWNTIME = 'Usually under a minute';
// AVA's own services first (mock order), then everything else as Docker lists it.
const SERVICE_ORDER = ['ai_engine', 'admin_ui', 'local_ai_server'];

const mountSourceLabel = (m: MountInfo) => (m.type || '').toLowerCase() === 'volume'
    ? (m.name ? `volume:${m.name}` : (m.source || 'volume'))
    : (m.source || m.name || '');

const isInterestingMount = (m: MountInfo) => {
    const dest = (m.destination || '').toLowerCase();
    return dest.includes('asterisk_media') || dest.includes('data') || dest.includes('/mnt/');
};

const stateTone = (state: string) => state === 'running' ? 'success' : ['exited', 'dead'].includes(state) ? 'danger' : state === 'paused' || state === 'created' ? 'neutral' : 'info';

function restartLine(row: OverviewContainer | undefined): string | null {
    if (!row || (row.restart_count === 0 && !row.last_exit?.oom_killed)) return null;
    const parts = [`Restarted ${row.restart_count} ${row.restart_count === 1 ? 'time' : 'times'}`];
    if (row.last_exit) {
        const why = row.last_exit.oom_killed ? 'out of memory (OOM)' : `exit code ${row.last_exit.code ?? 'unknown'}`;
        parts.push(`last exit: ${why} ${relativeTime(row.last_exit.finished_at)}`);
    }
    return parts.join(' · ');
}

// "22 h", "1 d 20 h", "5 min" — the uptime pill in the Containers card.
function shortDuration(seconds: number | null): string {
    const full = formatDuration(seconds);
    return full.replace(/^(\d+ h) \d+ min$/, '$1');
}

const checkedAgo = (at: number) => Date.now() - at < 10_000 ? 'just now' : relativeTime(new Date(at).toISOString());

function callsSentence(calls: number | null): string {
    if (calls === null) return 'Calls in progress could not be checked.';
    if (calls === 0) return 'No calls in progress.';
    return `${calls} ${calls === 1 ? 'call' : 'calls'} in progress will be dropped.`;
}

const DockerPage = () => {
    const [containers, setContainers] = useState<ContainerInfo[]>([]);
    const [loading, setLoading] = useState(true);
    const [error, setError] = useState<ApiErrorInfo | null>(null);
    const [overview, setOverview] = useState<Overview | null>(null);
    const [overviewError, setOverviewError] = useState<string | null>(null);
    const [actionLoading, setActionLoading] = useState<string | null>(null);
    const [toasts, setToasts] = useState<Toast[]>([]);
    const [diskUsage, setDiskUsage] = useState<DiskUsage | null>(null);
    const [diskLoading, setDiskLoading] = useState(false);
    const diskRequest = useRef<AbortController | null>(null);
    const [diskError, setDiskError] = useState(false);
    const [expandedMounts, setExpandedMounts] = useState<Record<string, boolean>>({});
    const { confirm } = useConfirmDialog();
    const pairing = useEnginePairing();

    const showToast = (message: string, type: Toast['type']) => {
        const id = Date.now();
        setToasts(prev => [...prev, { id, message, type }]);
        setTimeout(() => setToasts(prev => prev.filter(t => t.id !== id)), 4000);
    };

    const fetchDiskUsage = async () => {
        diskRequest.current?.abort();
        const abort = new AbortController();
        diskRequest.current = abort;
        setDiskLoading(true);
        try {
            const res = await axios.get('/api/system/docker/disk-usage', { timeout: 65000, signal: abort.signal });
            if (!abort.signal.aborted) { setDiskUsage(res.data); setDiskError(false); }
        } catch (err) {
            if (abort.signal.aborted) return;
            setDiskError(true);
            console.error('Failed to fetch Docker disk usage', err);
        } finally {
            if (!abort.signal.aborted) setDiskLoading(false);
        }
    };

    const cleanup = useDockerCleanup(() => { void fetchDiskUsage(); });
    const pruning = cleanup.busy;

    const fetchOverview = async () => {
        try {
            const res = await axios.get('/api/system/docker/overview', { timeout: 30000 });
            setOverview(res.data && Array.isArray(res.data.containers) ? res.data : null);
            setOverviewError(null);
        } catch (err) {
            setOverview(null);
            setOverviewError(describeApiError(err, '/api/system/docker/overview').detail || 'Docker figures could not be read.');
        }
    };

    const fetchContainers = async () => {
        setLoading(true);
        setError(null);
        try {
            const res = await axios.get('/api/system/containers');
            setContainers(res.data);
        } catch (err) {
            const info = describeApiError(err, '/api/system/containers');
            console.error('Failed to fetch containers', info);
            setError(info);
        } finally {
            setLoading(false);
        }
    };

    const refresh = () => { void fetchContainers(); void fetchOverview(); };

    useEffect(() => {
        refresh();
        void fetchDiskUsage();
        return () => diskRequest.current?.abort();
    }, []);

    const calls = overview?.calls_in_progress_known ? overview.calls_in_progress : null;

    const usageEntries: [string, UsageEntry | undefined, boolean][] = [
        ['Build cache', diskUsage?.build_cache, false], ['Images', diskUsage?.images, true], ['Containers', diskUsage?.containers, true], ['Volumes', diskUsage?.volumes, true],
    ];
    const reclaimableBytes = diskUsage
        ? usageEntries.reduce((sum, [, entry]) => sum + (parseDockerSize(entry?.reclaimable) ?? 0), 0)
        : null;
    const reclaimable = reclaimableBytes === null ? null : formatBytes(reclaimableBytes, 1000);

    const handlePrune = async (type: 'build_cache' | 'images') => {
        if (pruning) return;
        const size = (type === 'build_cache' ? diskUsage?.build_cache : diskUsage?.images)?.reclaimable;
        const freed = size ? `Frees about ${size.replace(/\s*\(.*\)$/, '')}.` : 'The space it frees is not known yet.';
        const confirmed = await confirm({
            title: type === 'build_cache' ? 'Clean build cache?' : 'Clean unused images?',
            description: `${freed} ${type === 'build_cache' ? 'Future builds may take longer.' : 'Removes images no container uses.'} Running containers and your data are not touched.`,
            impact: { containers: [], callsInProgress: calls, downtime: 'None' },
            confirmText: 'Clean',
            variant: 'destructive',
        });
        if (confirmed) await cleanup.start(type);
    };

    const handleRestart = async (name: string) => {
        const confirmed = await confirm({
            title: `Restart ${name}?`,
            description: `${name} stops and starts again. ${callsSentence(calls)}`,
            impact: { containers: [name], callsInProgress: calls, downtime: RESTART_DOWNTIME },
            confirmText: 'Restart now',
            variant: 'destructive',
        });
        if (!confirmed) return;
        setActionLoading(name);
        try {
            const response = await axios.post(`/api/system/containers/${name}/restart`, {}, { timeout: 30000 });
            if (!showServiceRecovery(response.data)) showToast(`Container "${name}" restarted successfully`, 'success');
            refresh();
        } catch (err: any) {
            // Network error when restarting admin_ui is expected - the container restarts before response
            if (name === 'admin_ui' && (err.message === 'Network Error' || err.code === 'ECONNABORTED')) {
                showToast('Admin UI is restarting... Page will reload shortly.', 'success');
                setTimeout(() => window.location.reload(), 5000);
                return;
            }
            showToast('Failed to restart: ' + serviceRefusalMessage(err.response?.data?.detail, err.message), 'error');
        } finally {
            setActionLoading(null);
        }
    };

    const live = new Map((overview?.containers ?? []).map(row => [row.name.replace(/^\//, ''), row]));
    const listed = containers.map(c => ({ ...c, name: c.name.replace(/^\//, '') }));
    const rows: ContainerInfo[] = [
        ...listed,
        ...[...live.values()].filter(row => !listed.some(c => c.name === row.name))
            .map(row => ({ id: row.id, name: row.name, image: row.image, status: row.state, state: row.state, mounts: [] })),
    ].map((row, index) => ({ row, rank: SERVICE_ORDER.includes(row.name) ? SERVICE_ORDER.indexOf(row.name) : SERVICE_ORDER.length, index }))
        .sort((a, b) => a.rank - b.rank || a.index - b.index).map(({ row }) => row);
    const stateOf = (c: ContainerInfo) => live.get(c.name)?.state ?? c.state ?? c.status;
    const running = rows.filter(c => stateOf(c) === 'running').length;
    const removing = rows.filter(c => stateOf(c) === 'removing').length;
    const host = overview?.host ?? null;

    const pairingStatus = pairing.state ? { paired: 'Paired', not_paired: 'Not paired', unavailable: 'Unavailable' }[pairing.state.status] : pairing.error ? 'Unknown' : '…';
    const job = cleanup.job;
    const reclaimed = job?.steps.map(step => step.reclaimed).filter(Boolean).join(' + ');

    const facts = [
        ...(removing > 0 ? [`${removing} removing`] : []),
        ...(pairing.state ? [pairing.state.status === 'paired' ? 'Engine paired' : 'Engine not paired'] : []),
        ...(reclaimable ? [`${reclaimable} reclaimable`] : []),
        ...(host ? [`host disk ${formatBytes(host.disk_free_bytes)} free`, `Host CPU ${Math.round(host.cpu_percent)}%`, `RAM ${Math.round(host.memory_percent)}%`] : []),
    ];

    const sampledAgo = overview ? relativeTime(overview.sampled_at) : '';
    const outlined = 'inline-flex items-center gap-1 rounded-md border border-border px-2 py-1 text-xs font-medium hover:bg-surface-2 disabled:opacity-50';

    return (
        <div className="space-y-6">
            <PageHeader
                title="Docker services"
                readiness={{
                    label: `${running} ${running === 1 ? 'container' : 'containers'} running`,
                    facts,
                    ready: loading ? undefined : !error && removing === 0 && pairing.state?.status === 'paired',
                }}
                actions={<>
                    {pairing.state && pairing.state.mounts !== 'unsafe' && <Button variant="secondary" size="sm" onClick={() => void pairing.repair()} disabled={pairing.busy}>Re-pair engine</Button>}
                    <Button variant="secondary" size="sm" onClick={refresh} disabled={loading}>Refresh</Button>
                </>}
            />

            {error && (
                <div className="flex items-center rounded-md border border-destructive/20 bg-destructive/10 p-4 text-destructive">
                    <AlertCircle className="mr-2 h-5 w-5"/>
                    <div className="min-w-0">
                        <div className="font-medium">Unable to load container status</div>
                        <div className="break-words text-sm text-muted-foreground">
                            {error.status ? `HTTP ${error.status}` : error.kind}{error.detail ? ` - ${error.detail}` : ''}
                        </div>
                        <details className="mt-2 text-sm text-muted-foreground">
                            <summary className="cursor-pointer hover:text-foreground">Troubleshooting steps</summary>
                            <ul className="mt-2 list-disc space-y-1 pl-5">{buildDockerAccessHints(error).map((h, idx) => <li key={idx}>{h}</li>)}</ul>
                        </details>
                    </div>
                </div>
            )}
            {overviewError && <p role="status" className="text-sm text-muted-foreground">Live figures unavailable: {overviewError}</p>}

            <div className="grid grid-cols-1 gap-4 md:grid-cols-2 xl:grid-cols-4">
                <SummaryCard title="Containers" meta="System services">
                    <div className="mt-3 flex gap-6"><Figure value={running} caption="Running"/><Figure value={removing} caption="Removing"/></div>
                    {live.size > 0 && <div className="mt-3 flex flex-wrap gap-1.5">
                        {[...live.values()].filter(row => row.state === 'running').map(row => row.restart_count > 0
                            ? <StatusBadge key={row.name} tone="abandoned">{`${row.name} · restarted ${row.restart_count}×`}</StatusBadge>
                            : <StatusBadge key={row.name}>{`${row.name} ${shortDuration(row.uptime_seconds)}`}</StatusBadge>)}
                    </div>}
                </SummaryCard>

                <SummaryCard title="Docker disk" meta={<span className="inline-flex items-center gap-2">Reclaimable storage
                    <button type="button" onClick={() => void fetchDiskUsage()} disabled={diskLoading} aria-label="Refresh disk usage"
                        className="font-medium text-primary hover:underline disabled:opacity-50">Refresh</button></span>}>
                    <Figure className="mt-3" value={reclaimable ?? '—'} caption="Reclaimable"/>
                    <div className="mt-3 space-y-0.5 text-xs">
                        {diskLoading && !diskUsage && <p className="text-muted-foreground">Loading disk usage...</p>}
                        {!diskLoading && !diskUsage && <p className="text-muted-foreground">Unable to load Docker disk usage</p>}
                        {diskUsage && usageEntries.map(([label, entry, counted]) => <div key={label} className="flex justify-between gap-2">
                            <span className="text-muted-foreground">{counted && entry ? `${label} · ${entry.total} total${label === 'Volumes' ? '' : `, ${entry.active} active`}` : label}</span>
                            <span className="tabular-nums">{entry?.size ?? '—'}</span>
                        </div>)}
                        {job && <div role="status" className="flex justify-between gap-2">
                            {job.status === 'running'
                                ? <span className="text-muted-foreground">{`Cleanup running · ${Math.floor(job.elapsed_seconds)} s elapsed`}</span>
                                : <><span className="text-muted-foreground">{`Last cleanup · ${formatDuration(job.elapsed_seconds)}${job.status === 'success' ? '' : ` · ${job.status.replace('_', ' ')}`}`}</span>
                                    <span className="tabular-nums text-success">{`${reclaimed || 'no space'} reclaimed`}</span></>}
                        </div>}
                        {diskError && <p role="alert" className="text-destructive">Disk usage refresh failed. Displayed values may be outdated.</p>}
                        {job?.error && <p className="text-destructive">{job.error}</p>}
                        {cleanup.notice && <p role="status">{cleanup.notice}</p>}
                        {cleanup.error && <p role="alert" className="text-destructive">{cleanup.error}</p>}
                    </div>
                    <div className="mt-auto flex flex-wrap gap-2 pt-3">
                        <button type="button" onClick={() => void handlePrune('build_cache')} disabled={pruning} className={outlined}>Clean build cache</button>
                        <button type="button" onClick={() => void handlePrune('images')} disabled={pruning} className={outlined}>Clean unused images</button>
                    </div>
                </SummaryCard>

                <SummaryCard title="Engine pairing" meta="Admin ↔ engine trust" footnote={<span className="block space-y-2">
                    <span className="block">Re-pair if the engine was recreated outside the Admin UI.</span>
                    <span className="block text-foreground"><PairingGuide/></span>
                </span>}>
                    <Figure className="mt-3" value={pairingStatus} caption="Status"/>
                    {pairing.checkedAt && <div className="mt-3 flex flex-wrap gap-1.5"><StatusBadge>{`Checked ${checkedAgo(pairing.checkedAt)}`}</StatusBadge></div>}
                    <div className="mt-2 space-y-2 text-xs text-muted-foreground">
                        <PairingNotes state={pairing.state} error={pairing.error}/>
                        {(pairing.error || pairing.state?.mounts === 'unsafe') && <button type="button" onClick={pairing.recheck} className={outlined}>Check pairing again</button>}
                    </div>
                </SummaryCard>

                {host && <SummaryCard title="Host" meta={`This server · ${host.cpu_count} cores · ${formatBytes(host.memory_total_bytes)}`}
                    footnote={`${formatBytes(host.disk_free_bytes)} free · sampled ${sampledAgo}`}>
                    <div className="mt-3 space-y-3">
                        <ShareBar value={host.cpu_percent} label="CPU" valueLabel={`${Math.round(host.cpu_percent)}%`} ariaLabel="Host CPU use"/>
                        <ShareBar value={host.memory_percent} label={`RAM · ${formatBytes(host.memory_used_bytes)} of ${formatBytes(host.memory_total_bytes)}`} valueLabel={`${Math.round(host.memory_percent)}%`} ariaLabel="Host RAM use"/>
                        <ShareBar value={host.disk_percent} label={`Disk · ${formatBytes(host.disk_used_bytes)} of ${formatBytes(host.disk_total_bytes)}`} valueLabel={`${Math.round(host.disk_percent)}%`} ariaLabel="Host disk use"/>
                    </div>
                </SummaryCard>}
            </div>

            <section aria-labelledby="docker-services" className="space-y-3">
                <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
                    <h2 id="docker-services" className="font-semibold">Service status</h2>
                    <p className="text-xs text-muted-foreground">Current state of system containers · CPU and memory from Docker stats · left is host path or volume, right is container path</p>
                </div>
                {loading && rows.length === 0 ? (
                    <div className="p-8 text-center text-muted-foreground">Loading container status...</div>
                ) : rows.length === 0 && !error ? (
                    <EmptyState icon={Container} title="No containers found." heading="h4" className="border-0 bg-transparent p-8"/>
                ) : rows.length > 0 && (
                    <div className="overflow-x-auto rounded-lg border bg-card">
                        <table className="w-full text-sm">
                            <thead className="text-left">
                                <tr>
                                    {['Container', 'Mounts', 'State', 'Uptime', 'CPU · memory'].map(header =>
                                        <th key={header} scope="col" className="border-b px-4 py-2 text-xs font-medium uppercase tracking-wide text-muted-foreground">{header}</th>)}
                                    <th scope="col" className="border-b px-4 py-2"><span className="sr-only">Actions</span></th>
                                </tr>
                            </thead>
                            <tbody>
                                {rows.map(container => {
                                    const name = container.name;
                                    const row = live.get(name);
                                    const state = stateOf(container);
                                    const isRestarting = actionLoading === name;
                                    const mounts = container.mounts || [];
                                    const expanded = !!expandedMounts[container.id];
                                    const filtered = mounts.filter(isInterestingMount);
                                    const collapsed = (filtered.length > 0 ? filtered : mounts).slice(0, 2);
                                    const mountsToShow = expanded ? mounts : collapsed;
                                    const restarts = restartLine(row);
                                    const built = row?.image_created_at ? `built ${relativeTime(row.image_created_at)} · ${formatDateHuman(row.image_created_at.replace(/(\.\d{3})\d+/, '$1'))}` : null;
                                    return <tr key={container.id} className="border-b align-top last:border-0">
                                        <td className="min-w-[16rem] px-4 py-3">
                                            <div className="font-medium">{name}</div>
                                            <div className="max-w-[24rem] truncate text-xs text-muted-foreground" title={container.image}>
                                                <span className="font-mono">{container.image}</span>{built && <span>{` · ${built}`}</span>}
                                            </div>
                                            {row?.image_older_than_release && <div className="mt-1 text-xs text-brand-text">
                                                Image is older than the running release · <Link to="/updates" className="underline">rebuild from Updates</Link>
                                            </div>}
                                            {restarts && <div className={`mt-1 text-xs ${row?.last_exit?.oom_killed ? 'text-danger' : 'text-brand-text'}`}>{restarts}</div>}
                                        </td>
                                        <td className="px-4 py-3 text-xs">
                                            {mounts.length === 0 ? <span className="text-muted-foreground">—</span> : <div className="space-y-1">
                                                {mountsToShow.map((m, idx) => <div key={idx} className="flex min-w-0 items-center gap-2" title={`${mountSourceLabel(m)} → ${m.destination || ''}`}>
                                                    <span className="truncate font-mono">{mountSourceLabel(m) || '<unknown>'}</span>
                                                    <span className="text-muted-foreground">→</span>
                                                    <span className="truncate font-mono">{m.destination || ''}</span>
                                                    <span className="text-muted-foreground">{m.rw === false ? 'ro' : 'rw'}</span>
                                                </div>)}
                                                {!expanded && mounts.length > collapsed.length && <div className="text-muted-foreground">+{mounts.length - collapsed.length} more</div>}
                                            </div>}
                                        </td>
                                        <td className="px-4 py-3">
                                            <div className="flex flex-wrap gap-1">
                                                <Pill tone={isRestarting ? 'info' : stateTone(state)}>{isRestarting ? 'Restarting' : state.charAt(0).toUpperCase() + state.slice(1)}</Pill>
                                                {row?.health === 'healthy' && <Pill tone="success">Healthy</Pill>}
                                                {row?.health === 'unhealthy' && <Pill tone="danger">Unhealthy</Pill>}
                                                {row?.health === 'starting' && <Pill tone="info">Starting</Pill>}
                                            </div>
                                        </td>
                                        <td className="whitespace-nowrap px-4 py-3 tabular-nums">{row ? formatDuration(row.uptime_seconds) : container.uptime || '—'}</td>
                                        <td className="whitespace-nowrap px-4 py-3 tabular-nums">
                                            {row?.stats_available ? `${row.cpu_percent ?? 0}% · ${formatBytes(row.memory_bytes)}` : '—'}
                                        </td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center justify-end gap-1.5">
                                                <button type="button" onClick={() => void handleRestart(name)} disabled={isRestarting}
                                                    aria-label={`Restart container ${name}`} className={outlined}>
                                                    <RefreshCw aria-hidden="true" className={`h-3.5 w-3.5 ${isRestarting ? 'animate-spin' : ''}`}/>Restart
                                                </button>
                                                <Link to={`/logs?container=${encodeURIComponent(name)}`} aria-label={`Logs for ${name}`} className={outlined}>Logs</Link>
                                                {mounts.length > collapsed.length && <button type="button" className={outlined}
                                                    onClick={() => setExpandedMounts(prev => ({ ...prev, [container.id]: !expanded }))}>
                                                    {expanded ? 'Hide mounts' : 'Show all mounts'}
                                                </button>}
                                            </div>
                                        </td>
                                    </tr>;
                                })}
                            </tbody>
                        </table>
                    </div>
                )}
            </section>

            <div className="fixed bottom-4 right-4 z-50 flex flex-col gap-2">
                {toasts.map(toast => (
                    <div key={toast.id} className={`flex items-center gap-2 rounded-lg px-4 py-3 text-sm font-medium shadow-lg ${toast.type === 'success' ? 'bg-success text-white' : 'bg-destructive text-destructive-foreground'}`}>
                        {toast.type === 'success' ? <CheckCircle2 className="h-4 w-4"/> : <XCircle className="h-4 w-4"/>}
                        {toast.message}
                    </div>
                ))}
            </div>
        </div>
    );
};

export default DockerPage;
