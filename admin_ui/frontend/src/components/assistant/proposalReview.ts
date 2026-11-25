import axios from 'axios';

export type ProposalRef = { id: string; version: number; content_hash: string; summary: string };
export type Change = { path: string; before: unknown; after: unknown };
export type ApplyPlan = { message?: string; steps?: { service: string; method: string }[] };
export type Proposal = ProposalRef & {
    kind: 'agent_create' | 'agent_update' | 'setting_change';
    target: string;
    state: string;
    changes: Change[];
    reasons: Record<string, string>;
    operator_quotes?: Record<string, string>;
    apply_plan?: ApplyPlan;
    agent_slug?: string;
    applied_revs?: number[];
    fail_reason?: string;
};
export const binding = (p: ProposalRef) => ({ version: p.version, content_hash: p.content_hash });
export const proposalUrl = (id: string) => '/api/assistant/proposals/' + encodeURIComponent(id);
export function validRef(p: ProposalRef): boolean {
    return (
        !!p &&
        typeof p.id === 'string' &&
        /^[a-zA-Z0-9_-]{1,128}$/.test(p.id) &&
        Number.isSafeInteger(p.version) &&
        p.version > 0 &&
        /^[a-f0-9]{64}$/.test(p.content_hash)
    );
}

const sensitive =
    /(?:password|secret|credential|api[_-]?key|authorization|private[_-]?key|token|webhook|headers|transfer[_-]?destination)/i;
function safeValue(value: unknown): boolean {
    if (!value || typeof value !== 'object') return typeof value !== 'string' || !value.includes('«secret');
    return Object.entries(value).every(([k, v]) => !sensitive.test(k) && safeValue(v));
}
const agentPaths = new Set([
    'display_name',
    'provider',
    'extra_json.pipeline',
    'voice',
    'greeting',
    'prompt',
    'tools_json',
    'role_label',
    'audio_profile',
]);
export function creationEffect(change: Change): string | undefined {
    if (change.path === 'is_active' && change.after === true) return 'This agent will be active.';
    if (change.path === 'is_default' && typeof change.after === 'boolean')
        return change.after ? 'This agent will become the default.' : 'The existing default agent will stay in place.';
}

function knownField(p: Proposal, path: string) {
    return p.kind === 'setting_change'
        ? p.target === 'yaml' && /^(vad|barge_in)\.[a-z0-9_]+$/.test(path)
        : /^agent:[a-zA-Z0-9_-]+$/.test(p.target) && (agentPaths.has(path) || (p.kind === 'agent_create' && ['is_active', 'is_default'].includes(path)));
}
export function describeApply(plan: ApplyPlan | undefined, kind: Proposal['kind']): string[] {
    const services: Record<string, string> = {
        ai_engine: 'the AI engine',
        local_ai_server: 'the local AI server',
        admin_ui: 'the Admin UI',
    };
    const methods: Record<string, string> = {
        hot_reload: 'Reload',
        restart: 'Restart',
        recreate: 'Recreate',
    };
    const labels = (Array.isArray(plan?.steps) ? plan.steps : []).flatMap(s =>
        services[s.service] && methods[s.method] ? [methods[s.method] + ' ' + services[s.service]] : []
    );
    if (labels.length) return [...new Set(labels)];
    if (plan?.message) return [plan.message];
    return [
        kind.startsWith('agent_')
            ? 'Applies to new calls.'
            : plan
              ? 'Applies immediately.'
              : 'Check Change History for apply instructions after approval.',
    ];
}
export function reviewed(value: Proposal, ref: ProposalRef): Proposal {
    if (
        !validRef(value) ||
        value.id !== ref.id ||
        value.version !== ref.version ||
        value.content_hash !== ref.content_hash ||
        !['agent_create', 'agent_update', 'setting_change'].includes(value.kind) ||
        typeof value.target !== 'string' ||
        !['pending', 'approved', 'rejected', 'superseded', 'expired', 'failed'].includes(value.state) ||
        !Array.isArray(value.changes) ||
        !value.changes.length ||
        !value.reasons ||
        typeof value.reasons !== 'object' ||
        !value.changes.every(
            c =>
                c &&
                typeof c.path === 'string' &&
                knownField(value, c.path) &&
                !sensitive.test(c.path) &&
                'before' in c &&
                'after' in c &&
                safeValue(c.before) &&
                safeValue(c.after)
        ) ||
        (value.kind === 'agent_create' && value.state === 'pending' &&
            !['is_active', 'is_default'].every(path => {
                const flags = value.changes.filter(c => c.path === path);
                return flags.length === 1 && !!creationEffect(flags[0]);
            })) ||
        (value.operator_quotes !== undefined && (!value.operator_quotes || typeof value.operator_quotes !== 'object' ||
            Array.isArray(value.operator_quotes) || !Object.values(value.operator_quotes).every(q => typeof q === 'string'))) ||
        !Object.values(value.reasons).every(r => typeof r === 'string')
    )
        throw new Error('Unreviewable proposal');
    return value;
}
export async function loadProposal(ref: ProposalRef, signal: AbortSignal): Promise<Proposal> {
    if (!validRef(ref)) throw new Error('Invalid proposal reference');
    const { data } = await axios.get<Proposal>(proposalUrl(ref.id), { signal });
    return reviewed(data, ref);
}
export function revisionNumbers(data: {
    applied_revs?: unknown[];
    revisions?: unknown[];
    save_receipt?: { revisions?: unknown[] };
}): number[] {
    const revisions = data.applied_revs ?? data.save_receipt?.revisions ?? data.revisions ?? [];
    return revisions
        .map(r => (r && typeof r === 'object' && 'rev' in r ? r.rev : r))
        .filter((r): r is number => typeof r === 'number' && Number.isSafeInteger(r) && r > 0);
}
export function originNotice(reason: unknown): string | undefined {
    if (reason === 'created before this version' || reason === 'created on another installation or before its key changed')
        return 'This draft was ' + reason + '.';
}

export function refusalReason(error: unknown): string | undefined {
    const response = (error as { response?: { status?: number; data?: { detail?: { state?: string; reason?: string } } } })?.response;
    const detail = response?.data?.detail;
    if (response?.status === 409 && detail?.state === 'superseded' && originNotice(detail.reason))
        return detail.reason;
}

export function refusal(error: unknown): string | null {
    const response = (error as { response?: { status: number; data?: { detail?: unknown } } })?.response;
    if (response?.status !== 409) return null;
    const detail = response.data?.detail;
    return (typeof detail === 'string' && detail === 'expired') ||
        (detail && typeof detail === 'object' && 'reason' in detail && detail.reason === 'expired')
        ? 'expired'
        : 'superseded';
}
