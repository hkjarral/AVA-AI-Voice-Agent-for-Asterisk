import type { AgentTestDraft } from '../agents/TestAgentModal';
import { creationEffect, type Change, type Proposal } from './proposalReview';

export type Draft = Required<
    Pick<AgentTestDraft, 'display_name' | 'engine' | 'greeting' | 'prompt' | 'voice' | 'tools'>
> & { advanced: { role_label: string; audio_profile: string } };
export type Engine = { name: string; kind: 'provider' | 'pipeline' };
export const blankDraft = (): Draft => ({
    display_name: '',
    engine: '',
    voice: '',
    greeting: '',
    prompt: '',
    tools: [],
    advanced: { role_label: '', audio_profile: '' },
});
const columns = ['display_name', 'voice', 'greeting', 'prompt'] as const;
export const advanced = ['role_label', 'audio_profile'] as const;
export function proposalDraft(p: Proposal): Draft {
    if (p.kind !== 'agent_create') throw new Error('Invalid draft');
    const d = blankDraft();
    for (const c of p.changes) {
        if (creationEffect(c)) continue;
        const v = c.after;
        if (v == null || (typeof v === 'object' && 'missing' in v)) continue;
        if (c.path === 'tools_json' && Array.isArray(v) && v.every(t => typeof t === 'string')) d.tools = v;
        else if (c.path === 'provider' || c.path === 'extra_json.pipeline') {
            if (typeof v !== 'string') throw new Error('Invalid engine');
            if (v) d.engine = v;
        } else if (columns.some(k => k === c.path) && typeof v === 'string')
            d[c.path as (typeof columns)[number]] = v;
        else if (advanced.some(k => k === c.path) && typeof v === 'string')
            d.advanced[c.path as (typeof advanced)[number]] = v;
        else throw new Error('Unsupported draft field');
    }
    return d;
}

export function reviseChanges(p: Proposal, d: Draft, engines: Engine[]) {
    const previous = proposalDraft(p);
    const changes = new Map(p.changes.map(c => [c.path, c]));
    const reasons = { ...p.reasons };
    function put(path: string, after: unknown) {
        const change: Change = {
            path,
            before: changes.has(path) ? changes.get(path)!.before : { missing: true },
            after,
        };
        changes.set(path, change);
        reasons[path] = 'Edited during review.';
    }
    for (const key of columns) if (d[key] !== previous[key]) put(key, d[key]);
    if (d.engine !== previous.engine) {
        const engine = engines.find(e => e.name === d.engine);
        if (!engine) throw new Error('Choose a configured engine.');
        for (const key of ['provider', 'extra_json.pipeline']) {
            const opposite = key !== (engine.kind === 'pipeline' ? 'extra_json.pipeline' : 'provider');
            if (opposite && changes.has(key)) {
                changes.delete(key);
                delete reasons[key];
            }
            if (!opposite) put(key, d.engine);
        }
    }
    if (JSON.stringify(d.tools) !== JSON.stringify(previous.tools)) put('tools_json', d.tools);
    for (const key of advanced) if (d.advanced[key] !== previous.advanced[key]) put(key, d.advanced[key]);
    return { changes: [...changes.values()], reasons };
}

export function asTestDraft(d: Draft): AgentTestDraft {
    return { ...d, advanced: Object.fromEntries(Object.entries(d.advanced).filter(([, v]) => v.trim())) };
}
