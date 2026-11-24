import { useEffect, useState } from 'react';
import axios from 'axios';
import { Link } from 'react-router-dom';

const labels: Record<string, string> = {
    reached: 'Call reached AVA', greeting: 'Greeting sent', caller_audio: 'Caller audio received',
    speech_recognised: 'Speech recognised', reply_generated: 'Reply generated', reply_spoken: 'Reply spoken',
    tools: 'Tools', transfer: 'Transfer', hangup: 'Hangup',
};
const statuses = {
    ok: 'Observed', failed: 'Failed', unknown: 'Not enough information',
    not_reached: 'Not reached', not_applicable: 'Not applicable',
};
type Stage = { name: string; status: keyof typeof statuses; source: string | null; detail: string; at_ms: number | null };
type Report = { stages: Stage[]; explain: {
    failing_stage: string | null; legacy: boolean; evidence: string[]; not_observed: string[]; next_step: string;
} };

function useCallReport<T>(callId: string, resource: string) {
    const [report, setReport] = useState<T | null>(null);
    const [failed, setFailed] = useState(false);
    const [attempt, setAttempt] = useState(0);
    useEffect(() => {
        const controller = new AbortController();
        setFailed(false);
        setReport(null);
        axios.get<T>(`/api/calls/${encodeURIComponent(callId)}/${resource}`, { signal: controller.signal })
            .then(({ data }) => {
                if (controller.signal.aborted) return;
                if (data) setReport(data);
                else setFailed(true);
            })
            .catch(() => { if (!controller.signal.aborted) setFailed(true); });
        return () => controller.abort();
    }, [callId, resource, attempt]);
    return { report, failed, retry: () => setAttempt(n => n + 1) };
}

type Comparison = {
    other_call_id: string | null;
    basis: 'legacy record' | '8.0 evidence' | null;
    differences: {field: string; other: string | null; this: string | null}[];
    revisions_between: {rev: number; ts: string; summary: string}[];
};

export function CallComparison({ callId }: { callId: string }) {
    const { report, failed, retry } = useCallReport<Comparison>(callId, 'compare');
    return <section aria-label="Call comparison" className="rounded-lg border p-4">
        <h3 className="font-semibold">Compared with the last good call</h3>
        {failed && <p role="status">Comparison could not be loaded. <button type="button" className="underline" onClick={retry}>Try again</button></p>}
        {!report && !failed && <p role="status" className="text-sm text-muted-foreground">Loading comparison…</p>}
        {report && (report.other_call_id ? <>
            <p className="my-2 text-sm text-muted-foreground">Earlier call {report.other_call_id} · {report.basis}</p>
            {report.differences.length > 0 ? <table className="w-full text-left text-sm">
                <thead><tr><th scope="col">Field</th><th scope="col">Earlier call</th><th scope="col">This call</th></tr></thead>
                <tbody>{report.differences.map(d => <tr key={d.field} className="border-t">
                    <th scope="row" className="py-1 font-medium break-words">{labels[d.field] || d.field.replace(/_/g, ' ')}</th>
                    {d.this === 'changed' && d.other === 'changed'
                        ? <td colSpan={2}>Changed between calls</td>
                        : <><td>{statuses[d.other as keyof typeof statuses] || d.other || '—'}</td><td>{statuses[d.this as keyof typeof statuses] || d.this || '—'}</td></>}
                </tr>)}</tbody>
            </table> : <p className="text-sm">No differences in the recorded fields.</p>}
            {report.revisions_between.length > 0 && <ul className="mt-3 text-sm">
                {report.revisions_between.map(r => <li key={r.rev}>
                    <Link className="text-primary underline" to={`/changes?rev=${r.rev}`}>Revision {r.rev} · {r.summary}</Link>
                </li>)}
            </ul>}
        </> : <p className="mt-2 text-sm text-muted-foreground">No earlier successful call to compare with</p>)}
    </section>;
}

export function CallStages({ callId }: { callId: string }) {
    const { report, failed, retry } = useCallReport<Report>(callId, 'stages');
    const explain = report?.explain;
    const visible = report?.stages?.filter(s => !explain?.legacy || s.status !== 'unknown' || s.detail !== 'no recorded observation');
    return (
        <section aria-label="Call stages" className="rounded-lg border p-4">
            <h3 className="font-semibold">What happened</h3>
            {failed && <p role="status">Call stages could not be loaded. <button type="button" className="underline" onClick={retry}>Try again</button></p>}
            {!report && !failed && <p role="status" className="text-muted-foreground">Loading call stages…</p>}
            {explain?.legacy && <p className="text-sm text-muted-foreground">Recorded before 8.0: limited detail</p>}
            {report && explain && <>
                <ol className="divide-y">
                    {visible?.map(stage => (
                        <li key={stage.name} className="flex flex-wrap items-baseline justify-between gap-x-3 py-2 text-sm">
                            <div><span className="font-medium">{labels[stage.name] || stage.name}</span>
                                {(stage.source || stage.detail !== 'no recorded observation') &&
                                    <p className="text-muted-foreground">{stage.detail}{stage.source && ` · ${stage.source}`}</p>}
                            </div>
                            <div className="flex items-baseline gap-3">
                                {stage.at_ms !== null && <span className="tabular-nums text-muted-foreground">{stage.at_ms} ms</span>}
                                <span className={stage.status === 'failed' ? 'font-semibold text-destructive' : undefined}>{statuses[stage.status]}</span>
                            </div>
                        </li>
                    ))}
                </ol>
                <details className="mt-3 border-t pt-3 text-sm">
                    <summary className="cursor-pointer font-medium">Recorded explanation</summary>
                    <div className="mt-3 space-y-2">
                        {explain.failing_stage && <p><strong>Failed stage</strong> {labels[explain.failing_stage]}</p>}
                        {explain.evidence.length > 0 && <div><strong>Evidence</strong><ul className="list-inside list-disc">{explain.evidence.map(e => <li key={e}>{e}</li>)}</ul></div>}
                        {explain.not_observed.length > 0 && <p><strong>Not observed</strong> {explain.not_observed.map(n => labels[n] || n).join(', ')}</p>}
                        <p>{explain.next_step}</p>
                    </div>
                </details>
            </>}
        </section>
    );
}
