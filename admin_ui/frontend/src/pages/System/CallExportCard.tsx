import { useCallback, useEffect, useState, type ReactNode } from 'react';
import ReactMarkdown from 'react-markdown';
import exportGuide from '../../content/call-export.md?raw';
import axios from 'axios';
import { ConfigCard } from '../../components/ui/ConfigCard';
import { FormInput, FormSelect, FormSwitch } from '../../components/ui/FormComponents';
import { useAsyncScope } from '../../hooks/useAsyncScope';

interface ExportStatus {
    enabled: boolean;
    ready: boolean;
    backlog: number;
    quarantine_errors?: Record<string, number>;
    oldest_enqueued_at?: number;
    last_success_at?: number;
    last_error?: string;
    last_error_at?: number;
    last_gap_at?: number;
    gap_since_ts?: number;
    gap_until_ts?: number;
    privacy_reexport?: { enqueued: number; initial_count: number | null; scanning: boolean };
}

interface Props {
    token: string;
    env: Record<string, string>;
    change: (name: string, value: string) => void;
    secretInput: ReactNode;
    savedUrl: boolean;
    unsaved: boolean;
    startOperation: () => { isCurrent: () => boolean; finish: () => void } | null;
}

const policies = ['mask', 'omit', 'include'].map(value => ({ value, label: value[0].toUpperCase() + value.slice(1) }));
const buttonClass = 'rounded border border-input px-3 py-1.5 text-sm hover:bg-accent disabled:opacity-50';
function timestamp(seconds?: number) {
    return typeof seconds === 'number' ? new Date(seconds * 1000).toISOString() : '';
}

