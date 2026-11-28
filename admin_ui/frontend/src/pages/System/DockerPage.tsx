import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { AlertCircle, CheckCircle2, Container, RefreshCw, Trash2, XCircle } from 'lucide-react';
import { showServiceRecovery, serviceRefusalMessage } from '../../utils/serviceRecovery';
import { useConfirmDialog } from '../../hooks/useConfirmDialog';
import { useDockerCleanup } from '../../hooks/useDockerCleanup';
import { EmptyState } from '../../components/ui/EmptyState';
import { PageHeader } from '../../components/ui/PageHeader';
import { Pill } from '../../components/ui/Pill';
import HelpTooltip from '../../components/ui/HelpTooltip';
import { CardRow, type MetricCard } from '../../components/shell/CardRow';
import { ApiErrorInfo, buildDockerAccessHints, describeApiError } from '../../utils/apiErrors';
import { PairingGuide, PairingNotes, useEnginePairing } from './EnginePairingCard';
import { formatBytes, formatDate, formatDuration, parseDockerSize, relativeTime } from './systemFormat';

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

function Meter({ percent, label }: { percent: number; label: string }) {
    const tone = percent >= 90 ? 'bg-danger' : 'bg-brand';
    return <div role="meter" aria-label={label} aria-valuenow={Math.round(percent)} aria-valuemin={0} aria-valuemax={100} className="mt-1 h-1.5 w-20 rounded-full bg-muted">
        <div className={`h-1.5 rounded-full ${tone}`} style={{ width: `${Math.min(100, Math.max(0, percent))}%` }}/>
    </div>;
}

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

    const usageEntries: [string, UsageEntry | undefined][] = [
        ['Build cache', diskUsage?.build_cache], ['Images', diskUsage?.images], ['Containers', diskUsage?.containers], ['Volumes', diskUsage?.volumes],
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
    ];
    const stateOf = (c: ContainerInfo) => live.get(c.name)?.state ?? c.state ?? c.status;
    const running = rows.filter(c => stateOf(c) === 'running').length;
    const removing = rows.filter(c => stateOf(c) === 'removing').length;
    const restarted = [...live.values()].filter(row => row.restart_count > 0);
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

    const cards: MetricCard[] = [
        {
            id: 'containers', label: 'Containers', help: 'AVA services Docker is running on this server.',
            figures: [
                { value: running, caption: 'Running', help: 'Containers that are up now.' },
                { value: removing, caption: 'Removing', help: 'Containers Docker is deleting. They disappear when done.' },
            ],
            note: restarted.length > 0 ? restarted.map(row => `${row.name} restarted ${row.restart_count}×`).join(' · ') : 'No restarts recorded.',
        },
        {
            id: 'disk', label: 'Docker disk', help: 'Space Docker uses for images, build cache, containers and volumes.',
            figures: [{ value: reclaimable ?? '—', caption: 'Reclaimable', help: 'Space Docker could free without touching running containers or your data.' }],
            note: <div className="space-y-2">
                {diskLoading && !diskUsage && <p>Loading disk usage...</p>}
                {!diskLoading && !diskUsage && <p>Unable to load Docker disk usage</p>}
                {diskUsage && <ul className="space-y-0.5">{usageEntries.map(([label, entry]) => <li key={label}>{`${label} ${entry?.size ?? '—'}`}</li>)}</ul>}
                {diskError && <p role="alert" className="text-destructive">Disk usage refresh failed. Displayed values may be outdated.</p>}
                {job && <div role="status" className="flex items-center gap-1">
                    {job.status === 'running'
                        ? `Cleanup running · ${Math.floor(job.elapsed_seconds)} s elapsed`
                        : `Last cleanup: ${reclaimed || 'no space'} reclaimed in ${formatDuration(job.elapsed_seconds)}${job.status === 'success' ? '' : ` · ${job.status.replace('_', ' ')}`}`}
                    <HelpTooltip content="Space freed by the last clean, and how long it took." ariaLabel="Last cleanup help"/>
                </div>}
                {job?.error && <p className="text-destructive">{job.error}</p>}
                {cleanup.notice && <p role="status">{cleanup.notice}</p>}
                {cleanup.error && <p role="alert" className="text-destructive">{cleanup.error}</p>}
                <div className="flex flex-wrap items-center gap-2 pt-1">
                    <button type="button" onClick={() => void handlePrune('build_cache')} disabled={pruning}
                        className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium text-foreground hover:bg-accent disabled:opacity-50">
                        <Trash2 className="h-3.5 w-3.5"/>Clean Build Cache
                    </button>
                    <button type="button" onClick={() => void handlePrune('images')} disabled={pruning}
                        className="inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1 text-xs font-medium text-foreground hover:bg-accent disabled:opacity-50">
                        <Trash2 className="h-3.5 w-3.5"/>Clean Unused Images
                    </button>
                    <button type="button" onClick={() => void fetchDiskUsage()} disabled={diskLoading} aria-label="Refresh disk usage" title="Refresh disk usage"
                        className="rounded-md p-1 hover:bg-accent disabled:opacity-50">
                        <RefreshCw className={`h-3.5 w-3.5 ${diskLoading ? 'animate-spin' : ''}`}/>
                    </button>
                </div>
            </div>,
        },
        ...(host ? [{
            id: 'host', label: 'Host', help: 'The whole server AVA runs on, not only Docker.',
            subLabel: `${host.cpu_count} cores · ${formatBytes(host.memory_total_bytes)} RAM`,
            figures: [
                { value: <>{Math.round(host.cpu_percent)}%<Meter percent={host.cpu_percent} label="Host CPU use"/></>, caption: 'Host CPU', help: 'Processor use of the whole server, sampled a few seconds ago.' },
                { value: <>{Math.round(host.memory_percent)}%<Meter percent={host.memory_percent} label="Host RAM use"/></>, caption: 'Host RAM', help: 'Memory in use on the whole server, out of the total installed.' },
                { value: <>{Math.round(host.disk_percent)}%<Meter percent={host.disk_percent} label="Host disk use"/></>, caption: 'Host disk', help: "Disk space used on the server's main drive. AVA needs free space for models and updates." },
            ],
            note: <div className="space-y-0.5">
                <p>{`RAM ${formatBytes(host.memory_used_bytes)} of ${formatBytes(host.memory_total_bytes)} · disk ${formatBytes(host.disk_used_bytes)} of ${formatBytes(host.disk_total_bytes)}`}</p>
                <div className="flex items-center gap-1">{`${formatBytes(host.disk_free_bytes)} free · sampled ${relativeTime(overview!.sampled_at)}`}<HelpTooltip content="How old these host figures are." ariaLabel="Sample age help"/></div>
            </div>,
        }] : []),
        {
            id: 'pairing', label: 'Engine pairing', help: 'Whether the Admin UI and the engine share a signing key for privileged requests.',
            figures: [{ value: pairingStatus, caption: 'Status', help: 'Paired means the Admin UI can send signed requests to the engine.' }],
            note: <div className="space-y-2">
                {pairing.checkedAt && <p>Last checked {new Date(pairing.checkedAt).toLocaleTimeString()}</p>}
                <p>Re-pair if the engine was recreated outside the Admin UI.</p>
                <PairingNotes state={pairing.state} error={pairing.error}/>
                {(pairing.error || pairing.state?.mounts === 'unsafe') && <button type="button" onClick={pairing.recheck} className="rounded-md border px-2.5 py-1 text-xs font-medium hover:bg-accent">Check pairing again</button>}
                <PairingGuide/>
            </div>,
        },
    ];

    return (
        <div className="space-y-6">
            <PageHeader
                title="Docker"
                description="Containers that run AVA on this server."
                readiness={{
                    label: `${running} ${running === 1 ? 'container' : 'containers'} running`,
                    facts,
                    help: 'Containers, pairing, Docker disk and host figures from the last refresh.',
                    ready: loading ? undefined : !error && removing === 0 && pairing.state?.status === 'paired',
                }}
                actions={<div className="flex flex-wrap gap-2">
                    {pairing.state && pairing.state.mounts !== 'unsafe' && <button type="button" onClick={() => void pairing.repair()} disabled={pairing.busy}
                        className="inline-flex h-9 items-center rounded-md border border-input bg-background px-4 text-sm font-medium hover:bg-accent disabled:opacity-50">Re-pair engine</button>}
                    <button type="button" onClick={refresh} disabled={loading}
                        className="inline-flex h-9 items-center rounded-md border border-input bg-background px-4 text-sm font-medium hover:bg-accent disabled:opacity-50">
                        <RefreshCw className={`mr-2 h-4 w-4 ${loading ? 'animate-spin' : ''}`}/>Refresh
                    </button>
                </div>}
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

            <CardRow cards={cards}/>

            <section aria-labelledby="docker-services" className="space-y-3">
                <h2 id="docker-services" className="font-semibold">Services</h2>
                {loading && rows.length === 0 ? (
                    <div className="p-8 text-center text-muted-foreground">Loading container status...</div>
                ) : rows.length === 0 && !error ? (
                    <EmptyState icon={Container} title="No containers found." heading="h4" className="border-0 bg-transparent p-8"/>
                ) : rows.length > 0 && (
                    <div className="overflow-x-auto rounded-lg border bg-card">
                        <table className="w-full text-sm">
                            <thead className="border-b text-left text-xs text-muted-foreground">
                                <tr>
                                    <th className="px-4 py-2 font-medium">Container</th>
                                    <th className="px-4 py-2 font-medium"><span className="inline-flex items-center gap-1">Image built<HelpTooltip content="When this container's image was built." ariaLabel="Image built help"/></span></th>
                                    <th className="px-4 py-2 font-medium"><span className="inline-flex items-center gap-1">State<HelpTooltip content="Result of the container's own health check. Not shown when it has none." ariaLabel="Health help"/></span></th>
                                    <th className="px-4 py-2 font-medium"><span className="inline-flex items-center gap-1">Uptime<HelpTooltip content="Time since this container last started." ariaLabel="Uptime help"/></span></th>
                                    <th className="px-4 py-2 font-medium"><span className="inline-flex items-center gap-1">CPU · memory<HelpTooltip content="What this container uses right now, from Docker." ariaLabel="CPU · memory help"/></span></th>
                                    <th className="px-4 py-2 font-medium"><span className="inline-flex items-center gap-1">Restarts<HelpTooltip content="How often Docker restarted this container, and why it last stopped." ariaLabel="Restarts help"/></span></th>
                                    <th className="px-4 py-2 text-right font-medium"><span className="inline-flex items-center gap-1"><span className="sr-only">Actions</span><HelpTooltip content="Restart asks first. Logs opens Logs showing only this container." ariaLabel="Logs help"/></span></th>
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
                                    return <tr key={container.id} className="border-b align-top last:border-0">
                                        <td className="min-w-[16rem] px-4 py-3">
                                            <div className="font-medium">{name}</div>
                                            <div className="max-w-[18rem] truncate font-mono text-xs text-muted-foreground" title={container.image}>{container.image}</div>
                                            {mounts.length > 0 && <div className="mt-2 space-y-1">
                                                {mountsToShow.map((m, idx) => <div key={idx} className="flex min-w-0 items-center gap-2 text-xs" title={`${mountSourceLabel(m)} → ${m.destination || ''}`}>
                                                    <span className="truncate font-mono">{mountSourceLabel(m) || '<unknown>'}</span>
                                                    <span className="text-muted-foreground">→</span>
                                                    <span className="truncate font-mono">{m.destination || ''}</span>
                                                    <span className="text-muted-foreground">{m.rw === false ? 'ro' : 'rw'}</span>
                                                </div>)}
                                                {mounts.length > collapsed.length && <div className="flex items-center gap-2 text-xs text-muted-foreground">
                                                    {!expanded && <span>+{mounts.length - collapsed.length} more</span>}
                                                    <button type="button" onClick={() => setExpandedMounts(prev => ({ ...prev, [container.id]: !expanded }))} className="text-primary hover:underline">
                                                        {expanded ? 'Hide mounts' : `Show all (${mounts.length}) mounts`}
                                                    </button>
                                                </div>}
                                            </div>}
                                        </td>
                                        <td className="px-4 py-3">
                                            <div>{formatDate(row?.image_created_at)}</div>
                                            {row?.image_older_than_release && <div className="mt-1 flex min-w-[11rem] items-start gap-1 text-xs text-brand-text">
                                                <span>Image is older than the running release · <Link to="/updates" className="underline">rebuild from Updates</Link></span>
                                                <HelpTooltip content="This image was built before the running release. Rebuild it from Updates to get the current version." ariaLabel="Image older help"/>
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
                                        <td className={`px-4 py-3 text-xs ${row?.last_exit?.oom_killed ? 'text-danger' : 'text-muted-foreground'}`}>{restarts ?? '—'}</td>
                                        <td className="px-4 py-3">
                                            <div className="flex items-center justify-end gap-1">
                                                <Link to={`/logs?container=${encodeURIComponent(name)}`} aria-label={`Logs for ${name}`} className="rounded-md px-2 py-1 text-xs font-medium text-primary hover:bg-accent">Logs</Link>
                                                <button type="button" onClick={() => void handleRestart(name)} disabled={isRestarting}
                                                    aria-label={`Restart container ${name}`} title={`Restart container ${name}`}
                                                    className="rounded-md p-2 text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-50">
                                                    <RefreshCw className={`h-4 w-4 ${isRestarting ? 'animate-spin' : ''}`}/>
                                                </button>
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
