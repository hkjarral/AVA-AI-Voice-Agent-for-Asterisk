import HelpTooltip from '../../components/ui/HelpTooltip';
import { PageHeader, Select } from '@/components/ui';
import { useEffect, useRef, useState } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import axios from 'axios';
import { History } from 'lucide-react';
import AssistantActivity from '../../components/chat/AssistantActivity';
import ImportRecoveryPanel, {type ImportIncident} from './ImportRecoveryPanel';
import { EmptyState } from '../../components/ui/EmptyState';
import {Skeleton} from '../../components/ui/Skeleton';
import {useQuery} from '../../lib/query';
import {formatDateHuman} from '../../utils/formatDate';

type RevisionState = 'pending' | 'committed' | 'failed';
type Revision = {
    rev: number; ts: string; actor_id: string; actor_type: string; actor_principal_id?: string | null; approved_by: string | null;
    target: string; summary: string; state: RevisionState; has_secret_change: boolean; undo_of: number | null;
};
type Change = { path: string; before?: unknown; after?: unknown; values_hidden?: boolean };
type Detail = Revision & { apply_steps?: {service: string; method: string}[]; changes: Change[]; group?: {rev: number; target: string; file_state?: string}[]; undo_link?: string; undo_blocked_reason?: string | null };
function ActorLabel({row}: {row: { actor_id: string; actor_type: string; actor_principal_id?: string | null }}) {
    return <span>{row.actor_id}{row.actor_type === 'user' && row.actor_principal_id === 'recovery' && <strong className="ml-2 rounded border px-1 text-xs">Recovery administrator</strong>}</span>;
}
type Conflict = { path: string; target: string; expected: unknown; current: unknown; actor_id?: string; ts?: string; rev?: number };
type UndoFailure = {reason: string; conflicts: Conflict[]};
type Page = { import_recovery?: ImportIncident[]; history_incomplete?: boolean; revisions: Revision[]; next_before: number | null };

const button = 'rounded-md border border-border px-3 py-2 text-sm font-medium hover:bg-accent focus-visible:ring-2 focus-visible:ring-primary';
const column = 'px-4 py-3 text-left align-top';
const statusStyle: Record<RevisionState, string> = {
    pending: 'bg-amber-500/10 text-amber-700 dark:text-amber-300',
    committed: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300',
    failed: 'bg-destructive/10 text-destructive',
};

function useRead<T>(url: string) {
    const result = useQuery('changes/' + url, async () => (await axios.get<T>(url)).data);
    return {
        data: result.error && result.data === undefined ? null : result.data,
        refreshFailed: !!result.error && result.data !== undefined,
        retry: result.refetch,
    };
}

function Loading({children}: {children: string}) {
    return <Skeleton label={children}/>;
}

function ReadError({ message, retry }: { message: string; retry: () => void }) {
    return <div role="alert" className="flex flex-wrap items-center gap-4 rounded-lg border border-destructive/40 p-4">
        <span>{message}</span><button type="button" className={button} onClick={retry}>Retry</button>
    </div>;
}

function undoReason(row: Detail) {
    if (row.undo_blocked_reason) return row.undo_blocked_reason;
    if (row.state === 'pending') return 'Undo is unavailable while this revision is still pending.';
    if (row.state === 'failed') return 'This revision failed before it was committed.';
    if (row.actor_type === 'migration') return 'Migration revisions cannot be undone.';
    if (row.summary === 'Backup imported') return 'Restore an earlier backup to reverse an import.';
    if (row.actor_type === 'external') return 'This configuration was changed outside AVA and cannot be undone here.';
    if (row.has_secret_change) return 'Undo is unavailable because the previous secret value was never stored.';
    if (!row.changes.length) return 'No field changes are available to undo.';
}

function hasMarker(value: unknown, key: 'secret' | 'missing') {
    return value !== null && typeof value === 'object' && (value as Record<string, unknown>)[key] === true;
}

function displayValue(value: unknown) {
    if (hasMarker(value, 'missing')) return 'Not set';
    if (typeof value === 'string') return value || '""';
    if (value && typeof value === 'object' && 'literal' in value && Object.keys(value).length === 1) return JSON.stringify(value.literal);
    return JSON.stringify(value);
}