export function CallExportCard({ token, env, change, secretInput, savedUrl, unsaved, startOperation }: Props) {
    const { beginRead, every, clearEvery, isMounted } = useAsyncScope();
    const [status, setStatus] = useState<ExportStatus | null>(null);
    const [unavailable, setUnavailable] = useState(false);
    const [message, setMessage] = useState('');
    const [since, setSince] = useState('');
    const [until, setUntil] = useState('');
    const refresh = useCallback(async () => {
        const request = beginRead('export-status', true);
        if (!request) return;
        try {
            const result = await axios.get<ExportStatus>('/api/system/export/status', {
                headers: { Authorization: `Bearer ${token}` }, signal: request.signal, timeout: 8000,
            });
            if (!request.isCurrent()) return;
            if (typeof result.data?.enabled !== 'boolean' || typeof result.data?.backlog !== 'number') throw Error();
            setStatus(result.data);
            setUnavailable(false);
        } catch {
            if (request.isCurrent()) { setStatus(null); setUnavailable(true); }
        } finally { request.finish(); }
    }, [token, beginRead]);
    useEffect(() => {
        void refresh();
        const timer = every(refresh, 15000);
        return () => clearEvery(timer);
    }, [refresh, every, clearEvery]);

    const act = async (kind: 'test' | 'backfill') => {
        const operation = startOperation();
        if (!operation) return;
        const current = () => operation.isCurrent() && isMounted();
        const options = { headers: { Authorization: `Bearer ${token}` }, timeout: 120000 };
        try {
            setMessage('');
            if (kind === 'test') {
                const result = await axios.post('/api/system/export/test', {}, options);
                if (current()) setMessage(result.data?.ok ? 'Saved connection succeeded.' : 'Connection test failed. Check the saved settings and database permissions.');
            } else {
                const start = new Date(`${since}Z`), end = new Date(`${until}Z`);
                if (!(start < end)) { setMessage('Enter an increasing UTC date range.'); return; }
                const result = await axios.post('/api/system/export/backfill', { since: start.toISOString(), until: end.toISOString() }, options);
                if (current()) {
                    setMessage(`${result.data.enqueued} new queue entries for this date range.`);
                    void refresh();
                }
            }
        } catch {
            if (current()) setMessage(kind === 'test' ? 'Connection test failed. Check the saved settings and database permissions.' : 'Backfill could not be confirmed. Check engine status and retry the same range.');
        } finally { operation.finish(); }
    };
    const progress = status?.privacy_reexport;
    const gapStart = timestamp(status?.gap_since_ts), gapEnd = timestamp(status?.gap_until_ts);
    return <ConfigCard title="External database export">
        <details className="mb-3 text-sm">
            <summary className="cursor-pointer font-medium">Connect a reporting database</summary>
            <div className="mt-3 space-y-3 [&_ol]:list-decimal [&_ol]:pl-6 [&_ul]:list-disc [&_ul]:pl-6">
                <ReactMarkdown>{exportGuide}</ReactMarkdown>
            </div>
        </details>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
            <FormSwitch id="export-enabled" label="Enable call export" checked={['1','true','yes'].includes((env.AAVA_EXPORT_ENABLED || '').toLowerCase())}
                onChange={event => change('AAVA_EXPORT_ENABLED', String(event.target.checked))} />
            {secretInput}
            <FormInput label="Table prefix" value={env.AAVA_EXPORT_TABLE_PREFIX ?? 'ava_'} onChange={event => change('AAVA_EXPORT_TABLE_PREFIX', event.target.value)} />
            <FormSelect label="Transcripts" options={policies} value={env.AAVA_EXPORT_TRANSCRIPTS || 'mask'} onChange={event => change('AAVA_EXPORT_TRANSCRIPTS', event.target.value)} />
            <FormSelect label="Caller numbers" options={policies} value={env.AAVA_EXPORT_NUMBERS || 'mask'} onChange={event => change('AAVA_EXPORT_NUMBERS', event.target.value)} />
        </div>
        <p className="my-3 text-sm text-muted-foreground">Save changes and use Apply Changes to recreate the AI Engine. Tightening privacy settings queues existing exported calls for an update. Copies made independently by the database operator require separate removal.</p>
        <button type="button" className={buttonClass} disabled={!savedUrl || unsaved} onClick={() => void act('test')}>Test saved connection</button>
        <div className="mt-5 border-t border-border pt-4 text-sm space-y-2">
            <div className="flex flex-wrap items-center gap-3"><h3 className="font-semibold">Engine export status</h3><button type="button" className={buttonClass} onClick={() => void refresh()}>Refresh status</button></div>
            {unavailable && <p>Export status is unavailable from the AI Engine.</p>}
            {status && <>
                <p>{status.enabled ? (status.ready ? 'Enabled' : 'Waiting for the local queue') : 'Disabled'} · {status.backlog} queued</p>
                {Object.entries(status.quarantine_errors ?? {}).map(([kind, count]) =>
                    <p key={kind}>Quarantined {count} ({kind}). After correcting the reporting database or call data, backfill the affected time range to retry.</p>
                )}
                {status.oldest_enqueued_at != null && <p>Oldest queue entry {timestamp(status.oldest_enqueued_at)}</p>}
                {status.last_success_at != null && <p>Last successful export {timestamp(status.last_success_at)}</p>}
                {status.last_error_at != null && <p>Last error {timestamp(status.last_error_at)} {status.last_error}</p>}
                {progress && <p>Privacy update {progress.scanning ? 'scanning' : 'scan complete'} · {progress.enqueued}{progress.initial_count != null && ` of ${progress.initial_count}`} queued</p>}
                {status.last_gap_at != null && <p>Recorded gap at {timestamp(status.last_gap_at)}{gapStart && gapEnd && ` · ${gapStart} to ${gapEnd}`}</p>}
            </>}
        </div>
        <div id="env-backfill" className="mt-5 border-t border-border pt-4">
            <h3 className="mb-2 font-semibold">Backfill call history</h3>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-x-6">
                <FormInput label="From (UTC)" type="datetime-local" step="0.001" value={since} onChange={event => setSince(event.target.value)} />
                <FormInput label="Until (UTC, exclusive)" type="datetime-local" step="0.001" value={until} onChange={event => setUntil(event.target.value)} />
            </div>
            <div className="flex gap-2">
                {gapStart && gapEnd && <button type="button" className={buttonClass} onClick={() => { setSince(gapStart.slice(0,-1)); setUntil(gapEnd.slice(0,-1)); }}>Use gap range</button>}
                <button type="button" className={buttonClass} disabled={!status?.enabled || !status.ready || !since || !until} onClick={() => void act('backfill')}>Queue date range</button>
            </div>
        </div>
        {message && <p role="status" className="mt-3 text-sm">{message}</p>}
    </ConfigCard>;
}
