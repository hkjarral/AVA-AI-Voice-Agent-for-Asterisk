import ChatProposalReview from './ChatProposalReview';
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import axios from 'axios';
import { Button, Card } from '../ui';
import {
    binding,
    creationEffect,
    describeApply,
    loadProposal,
    proposalUrl,
    refusal,
    originNotice,
    refusalReason,
    revisionNumbers,
    type Proposal,
    type ProposalRef,
} from './proposalReview';

function renderValue(value: unknown) {
    if (value && typeof value === 'object' && Object.keys(value).length === 1 && 'missing' in value && value.missing === true) return 'Unset';
    return value == null ? 'Unset' : typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}
function location(p: Proposal) {
    if (p.kind === 'setting_change') return 'Settings → ' + p.changes[0].path.split('.')[0];
    const fields = p.changes.map(c => c.path);
    return (
        'Agents → ' +
        (p.agent_slug || p.target.replace(/^agent:/, '')) +
        (fields.every(k => ['prompt', 'greeting', 'voice'].includes(k)) ? ' → Conversation' : '')
    );
}
const terminal: Record<string, string> = {
    expired: 'Expired. The review period has ended.',
    superseded: 'Superseded by a newer configuration.',
    failed: 'The proposal failed to apply.',
    rejected: 'Dismissed',
};
export default function ProposalCard({ reference }: { reference: ProposalRef }) {
    const [p, setProposal] = useState<Proposal | null>(null);
    const [error, setError] = useState('');
    const [busy, setBusy] = useState(false);
    const [undone, setUndone] = useState(false);
    const locked = useRef(false);
    useEffect(() => {
        const controller = new AbortController();
        setError('');
        setProposal(null);
        loadProposal(reference, controller.signal)
            .then(value => {
                if (!controller.signal.aborted) setProposal(value);
            })
            .catch(() => {
                if (!controller.signal.aborted)
                    setError('This proposal could not be verified. Ask for a new draft.');
            });
        return () => controller.abort();
    }, [reference]);
    async function decide(action: 'approve' | 'reject' | 'undo') {
        if (!p || locked.current) return;
        locked.current = true;
        setBusy(true);
        setError('');
        try {
            if (action === 'undo') {
                await axios.post('/api/changes/' + p.applied_revs![0] + '/undo');
                setUndone(true);
            } else {
                const { data } = await axios.post(proposalUrl(p.id) + '/' + action, binding(p));
                setProposal({
                    ...p,
                    state: action === 'reject' ? 'rejected' : 'approved',
                    applied_revs: revisionNumbers(data),
                    apply_plan: data.save_receipt?.revisions?.[0]?.apply_plan ?? p.apply_plan,
                });
            }
        } catch (e) {
            const state = action !== 'undo' && refusal(e);
            if (state) setProposal({ ...p, state, fail_reason: refusalReason(e) });
            else setError('The action could not be confirmed. Check Change History before retrying.');
        } finally {
            locked.current = false;
            setBusy(false);
        }
    }
    return (
        <Card title={p?.summary || 'Proposed change'}>
            <div className="min-w-0 space-y-3 break-words">
                {error && <p role="alert">{error}</p>}
                {!p && !error && <p role="status">Loading proposal…</p>}
                {p && (
                    <>
                        <p className="text-sm text-muted-foreground">{location(p)}</p>
                        <dl className="space-y-2">
                            {p.changes.map(c => (
                                <div key={c.path} className="rounded-lg border p-3">
                                    <dt className="font-medium">
                                        {c.path === 'is_active' ? 'Activation' : c.path === 'is_default' ? 'Default routing' : c.path}
                                    </dt>
                                    <dd className="mt-2 grid gap-2 sm:grid-cols-2">
                                        {[
                                            ['Before', c.before],
                                            ['After', c.after],
                                        ].map(([label, value]) => (
                                            <div key={String(label)} className="min-w-0">
                                                <span className="text-xs text-muted-foreground">
                                                    {String(label)}
                                                </span>
                                                <p className="whitespace-pre-wrap [overflow-wrap:anywhere]">
                                                    {label === 'After' && p.kind === 'agent_create' && creationEffect(c) || renderValue(value)}
                                                </p>
                                            </div>
                                        ))}
                                    </dd>
                                    {p.reasons[c.path] && (
                                        <dd className="mt-2 text-sm text-muted-foreground">
                                            {p.reasons[c.path]}
                                        </dd>
                                    )}
                                </div>
                            ))}
                        </dl>
                        {p.operator_quotes && Object.keys(p.operator_quotes).length > 0 && (
                            <section aria-label="Your request">
                                <h4 className="font-medium">You said</h4>
                                <dl>{Object.entries(p.operator_quotes).map(([operand, quote]) => (
                                    <div key={operand}>
                                        <dt className="text-xs text-muted-foreground">{operand}</dt>
                                        <dd className="whitespace-pre-wrap [overflow-wrap:anywhere]">{quote}</dd>
                                    </div>
                                ))}</dl>
                            </section>
                        )}
                        {describeApply(p.apply_plan, p.kind).map(line => (
                            <p key={line} className="text-sm">
                                {line}
                            </p>
                        ))}
                        {p.state === 'pending' ? (
                            <div className="flex flex-wrap gap-2">
                                <Button disabled={busy} onClick={() => void decide('approve')}>
                                    Approve &amp; apply
                                </Button>
                                <Button
                                    variant="secondary"
                                    disabled={busy}
                                    onClick={() => void decide('reject')}
                                >
                                    Dismiss
                                </Button>
                                <ChatProposalReview key={p.id+':'+p.version+':'+p.content_hash} proposal={p}/>
                            </div>
                        ) : p.state === 'approved' ? (
                            <div role="status" className="flex flex-wrap items-center gap-2">
                                {undone ? 'Undone' : 'Applied'}
                                {p.applied_revs?.map(r => (
                                    <Link className="text-primary underline" key={r} to={'/changes?rev=' + r}>
                                        Revision {r}
                                    </Link>
                                ))}
                                {!!p.applied_revs?.length && !undone && (
                                    <Button
                                        variant="secondary"
                                        disabled={busy}
                                        onClick={() => void decide('undo')}
                                    >
                                        Undo
                                    </Button>
                                )}
                            </div>
                        ) : (
                            <p role="status" className="text-muted-foreground">
                                {(p.state === 'superseded' && originNotice(p.fail_reason)) || terminal[p.state]}
                            </p>
                        )}
                    </>
                )}
            </div>
        </Card>
    );
}