function UndoControl({ detail, onUndone }: { detail: Detail; onUndone: (rev: number) => void }) {
    const [busy, setBusy] = useState(false);
    const [failure, setFailure] = useState<UndoFailure | null>(null);
    const pending = useRef(false);
    const mounted = useRef(false);
    useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
    const blocked = undoReason(detail);
    const group = detail.group || [];
    const submit = async () => {
        if (blocked || pending.current) return;
        pending.current = true;
        setBusy(true);
        setFailure(null);
        try {
            const { data } = await axios.post(`/api/changes/${detail.rev}/undo`);
            if (!mounted.current) return;
            if (data?.ok !== true || !Number.isSafeInteger(data.new_rev) || data.new_rev <= 0) throw Error();
            onUndone(data.new_rev);
        } catch (error) {
            if (!mounted.current) return;
            const response = (error as {response?: {status?: number; data?: UndoFailure}})?.response;
            const refusal = response?.status === 409 ? response.data : undefined;
            setFailure({reason: typeof refusal?.reason === 'string' ? refusal.reason : 'Undo could not be confirmed. Refresh Change History to check the latest revision.',
                conflicts: Array.isArray(refusal?.conflicts) ? refusal.conflicts : []});
        } finally {
            pending.current = false;
            if (mounted.current) setBusy(false);
        }
    };
    return <div className="space-y-3 border-t pt-3 text-sm">
        {!!detail.apply_steps?.length && <section aria-label="Recommended when saved">
            <p className="font-medium">Recommended when saved</p>
            <ul className="list-inside list-disc">{detail.apply_steps.map(step =>
                <li key={step.service}>{step.service} ({step.method})</li>)}</ul>
        </section>}
        {(group.length > 1 || group.some(member => member.file_state)) && <div><p className="font-medium">Targets in this operation</p>
            <ul className="list-inside list-disc">{group.map(member => <li key={member.rev}>
                <Link to={`/changes?rev=${member.rev}`} className="text-primary underline">Revision {member.rev} · {member.target}</Link>{member.file_state && <span> · {member.file_state}</span>}
            </li>)}</ul></div>}
        {blocked ? <p className="text-muted-foreground">{blocked}{detail.undo_link === '/asterisk#pbx-setup' && <>
            {' '}<Link className="text-primary underline" to="/asterisk#pbx-setup">Review Asterisk setup</Link>
        </>}</p> :
            <button type="button" className={button} disabled={busy} aria-busy={busy} onClick={() => void submit()}>
                {busy ? 'Undoing…' : group.length > 1 ? `Undo ${group.length} revisions` : 'Undo revision'}
            </button>}
        {failure && <div role="alert" className="min-w-0 space-y-2 rounded border border-destructive/40 p-3 [overflow-wrap:anywhere]">
            <p>{failure.reason}</p>
            {failure.conflicts.length > 0 && <ul className="space-y-2">{failure.conflicts.map((conflict, i) => <li key={i}>
                <p><code>{conflict.path}</code> · {conflict.target}</p>
                {hasMarker(conflict.expected, 'secret') || hasMarker(conflict.current, 'secret') ? <p>Changed</p> :
                    <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-2"><dt>Expected</dt><dd>{displayValue(conflict.expected)}</dd>
                        <dt>Current</dt><dd>{displayValue(conflict.current)}</dd></dl>}
                <p>{conflict.actor_id ? <span>{conflict.actor_id}</span> : 'Attribution unavailable'}
                    {conflict.ts && <> · <time dateTime={conflict.ts}>{new Date(conflict.ts).toLocaleString()}</time></>}
                    {conflict.rev && <> · <Link to={`/changes?rev=${conflict.rev}`} className="text-primary underline">Revision {conflict.rev}</Link></>}</p>
            </li>)}</ul>}
        </div>}
    </div>;
}

function RevisionDetail({ rev, onUndone, readOnly }: { readOnly: boolean; rev: number; onUndone: (rev: number) => void }) {
    const { data, retry, refreshFailed } = useRead<Detail>(`/api/changes/${rev}`);
    const heading = useRef<HTMLHeadingElement>(null);
    useEffect(() => { heading.current?.focus(); }, [rev]);
    return <section aria-labelledby="revision-heading" className="space-y-4 rounded-lg border bg-card p-5">
        <header className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="revision-heading" ref={heading} tabIndex={-1} className="text-xl font-semibold">Revision {rev}</h2>
            <Link to="/changes" className="text-sm text-primary underline underline-offset-4">Close details</Link>
        </header>
        {refreshFailed && <ReadError message="Could not refresh this revision." retry={retry}/>}
        {data === undefined ? <Loading>Loading revision details</Loading> : !data || !Array.isArray(data.changes) ?
            <ReadError message="Could not load this revision." retry={retry} /> : <>
                <p className="font-medium">{data.summary}</p>
                <p className="text-sm text-muted-foreground">
                    <span className="capitalize">{data.state}</span> · <span>{data.target}</span> · <ActorLabel row={data}/> · <time dateTime={data.ts}>{new Date(data.ts).toLocaleString()}</time>
                    {data.approved_by && <> · Approved by {data.approved_by}</>}
                    {data.undo_of != null && <> · Undoes revision {data.undo_of}</>}
                </p>
                {data.changes.length ? <div className="overflow-x-auto">
                    <table aria-label="Changed fields" className="w-full text-sm">
                        <thead className="border-b bg-muted/40"><tr>
                            {['Field', 'Before', 'After'].map(label => <th key={label} scope="col" className={column}>{label}</th>)}
                        </tr></thead>
                        <tbody>{data.changes.map(change => <tr key={change.path} className="border-b last:border-0">
                            <th scope="row" className={`${column} break-all font-mono font-normal`}>{change.path}</th>
                            {change.values_hidden ? <td colSpan={2} className={column}>Values hidden</td> :
                            hasMarker(change.before, 'secret') || hasMarker(change.after, 'secret') ?
                                <td colSpan={2} className={`${column} text-muted-foreground`}>Changed</td> :
                                [change.before, change.after].map((value, i) =>
                                    <td key={i} className={`${column} max-w-sm whitespace-pre-wrap break-words`}>{displayValue(value)}</td>)}
                        </tr>)}</tbody>
                    </table>
                </div> : <p className="text-sm text-muted-foreground">No field changes were recorded.</p>}
                {!readOnly && <UndoControl detail={data} onUndone={onUndone} />}
            </>}
    </section>;
}

export default function ChangeHistoryPage({readOnly = false}: {readOnly?:boolean} = {}) {
    const [showActivity, setShowActivity] = useState(false);
    const [search, setSearch] = useSearchParams();
    const [filter, setFilter] = useState('');
    const [undoNotice, setUndoNotice] = useState('');
    const [recoveryNotice, setRecoveryNotice] = useState('');
    const [cursors, setCursors] = useState<number[]>([]);
    const params = new URLSearchParams({ limit: '25' });
    if (filter) params.set('state', filter);
    if (cursors.length) params.set('before', String(cursors[cursors.length - 1]));
    const { data, retry, refreshFailed } = useRead<Page>(`/api/changes?${params}`);
    const rows = Array.isArray(data?.revisions) ? data.revisions : [];
    const selected = search.get('rev') || '';
    const selectedRev = /^[1-9]\d*$/.test(selected) && Number.isSafeInteger(Number(selected)) ? Number(selected) : null;
    const setPage = (next: number[]) => {
        setCursors(next);
        if (search.has('rev')) {
            const other = new URLSearchParams(search);
            other.delete('rev');
            setSearch(other);
        }
    };

    return <div className="space-y-6">
        {data?.history_incomplete && <p role="alert">Change History is incomplete. A configuration save could not be recorded.</p>}
        <PageHeader title="Change history" readiness={rows.length ? {
            label: cursors.length === 0 ? `Last change ${formatDateHuman(rows[0].ts)}` : `Page ${cursors.length + 1}`,
            facts: [`${rows.length}${data?.next_before != null ? '+' : ''} ${rows.length === 1 && data?.next_before == null ? 'revision' : 'revisions'}`],
        } : undefined} actions={
            <div  className="flex items-center gap-1"><label className="flex items-center gap-2 text-sm font-medium">Status
                <Select className="border-border" value={filter}
                    onChange={event => { setFilter(event.target.value); setPage([]); }}>
                    <option value="">All statuses</option>
                    <option value="committed">Committed</option><option value="pending">Pending</option><option value="failed">Failed</option>
                </Select>
            </label><HelpTooltip ariaLabel="Help for this setting" content="Filter recorded configuration changes by save status."/></div>
        }/>
        {!readOnly && <div className="space-y-3">
            <button type="button" className="rounded border px-3 py-2 text-sm" aria-expanded={showActivity} onClick={() => setShowActivity(v => !v)}>
                {showActivity ? 'Hide assistant activity' : 'Show assistant activity'}
            </button>
            {showActivity && <AssistantActivity />}
        </div>}
        {!readOnly && data?.import_recovery?.map(incident => <ImportRecoveryPanel key={incident.group_id} incident={incident}
            onRetry={retry} onAccepted={rev => { setRecoveryNotice(`Accepted current files in revision ${rev}.`); retry(); }} />)}
        {recoveryNotice && <p role="status">{recoveryNotice}</p>}
        {undoNotice && <p role="status" aria-label="Undo result" className="rounded border border-border p-3 text-sm">{undoNotice}</p>}
        {selectedRev && <RevisionDetail readOnly={readOnly} key={selectedRev} rev={selectedRev} onUndone={rev => {
            setUndoNotice(`Undo saved as revision ${rev}.`);
            setFilter(''); setCursors([]); setSearch({rev: String(rev)}); retry();
        }} />}
        {refreshFailed && <ReadError message="Could not refresh change history." retry={retry}/>}
        {data === undefined ? <Loading>Loading revisions</Loading> : !data || !Array.isArray(data.revisions) ?
            <ReadError message="Could not load change history." retry={retry} /> :
            data.revisions.length === 0 ?
                <EmptyState icon={History} title={filter ? `No ${filter} revisions` : 'No revisions yet'} /> :
                <div className="overflow-x-auto rounded-lg border bg-card">
                    <table aria-label="Configuration revisions" className="w-full text-sm">
                        <thead className="border-b bg-muted/40 text-muted-foreground"><tr>
                            {['Revision', 'When', 'Who', 'Change', 'Status'].map(label => <th key={label} scope="col" className={column}>{label}</th>)}
                        </tr></thead>
                        <tbody>{data.revisions.map(row => <tr key={row.rev} className="border-b last:border-0">
                            <th scope="row" className={column}>
                                <Link to={`?rev=${row.rev}`} aria-label={`View revision ${row.rev}`} aria-current={row.rev === selectedRev ? 'true' : undefined}
                                    className="font-mono text-primary underline underline-offset-4">#{row.rev}</Link>
                            </th>
                            <td className={column}><time dateTime={row.ts}>{new Date(row.ts).toLocaleString()}</time></td>
                            <td className={column}><ActorLabel row={row}/><span className="block text-xs text-muted-foreground">{row.actor_type}</span></td>
                            <td className={column}><span className="font-medium">{row.summary}</span><code className="block text-xs text-muted-foreground">{row.target}</code></td>
                            <td className={column}><span className={`rounded px-2 py-1 text-xs font-medium capitalize ${statusStyle[row.state]}`}>{row.state}</span></td>
                        </tr>)}</tbody>
                    </table>
                </div>}
        {(cursors.length > 0 || data?.next_before != null) && <nav aria-label="Revision pages" className="flex justify-end gap-2">
            {cursors.length > 0 && <button type="button" className={button} onClick={() => setPage(cursors.slice(0, -1))}>Newer revisions</button>}
            {data?.next_before != null && <button type="button" className={button}
                onClick={() => setPage([...cursors, data.next_before!])}>Older revisions</button>}
        </nav>}
    </div>;
}
